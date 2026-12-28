#!/usr/bin/env python3
"""通用会话导出（Markdown / CSV / HTML），语音默认转写回填。

不写死 wxid / 路径：会话由 --session 指定，表、发言人、显示名全部自动探测。
若提供 --trans-dir（prepare_voices.py 产出的 voice_days 目录），语音行的
[语音 N″] 会被替换为「转写：…」；未提供时保留占位并标注「待转写」。

第三方依赖: zstandard（pip install zstandard --no-cache-dir）

用法:
    python export_chat.py --decrypted-dir decrypted --session wxid_xxx \
        --out-dir out --name 张三
    # 带语音转写（推荐；先跑 prepare_voices.py 并逐天转录）
    python export_chat.py ... --trans-dir out/voice_days --self-wxid <self-wxid>

产出:
    <out-dir>/与<name>聊天记录.md / .csv / .html
    <out-dir>/转写统计.txt
"""
import argparse
import csv
import datetime as dt
import glob
import hashlib
import html
import json
import os
import re
import sqlite3
import sys

try:
    import zstandard
    DZ = zstandard.ZstdDecompressor()
except ImportError:
    zstandard = None
    DZ = None

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

SUBTYPE = {
    3: "音乐", 4: "视频链接", 5: "链接", 6: "文件", 19: "合并转发",
    33: "小程序", 36: "小程序", 51: "视频号", 57: "引用回复",
    63: "视频号直播", 2000: "转账", 2001: "红包",
}

LINE_RE = re.compile(r"^\[(\d+):(\d+\.?\d*),(\d+):(\d+\.?\d*),\d+\]\s*(.*)$")


def open_ro(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def find_msg_table(root, session):
    """Msg_<md5(username)> 在哪个 message_*.db 里。"""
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


def load_name2id(db_path):
    """原始 Msg 表 real_sender_id -> username，来自同库 Name2Id 的 rowid。"""
    con = open_ro(db_path)
    out = {}
    try:
        cols = [c[1] for c in con.execute('PRAGMA table_info("Name2Id")')]
        name_col = next((c for c in cols if c.lower() in
                         ("user_name", "username", "name")), None)
        if name_col:
            for row in con.execute(f'SELECT rowid,"{name_col}" FROM Name2Id'):
                out[int(row[0])] = row[1]
    except sqlite3.Error:
        pass
    con.close()
    return out


def load_display_names(root, session):
    """username -> 显示名；优先 remark > nick_name > alias。"""
    names = {}
    for p in glob.glob(os.path.join(root, "**", "contact*.db"), recursive=True):
        try:
            con = open_ro(p)
            for t in [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")]:
                cols = [c[1] for c in con.execute(f'PRAGMA table_info("{t}")')]
                u = next((c for c in cols if c.lower() in ("user_name", "username")), None)
                if not u:
                    continue
                rem = next((c for c in cols if c.lower() == "remark"), None)
                nick = next((c for c in cols if c.lower() in
                             ("nick_name", "nickname", "display_name")), None)
                ali = next((c for c in cols if c.lower() == "alias"), None)
                picks = [c for c in (rem, nick, ali) if c]
                if not picks:
                    continue
                sel = 'SELECT "%s", %s FROM "%s"' % (
                    u, ", ".join('"%s"' % c for c in picks), t)
                try:
                    for row in con.execute(sel):
                        if row[0] and row[0] not in names:
                            for v in row[1:]:
                                if v and str(v).strip():
                                    names[row[0]] = str(v).strip()
                                    break
                except sqlite3.Error:
                    continue
            con.close()
        except sqlite3.Error:
            continue
    return names


def load_transcripts(trans_dir):
    """{local_id: 转写文字}；按片段中点落入语音区间归属，发言人由消息表决定。"""
    man_path = os.path.join(trans_dir, "manifest.json")
    if not os.path.exists(man_path):
        return {}, 0
    manifest = json.load(open(man_path, encoding="utf-8"))
    out = {}

    def sec(m, s):
        return int(m) * 60 + float(s)

    for day, info in manifest.items():
        path = os.path.join(trans_dir, f"trans_{day}.txt")
        if not os.path.exists(path):
            continue
        segs = []
        for line in open(path, encoding="utf-8"):
            m = LINE_RE.match(line.strip())
            if m and m.group(5).strip():
                segs.append((sec(m.group(1), m.group(2)),
                             sec(m.group(3), m.group(4)), m.group(5).strip()))
        for seg in info["segs"]:
            lid, s, e = seg["lid"], seg["start"], seg["end"]
            hits = [t for (a, b, t) in segs if s - 0.5 <= (a + b) / 2 <= e + 0.5]
            if not hits:
                hits = [t for (a, b, t) in segs if a < e and b > s]
            if hits:
                out[lid] = "".join(hits).strip()
                if seg.get("ts") is not None:
                    out[(lid, int(seg["ts"]))] = out[lid]
    return out, len(manifest)


def decompress(v, ct):
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    raw = bytes(v)
    if ct == 4 or raw[:4] == ZSTD_MAGIC:
        if DZ is None:
            print("[NG] 遇到 zstd 压缩消息但当前解释器未安装 zstandard，请先执行: python -m pip install zstandard --no-cache-dir", file=sys.stderr)
            sys.exit(1)
        try:
            return DZ.decompress(raw, max_output_size=1 << 22).decode("utf-8", "replace")
        except Exception:
            try:
                return DZ.stream_reader(raw).read().decode("utf-8", "replace")
            except Exception:
                return ""
    return raw.decode("utf-8", "replace")


def attr(xml, name):
    m = re.search(rf'{name}\s*=\s*"([^"]*)"', xml)
    return m.group(1) if m else ""


def tag(xml, name):
    m = re.search(rf"<{name}>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{name}>", xml, re.S)
    return html.unescape(m.group(1)).strip() if m else ""


def pick(xml, *names):
    for n in names:
        v = tag(xml, n) or attr(xml, n)
        if v:
            return v
    return ""


def render(lt, content):
    base = lt & 0xFFFFFFFF
    sub = lt >> 32
    if base == 1:
        return content.strip(), "text"
    if base == 3:
        return "[图片]", "media"
    if base == 34:
        try:
            ln = int(attr(content, "voicelength")) // 1000
        except Exception:
            ln = 0
        return (f"[语音 {ln}″]" if ln else "[语音]"), "voice"
    if base == 43:
        try:
            ln = int(attr(content, "playlength"))
        except Exception:
            ln = 0
        return (f"[视频 {ln}″]" if ln else "[视频]"), "media"
    if base == 47:
        return "[表情]", "media"
    if base == 49:
        kind = SUBTYPE.get(sub, "应用消息")
        title = pick(content, "title", "filename")
        desc = pick(content, "des", "descr")
        if kind == "文件":
            return f"[文件] {title}" + (f" ({desc})" if desc else ""), "file"
        if kind == "引用回复":
            return f"[引用回复] {title or pick(content, 'content')}".strip(), "text"
        if kind == "合并转发":
            d_clean = " ".join((desc or "").split())[:120]
            return f"[聊天记录] {title}" + (f"（{d_clean}）" if d_clean else ""), "link"
        if kind in ("链接", "视频链接", "音乐", "视频号"):
            url = pick(content, "url")
            if url and url.startswith(("http://", "https://")):
                return f"[{kind}: {title or url}]({url})", "link"
            return f"[{kind}] {title}", "link"
        if kind in ("转账", "红包"):
            return f"[{kind}] {title or desc}", "text"
        return f"[{kind}] {title or desc}".strip(), "link"
    if base in (10000, 10002):
        return content.strip(), "system"
    return f"[消息类型 {lt}]", "other"


HTML_HEAD = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>与%(name)s的聊天记录</title>
<style>
:root{--bg:#f5f6f7;--card:#fff;--text:#1a1a1a;--muted:#8a8f99;--me:#95ec69;--them:#fff;--line:#e6e8eb}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;line-height:1.6}
header{position:sticky;top:0;background:var(--card);border-bottom:1px solid var(--line);padding:14px 20px;z-index:9}
header h1{margin:0;font-size:17px;font-weight:600}
header p{margin:4px 0 0;font-size:12px;color:var(--muted)}
main{max-width:820px;margin:0 auto;padding:16px 16px 60px}
.day{text-align:center;margin:22px 0 12px;font-size:12px;color:var(--muted)}
.day span{background:rgba(0,0,0,.06);padding:3px 8px;border-radius:4px}
.row{display:flex;margin:10px 0;gap:8px}
.row.me{flex-direction:row-reverse}
.who{width:44px;flex:0 0 44px;font-size:11px;color:var(--muted);text-align:center;padding-top:2px;overflow:hidden}
.bubble{max-width:72%;padding:9px 12px;border-radius:6px;background:var(--them);border:1px solid var(--line);white-space:pre-wrap;word-break:break-word;font-size:14px}
.row.me .bubble{background:var(--me);border-color:#8fd45a}
.meta{font-size:11px;color:var(--muted);margin-top:4px;text-align:left}
.row.me .meta{text-align:right}
.sys{text-align:center;margin:10px 0;font-size:12px;color:var(--muted)}
.tag{display:inline-block;background:#eef3f8;color:#4a6b8a;border-radius:3px;padding:1px 5px;font-size:11px;margin-right:4px}
.stat{display:flex;gap:18px;flex-wrap:wrap;font-size:12px;color:var(--muted);margin-top:6px}
.bubble img{max-width:100%;max-height:460px;height:auto;display:block;border-radius:5px}
.bubble.img-bubble{padding:4px;line-height:0}
.bubble.img-bubble a{display:inline-block;line-height:0}
</style></head><body>
"""


def write_outputs(msgs, out_dir, name, session, trans_days=0, img_stats=None, wechat_tags=None, wechat_remark="", file_stats=None, file_by_cat=None):
    me = sum(1 for m in msgs if m["side"] == "me")
    them = sum(1 for m in msgs if m["side"] == "them")
    stem = "与" + re.sub(r'[\\/:*?"<>|]', "_", name) + "聊天记录"

    lines = [f"# 与 {name} 的聊天记录", ""]
    span = f"{msgs[0]['time']} — {msgs[-1]['time']}" if msgs else "无"
    img_line = ""
    if img_stats:
        img_line = (f"> 图片导出：{img_stats.get('exported', 0)}/{img_stats.get('image_msgs', 0)} 张已内嵌"
                    f"（本地无缓存 {img_stats.get('no_local_cache', 0)} 张）")
    file_line = ""
    if file_stats and (file_stats.get("file_msgs", 0) + file_stats.get("video_msgs", 0)) > 0:
        tot_f = file_stats.get("file_msgs", 0) + file_stats.get("video_msgs", 0)
        cat_desc = "、".join(f"{k} {v.get('total', 0)}份" for k, v in (file_by_cat or {}).items() if v.get("total"))
        file_line = (
            f"> 文件分类归档：共 {tot_f} 份（已提取原件 {file_stats.get('exported', 0)} 份"
            + (f" ｜ {cat_desc}" if cat_desc else "")
            + "）"
        )
    tags_clean = [str(t).strip() for t in (wechat_tags or []) if str(t).strip()]
    tag_line = f"> 微信标签：{', '.join(tags_clean)}" if tags_clean else ""
    remark_clean = str(wechat_remark or "").strip()
    remark_line = f"> 微信备注：{remark_clean}" if remark_clean else ""
    lines += [line for line in [
        f"> 会话：{name}（{session}）",
        tag_line,
        remark_line,
        f"> 时间范围：{span}",
        f"> 消息条数：{len(msgs)}",
        f"> 语音转写：{trans_days} 天素材已回填" if trans_days else "",
        img_line,
        file_line,
    ] if line] + [""]
    cur = None
    for m in msgs:
        if m["date"] != cur:
            cur = m["date"]
            lines += ["", f"## {cur}", ""]
        if m["kind"] == "system":
            lines.append(f"- *{m['text']}*")
        else:
            body = f"![图片]({m['img']})" if m.get("img") else m["text"]
            lines.append(f"**{m['sender']}** `{m['time'][11:]}`  {body}")
            lines.append("")
    open(os.path.join(out_dir, stem + ".md"), "w", encoding="utf-8").write("\n".join(lines))

    with open(os.path.join(out_dir, stem + ".csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["时间", "发送人", "类型", "内容"])
        for m in msgs:
            content = (m["text"] + " " + m["img"]).strip() if m.get("img") else m["text"]
            w.writerow([m["time"], m["sender"], m["kind"], content])

    parts = [HTML_HEAD.replace("%(name)s", html.escape(name))]
    parts.append(f"<header><h1>与 {html.escape(name)} 的聊天记录</h1>")
    parts.append(f"<p>{session} ｜ {span}</p>")
    parts.append(f'<div class="stat"><span>共 {len(msgs)} 条</span><span>我发出 {me}</span>'
                 f"<span>对方 {them}</span>"
                 + (f"<span>语音转写 {trans_days} 天</span>" if trans_days else "")
                 + (f"<span>图片 {img_stats.get('exported', 0)}/{img_stats.get('image_msgs', 0)}</span>"
                    if img_stats else "")
                 + "</div></header><main>")
    cur = None
    for m in msgs:
        if m["date"] != cur:
            cur = m["date"]
            parts.append(f'<div class="day"><span>{cur}</span></div>')
        if m["kind"] == "system":
            parts.append(f'<div class="sys">{html.escape(m["text"])}</div>')
            continue
        cls = "row me" if m["side"] == "me" else "row"
        tag_html = ""
        if m["kind"] in ("file", "link"):
            tag_html = f'<span class="tag">{"文件" if m["kind"] == "file" else "链接"}</span>'
        if m.get("img"):
            esc = html.escape(m["img"])
            bubble = (f'<div class="bubble img-bubble"><a href="{esc}" target="_blank">'
                      f'<img src="{esc}" alt="图片" loading="lazy"></a></div>')
        elif m.get("file_rel"):
            f_esc = html.escape(m["file_rel"])
            cat_esc = html.escape(m.get("file_cat") or "文件")
            name_esc = html.escape(m.get("file_orig") or m["text"])
            bubble = (f'<div class="bubble"><span class="tag">{cat_esc}</span>'
                      f'<a href="{f_esc}" target="_blank">{name_esc}</a></div>')
        else:
            bubble = f'<div class="bubble">{tag_html}{html.escape(m["text"])}</div>'
        parts.append(
            f'<div class="{cls}"><div class="who">{html.escape(m["sender"][:4])}</div>'
            f'<div>{bubble}<div class="meta">{m["time"]}</div></div></div>')
    parts.append("</main></body></html>")
    open(os.path.join(out_dir, stem + ".html"), "w", encoding="utf-8").write("\n".join(parts))
    return stem


HISTORY_FILE = ".chat_history.json"


def _msg_key(m):
    return (
        str(m.get("time") or ""),
        str(m.get("sender") or ""),
        str(m.get("kind") or ""),
        re.sub(r"\s+", " ", str(m.get("text") or ""))[:200],
    )


def _load_previous_history(out_dir, stem):
    """v1.2.3 incremental: load messages exported by earlier runs (history json first, then legacy CSV)."""
    hist_path = os.path.join(out_dir, HISTORY_FILE)
    if os.path.isfile(hist_path):
        try:
            doc = json.load(open(hist_path, encoding="utf-8"))
            items = doc.get("messages") if isinstance(doc, dict) else None
            if isinstance(items, list):
                return [m for m in items if isinstance(m, dict) and m.get("time")]
        except Exception:
            pass
    csv_path = os.path.join(out_dir, stem + ".csv")
    if not os.path.isfile(csv_path):
        return []
    out = []
    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            rd = csv.reader(f)
            next(rd, None)
            for row in rd:
                if len(row) < 4 or not re.match(r"^20\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", row[0].strip()):
                    continue
                t_str, sender, kind, content = row[0].strip(), row[1], row[2] or "text", row[3]
                img = ""
                m_img = re.search(r"(?:^|\s)(images/\S+)$", content)
                if kind == "image" and m_img:
                    img = m_img.group(1)
                    content = content[: m_img.start()].strip() or "[图片]"
                try:
                    ts = int(dt.datetime.strptime(t_str, "%Y-%m-%d %H:%M:%S").timestamp())
                except ValueError:
                    continue
                out.append({
                    "ts": ts, "time": t_str, "date": t_str[:10], "sender": sender,
                    "side": "me" if sender == "我" else "them", "kind": kind,
                    "text": content or "（空）", "img": img,
                    "file_rel": "", "file_cat": "", "file_orig": "",
                })
    except Exception:
        return []
    return out


def merge_incremental_messages(prev_msgs, new_msgs):
    """Union previous + newly exported messages (new ones win on identical keys), sorted by time."""
    merged = {}
    for m in prev_msgs or []:
        merged[_msg_key(m)] = m
    for m in new_msgs or []:
        merged[_msg_key(m)] = m
    return sorted(merged.values(), key=lambda m: (int(m.get("ts") or 0), str(m.get("time") or "")))


def save_history(out_dir, session, msgs):
    keep = ("ts", "time", "date", "sender", "side", "kind", "text", "img", "file_rel", "file_cat", "file_orig")
    doc = {
        "session": session,
        "updated": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "messages": [{k: m.get(k) for k in keep} for m in msgs],
    }
    with open(os.path.join(out_dir, HISTORY_FILE), "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)


def warn_if_stale_snapshot(decrypted_dir, max_age_hours=2.0):
    """Warn when the decrypted DB snapshot is old: re-decrypt is needed to see today's new messages."""
    newest = 0.0
    for root, _dirs, files in os.walk(decrypted_dir):
        for fn in files:
            if fn.endswith(".db"):
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(root, fn)))
                except OSError:
                    pass
    if newest <= 0:
        return
    age_h = (dt.datetime.now().timestamp() - newest) / 3600.0
    if age_h > max_age_hours:
        snap = dt.datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M:%S")
        print(f"[WARN] 解密快照生成于 {snap}（距今 {age_h:.1f} 小时），快照之后的新消息不会被导出；"
              f"请先重新执行「提取密钥 + 解密」刷新 decrypted 目录后再导出。")


def main():
    ap = argparse.ArgumentParser(description="导出微信 4.x 会话（语音默认回填转写）")
    ap.add_argument("--decrypted-dir", required=True)
    ap.add_argument("--session", required=True, help="会话 username（wxid 或 xxx@chatroom）")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--name", default="", help="显示名；留空自动从 contact 库读取")
    ap.add_argument("--self-wxid", default="", help="我的 wxid；用于标注「我」")
    ap.add_argument("--trans-dir", default="", help="prepare_voices.py 产出的 voice_days 目录")
    ap.add_argument("--images-dir", default="",
                    help="prepare_images.py 产出的 images 目录（缺省自动找 <out-dir>/images）")
    ap.add_argument("--since", default="", help="起始日期 YYYY-MM-DD")
    ap.add_argument("--until", default="", help="结束日期 YYYY-MM-DD")
    ap.add_argument("--tags", default="", help="联系人微信通讯录标签（逗号分隔；留空自动从 contact.db 解析）")
    ap.add_argument("--remark", default="", help="联系人微信通讯录备注（留空自动从 contact.db 解析）")
    ap.add_argument("--no-files", action="store_true", help="跳过往来文件自动提取与分类归档")
    ap.add_argument("--overwrite", action="store_true",
                    help="覆盖模式：只保留本次导出的消息（默认增量合并，保留以前导出的聊天记录）")
    args = ap.parse_args()
    warn_if_stale_snapshot(args.decrypted_dir)

    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from msg_shards import find_session_shards, load_session_messages
    except Exception as exc:  # pragma: no cover
        print(f"[NG] 缺少 msg_shards.py（请升级到 wechat-4x-decrypt v1.2.3）：{exc}")
        return 1
    shards = find_session_shards(args.decrypted_dir, args.session)
    if not shards:
        print(f"[NG] 找不到会话表 Msg_<md5> : {args.session}")
        return 1

    display = load_display_names(args.decrypted_dir, args.session)
    name = args.name or display.get(args.session, args.session)
    transcripts, trans_days = load_transcripts(args.trans_dir) if args.trans_dir else ({}, 0)

    # 图片 manifest：--images-dir 优先，否则缺省 <out-dir>/images
    images = {}
    images_dir = args.images_dir or os.path.join(args.out_dir, "images")
    man_path = os.path.join(images_dir, "manifest.json")
    if os.path.exists(man_path):
        try:
            images = json.load(open(man_path, encoding="utf-8")).get("images", {})
        except Exception:
            images = {}

    # 往来文件自动提取与分类归档：默认调用同目录 prepare_files.py 将原件按类别归入 <out-dir>/files/<分类>/ 并刷新 manifest.json
    files_man_path = os.path.join(args.out_dir, "files", "manifest.json")
    if not args.no_files:
        try:
            import subprocess as _sp
            prep_files_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prepare_files.py")
            if os.path.isfile(prep_files_py):
                pf_cmd = [
                    sys.executable,
                    prep_files_py,
                    "--decrypted-dir",
                    args.decrypted_dir,
                    "--session",
                    args.session,
                    "--out-dir",
                    args.out_dir,
                ]
                if args.self_wxid:
                    pf_cmd += ["--self-wxid", args.self_wxid]
                if args.since:
                    pf_cmd += ["--since", args.since]
                if args.until:
                    pf_cmd += ["--until", args.until]
                _sp.run(pf_cmd, capture_output=True, timeout=90)
        except Exception:
            pass
    exported_files = {}
    file_stats = None
    file_by_cat = None
    if os.path.exists(files_man_path):
        try:
            f_doc = json.load(open(files_man_path, encoding="utf-8"))
            exported_files = f_doc.get("files", {})
            file_stats = f_doc.get("stats")
            file_by_cat = f_doc.get("by_category")
        except Exception:
            exported_files = {}

    t_from = t_to = None
    try:
        if args.since:
            t_from = int(dt.datetime.strptime(args.since, "%Y-%m-%d").timestamp())
        if args.until:
            t_to = int(dt.datetime.strptime(args.until, "%Y-%m-%d").replace(
                hour=23, minute=59, second=59).timestamp())
    except ValueError:
        print("[NG] --since/--until 格式应为 YYYY-MM-DD")
        return 1

    # Merge messages from ALL message_N.db shards (local_id is only unique per shard -> key = `<shard>:<local_id>`)
    rows = load_session_messages(args.decrypted_dir, args.session, t_from=t_from, t_to=t_to)

    msgs = []
    voice_total = voice_done = 0
    img_total = img_done = 0
    for m_row in rows:
        lid, ts, lt, mc, ct = m_row["lid"], m_row["ts"], m_row["lt"], m_row["mc"], m_row["ct"]
        mkey = m_row["key"]
        content = decompress(mc, ct)
        text, kind = render(lt, content)
        if kind == "system" and not text:
            continue

        user = m_row["sender"]
        if args.self_wxid and user == args.self_wxid:
            sender, side = "我", "me"
        elif user == args.session:
            sender, side = name, "them"
        else:
            sender = display.get(user, user) or ("系统" if kind == "system" else "?")
            side = "system" if kind == "system" else "them"

        if kind == "voice":
            voice_total += 1
            m = re.search(r'voicelength="(\d+)"', content)
            sec = int(m.group(1)) / 1000 if m else 0
            trans = transcripts.get((lid, ts)) or transcripts.get(lid, "")
            if trans:
                voice_done += 1
                text = f"[语音 {sec:.0f}″] 转写：{trans}"
            elif args.trans_dir:
                text = f"[语音 {sec:.0f}″]（转写缺失）"
            else:
                text = f"[语音 {sec:.0f}″]（未转写，需跑 5.1 节语音流程）"
            kind = "voice"

        img_rel = ""
        if (lt & 0xFFFFFFFF) == 3:
            img_total += 1
            ent = images.get(mkey) or images.get(str(lid))
            if ent and ent.get("file"):
                img_rel = "images/" + ent["file"]
                img_done += 1

        file_rel = ""
        file_cat = ""
        file_orig = ""
        f_ent = exported_files.get(mkey) or exported_files.get(str(lid))
        if f_ent:
            file_cat = f_ent.get("category_label") or ""
            file_orig = f_ent.get("orig_name") or f_ent.get("file") or ""
            rel_in_files = f_ent.get("rel_path") or f_ent.get("file") or ""
            is_vid = f_ent.get("msg_kind") == "video"
            prefix_tag = (f"视频·{file_cat}" if file_cat else "视频") if is_vid else (f"文件·{file_cat}" if file_cat else "文件")
            if f_ent.get("unpacked") and isinstance(f_ent.get("unpacked_files"), list) and f_ent["unpacked_files"]:
                u_list = f_ent["unpacked_files"]
                u_by_cat = f_ent.get("unpacked_by_category") or {}
                u_summary = "、".join(f"{ck} {cv}份" for ck, cv in u_by_cat.items()) if u_by_cat else f"{len(u_list)}份"
                file_rel = "files/文件分类归档清单.md"
                text = f"[文件·压缩包已解压归类: {file_orig}（共 {len(u_list)} 份：{u_summary}）]({file_rel})"
                kind = "file"
            elif f_ent.get("cached") and rel_in_files:
                file_rel = f"files/{rel_in_files}"
                text = f"[{prefix_tag}: {file_orig or rel_in_files}]({file_rel})"
                kind = "file"
            elif kind == "file" and file_orig:
                text = f"[{prefix_tag}] {file_orig}"

        msgs.append({
            "ts": ts,
            "time": dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
            "date": dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
            "sender": sender, "side": side, "kind": kind, "text": text or "（空）",
            "img": img_rel,
            "file_rel": file_rel,
            "file_cat": file_cat,
            "file_orig": file_orig,
        })

    os.makedirs(args.out_dir, exist_ok=True)
    img_stats = {"image_msgs": img_total, "exported": img_done,
                 "no_local_cache": img_total - img_done} if img_total else None
    explicit_tags = [t.strip() for t in re.split(r"[,，、;；]+", args.tags or "") if t.strip()]
    auto_tags = []
    auto_remark = ""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from query_contacts_by_tag import get_contact_meta_for_session
        c_meta = get_contact_meta_for_session(args.decrypted_dir, args.session)
        auto_tags = list(c_meta.get("tags") or [])
        auto_remark = str(c_meta.get("remark") or "").strip()
    except Exception:
        auto_tags = []
        auto_remark = ""
    merged_tags = list(dict.fromkeys([*auto_tags, *explicit_tags]))
    final_remark = str(args.remark or auto_remark or "").strip()
    new_count = len(msgs)
    prev_count = 0
    if not args.overwrite:
        stem_guess = "与" + re.sub(r'[\\/:*?"<>|]', "_", name) + "聊天记录"
        prev_msgs = _load_previous_history(args.out_dir, stem_guess)
        prev_count = len(prev_msgs)
        msgs = merge_incremental_messages(prev_msgs, msgs)
    save_history(args.out_dir, args.session, msgs)
    stem = write_outputs(
        msgs,
        args.out_dir,
        name,
        args.session,
        trans_days,
        img_stats,
        wechat_tags=merged_tags,
        wechat_remark=final_remark,
        file_stats=file_stats,
        file_by_cat=file_by_cat,
    )

    f_stat_txt = ""
    if file_stats and (file_stats.get("file_msgs", 0) + file_stats.get("video_msgs", 0)) > 0:
        cat_txt = "、".join(f"{k}:{v.get('exported', 0)}/{v.get('total', 0)}" for k, v in (file_by_cat or {}).items())
        f_stat_txt = (
            f"往来文件消息: {file_stats.get('file_msgs', 0)}\n"
            f"已分类提取原件: {file_stats.get('exported', 0)}\n"
            f"文件未下载缓存: {file_stats.get('no_local_cache', 0)}\n"
            + (f"文件分类明细: {cat_txt}\n" if cat_txt else "")
        )

    stat = (f"消息总数: {len(msgs)}\n语音总数: {voice_total}\n"
            f"已回填转写: {voice_done}\n转写缺失: {voice_total - voice_done}\n"
            f"转写素材: {trans_days} 天\n"
            + (f"图片消息: {img_total}\n已内嵌图片: {img_done}\n图片未缓存: {img_total - img_done}\n"
               if img_total else "")
            + f_stat_txt
            + f"时间范围: {msgs[0]['time']} ~ {msgs[-1]['time']}\n" if msgs else "无消息\n")
    open(os.path.join(args.out_dir, "转写统计.txt"), "w", encoding="utf-8").write(stat)

    print(stat, end="")
    print(f"[OK] {stem}.md / .csv / .html -> {args.out_dir}")
    if not args.overwrite:
        print(f"[增量合并] 本次导出 {new_count} 条，历史已有 {prev_count} 条，合并去重后共 {len(msgs)} 条（不会覆盖以前导出的聊天记录）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
