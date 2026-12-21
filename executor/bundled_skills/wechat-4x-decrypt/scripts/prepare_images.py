#!/usr/bin/env python3
"""图片导出准备：定位会话图片 -> 解密微信 4.x .dat(V2) -> 转 PNG/JPG -> 与消息上下文配对。

不写死 wxid / 路径；会话由 --session 指定。
自动完成：找 attach 目录（md5(session)）、从 kvcomm 推 UIN 并推导图片密钥、
解 V2 容器（AES-128-ECB 段 + 明文中间段 + XOR 尾段）、wxgf/HEVC 用 ffmpeg 转图、
再按消息 XML 的 md5 / length 与消息配对，产出 manifest.json 供 export_chat.py 内嵌。

关键实测（微信 4.x）：
  * attach 目录名 = md5(session)；结构 <root>/xwechat_files/<账号>/msg/attach/<md5>/<YYYY-MM>/Img/
  * .dat 文件名是 32 位 hex（不是消息里的 md5），每个图有 <base>.dat 原图、
    <base>_h.dat 高清(png)、<base>_t.dat 缩略(jpg)
  * V2 头 15 字节: 07 08 56 32 08 07 | u32 aes_size | u32 xor_size | 01
  * 图片密钥: AES key = md5(str(数字code)+self_wxid)[:16] 的 ASCII；XOR key = code & 0xFF
    数字 code 取 kvcomm 的 key_<code>_*.statistic 文件名：
      Windows: %APPDATA%/Tencent/xwechat/<net*>/kvcomm
      macOS:   ~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/<net*>/kvcomm
    self_wxid 用去掉账号目录 4 位 hex 后缀后的 wxid（消息表 username 同格式）
  * 原图 .dat 解出来通常是 wxgf（内含 Annex-B HEVC）；_h 直接是 PNG，_t 直接是 JPEG
  * 配对: 消息 XML 的 md5 == md5(解出 wxgf)（部分命中）；没有 md5 时
    消息 XML 的 length == len(解出 wxgf)（全量命中，主键）

第三方依赖:
  pycryptodome（pip install pycryptodome --no-cache-dir）— AES-128-ECB
  ffmpeg（可选，wxgf/HEVC -> png 用；缺省时回退 _h/_t 图）

用法:
    python prepare_images.py --decrypted-dir decrypted --session wxid_xxx \
        --out-dir out [--self-wxid <self-wxid>] [--wechat-root D:/WeChat/信息存储] [--uin <UIN>]

产出:
    <out-dir>/images/                        导出的图片（面向上下文命名）
    <out-dir>/images/manifest.json           local_id -> {file,src,match,...}
"""
import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile

try:
    from Crypto.Cipher import AES
except ImportError:  # pragma: no cover
    print("[NG] 缺少 pycryptodome，请先: pip install pycryptodome --no-cache-dir")
    sys.exit(1)

try:
    import zstandard
except ImportError:
    print("[NG] 缺少 zstandard，请先: pip install zstandard --no-cache-dir")
    sys.exit(1)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
DZ = zstandard.ZstdDecompressor()
FFMPEG = shutil.which("ffmpeg")


# --------------------------------------------------------------------------- #
# 基础读写
# --------------------------------------------------------------------------- #
def open_ro(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def find_msg_table(root, session):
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


def decompress(v, ct):
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    raw = bytes(v)
    if ct == 4 or raw[:4] == ZSTD_MAGIC:
        try:
            return DZ.decompress(raw, max_output_size=1 << 24).decode("utf-8", "replace")
        except Exception:
            try:
                return DZ.stream_reader(raw).read().decode("utf-8", "replace")
            except Exception:
                return ""
    return raw.decode("utf-8", "replace")


# --------------------------------------------------------------------------- #
# 图片密钥（UIN -> AES/XOR）
# --------------------------------------------------------------------------- #
def _kvcomm_candidate_uins():
    """从 kvcomm/key_<UIN>_*.statistic 文件名提取候选 UIN（数字 code）。

    Windows: %APPDATA%/Tencent/xwechat/<net*>/kvcomm/key_*.statistic
    macOS:   ~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/*/kvcomm
             （以及 Caches / Application Support 下的 kvcomm 镜像位置）
    """
    pats = []
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data")
        pats += [
            os.path.join(base, "Documents", "app_data", "*", "kvcomm", "key_*.statistic"),
            os.path.join(base, "Documents", "xwechat_files", "*", "kvcomm", "key_*.statistic"),
            os.path.join(base, "Library", "Application Support", "com.tencent.xinWeChat",
                         "*", "kvcomm", "key_*.statistic"),
            os.path.join(base, "Library", "Caches", "com.tencent.xinWeChat", "*", "kvcomm",
                         "key_*.statistic"),
        ]
        # 部分安装把 kvcomm 放在更深的缓存子目录里
        pats += [
            os.path.join(base, "Library", "Caches", "com.tencent.xinWeChat", "**", "kvcomm",
                         "key_*.statistic"),
            os.path.join(base, "Library", "Application Support", "com.tencent.xinWeChat", "**",
                         "kvcomm", "key_*.statistic"),
        ]
    else:
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            pats += [
                os.path.join(appdata, "Tencent", "xwechat", "*", "kvcomm", "key_*.statistic"),
                os.path.join(appdata, "Tencent", "xwechat", "kvcomm", "key_*.statistic"),
            ]
    out = []
    for pat in pats:
        for f in glob.glob(pat, recursive=True):
            name = os.path.basename(f)
            m = re.search(r"key_+(\d+)_", name) or re.search(r"key_+(\d+)", name)
            if m and m.group(1) not in out:
                out.append(m.group(1))
    return out


def derive_keys(uin: int, wxid: str):
    aes_key = hashlib.md5(f"{uin}{wxid}".encode("utf-8")).hexdigest()[:16].encode("ascii")
    xor_key = uin & 0xFF
    return aes_key, xor_key


def unpad_pkcs7(data: bytes) -> bytes:
    if not data:
        return data
    p = data[-1]
    if 1 <= p <= 16 and data[-p:] == bytes([p]) * p:
        return data[:-p]
    return data


def decrypt_v2(data: bytes, aes_key: bytes, xor_key: int):
    """微信 4.x .dat V2 解密；返回明文 bytes，失败返回 None。

    V2 头 15 字节: magic(6) + aes_size(u32 LE) + xor_size(u32 LE) + flag(0x01)
    文件体: [AES-128-ECB 密文(长度 aes_size 向上取整到 16 字节)] [明文中间段] [XOR 尾段]
    """
    if len(data) < 15:
        return None
    if data[:6].startswith(b"\x07\x08V"):
        aes_size, xor_size = struct.unpack("<II", data[6:14])
        body = data[15:]
        aes_len = aes_size + (16 - aes_size % 16)
        if aes_len > len(body):
            return None
        try:
            dec = AES.new(aes_key, AES.MODE_ECB).decrypt(body[:aes_len])
        except Exception:
            return None
        dec = unpad_pkcs7(dec)
        rest = body[aes_len:]
        if xor_size > len(rest):
            return None
        mid = rest[:len(rest) - xor_size] if xor_size else rest
        tail = rest[len(rest) - xor_size:] if xor_size else b""
        if tail:
            tail = bytes(b ^ xor_key for b in tail)
        return dec + mid + tail
    # 兼容：明文 jpg/png
    if data[:3] == b"\xff\xd8\xff" or data[:4] == b"\x89PNG":
        return data
    return None


def _looks_like_image(out):
    if not out:
        return False
    return (out[:4] == b"wxgf" or out[:3] == b"\xff\xd8\xff"
            or out[:4] == b"\x89PNG" or out[:4] == b"RIFF")


def _clean_wxid(name):
    """账号目录/带后缀 wxid -> 解密用 wxid（去掉末尾 4 位 hex 后缀）。

    Windows 账号目录形如 abcd1234_8ea7 / wxid_xxx_1a2b；
    macOS 账号目录形如 wxid_xxxx_a91a。消息表里的 username 是不带后缀的 wxid。
    """
    name = (name or "").rstrip("/\\")
    m = re.match(r"^(.+)_[0-9a-fA-F]{4}$", name)
    return m.group(1) if m else name


def _pick_self_wxid(account_dir, given):
    if given:
        return _clean_wxid(given)
    # 账号目录名一般形如 <self-wxid>_xxxx -> 去掉末尾 4 位后缀
    return _clean_wxid(os.path.basename(account_dir.rstrip("/\\")))


def find_attach_dir(session, wechat_root=""):
    """找 <root>/xwechat_files/<account>/msg/attach/<md5(session)>；返回 (attach_dir, account_dir, root)。"""
    md5s = hashlib.md5(session.encode()).hexdigest()
    roots = []
    if wechat_root:
        roots = [wechat_root]
    else:
        try:
            import find_wechat
            roots = find_wechat.data_roots()
        except Exception:
            roots = []
        if sys.platform == "darwin":
            fallbacks = (
                "~/Library/Containers/com.tencent.xinWeChat/Data/Documents",
                "~/Library/Containers/com.tencent.xinWeChat/Data/Library/Application Support/com.tencent.xinWeChat",
                "~/Documents",
            )
        else:
            fallbacks = (r"D:\WeChat\信息存储", "~/Documents")
        for d in fallbacks:
            d = os.path.expanduser(d)
            if os.path.isdir(d):
                roots.append(d)
    seen = set()
    for r in roots:
        for acc in glob.glob(os.path.join(r, "xwechat_files", "*")):
            key = (r, acc)
            if key in seen:
                continue
            seen.add(key)
            ad = os.path.join(acc, "msg", "attach", md5s)
            if os.path.isdir(ad):
                return ad, acc, r
    return None, None, roots[0] if roots else ""


# --------------------------------------------------------------------------- #
# 解密 + 转图
# --------------------------------------------------------------------------- #
def _walk_imgs(attach_dir):
    """{(base): {'o':path,'h':path,'t':path,'month':...}}，只收 Img 目录。"""
    out = {}
    for root, _, files in os.walk(attach_dir):
        if os.path.basename(root) != "Img":
            continue
        for fn in files:
            if not fn.endswith(".dat"):
                continue
            base = fn[:-4]
            kind = "o"
            if base.endswith("_t"):
                base, kind = base[:-2], "t"
            elif base.endswith("_h"):
                base, kind = base[:-2], "h"
            rec = out.setdefault(base, {})
            rec[kind] = os.path.join(root, fn)
            rec["_dir"] = root
    return out


def _png_size(data):
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            return int(w), int(h)
    except Exception:
        pass
    return None


def _jpeg_size(data):
    try:
        i = 2
        while i < len(data) - 8:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seglen = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return int(w), int(h)
            i += 2 + seglen
    except Exception:
        pass
    return None


def _wxgf_to_hevc(data: bytes) -> bytes:
    """wxgf 里 HEVC Annex-B 从第一个 00 00 00 01 开始。"""
    i = data.find(b"\x00\x00\x00\x01")
    return data[i:] if i >= 0 else b""


def _ffmpeg_hevc_to_png(hevc: bytes, out_path: str) -> bool:
    """解 wxgf 里的 HEVC。

    注意：不少 wxgf 有 **2 帧**（第 1 帧是空白占位，第 2 帧才是真图），
    只解第一帧会得到全白图。这里解出全部帧、取文件最大的一帧。
    """
    if not FFMPEG:
        return False
    td = tempfile.mkdtemp(prefix="wxhevc_")
    try:
        src = os.path.join(td, "s.hevc")
        with open(src, "wb") as f:
            f.write(hevc)
        pat = os.path.join(td, "f_%03d.png")
        r = subprocess.run(
            [FFMPEG, "-y", "-loglevel", "error", "-f", "hevc", "-i", src, pat],
            capture_output=True, timeout=120,
        )
        frames = sorted(glob.glob(os.path.join(td, "f_*.png")))
        if not frames:
            return False
        pick = max(frames, key=os.path.getsize)
        if os.path.getsize(pick) == 0:
            return False
        shutil.copyfile(pick, out_path)
        return True
    except Exception:
        return False
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _save_decoded(out_bytes: bytes, out_path_stem: str):
    """把已解密的图（wxgf / jpeg / png）存成文件；返回 (path, src_tag, wxh)。"""
    if out_bytes[:4] == b"wxgf":
        if FFMPEG:
            p = out_path_stem + ".png"
            if _ffmpeg_hevc_to_png(_wxgf_to_hevc(out_bytes), p):
                w = open(p, "rb").read()
                return p, "wxgf", _png_size(w)
        return None, "wxgf-noffmpeg", None
    if out_bytes[:3] == b"\xff\xd8\xff":
        p = out_path_stem + ".jpg"
        open(p, "wb").write(out_bytes)
        return p, "jpeg", _jpeg_size(out_bytes)
    if out_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        p = out_path_stem + ".png"
        open(p, "wb").write(out_bytes)
        return p, "png", _png_size(out_bytes)
    return None, "unknown", None


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="微信 4.x 图片导出准备（解密 .dat + 上下文配对）")
    ap.add_argument("--decrypted-dir", required=True)
    ap.add_argument("--session", required=True, help="会话 username（wxid 或 xxx@chatroom）")
    ap.add_argument("--out-dir", required=True, help="导出目录；图片落在 <out-dir>/images/")
    ap.add_argument("--self-wxid", default="", help="我的 wxid（文件名/标注用；缺省从账号目录推）")
    ap.add_argument("--wechat-root", default="", help="微信数据根目录（含 xwechat_files 的目录）")
    ap.add_argument("--uin", default="", help="强制指定 UIN（缺省从 kvcomm 文件名推导）")
    ap.add_argument("--no-copy", action="store_true", help="仅生成 manifest，不重新转图")
    args = ap.parse_args()

    db, table = find_msg_table(args.decrypted_dir, args.session)
    if not db:
        print(f"[NG] 找不到会话表 Msg_<md5> : {args.session}")
        return 1

    attach, acc_dir, root = find_attach_dir(args.session, args.wechat_root)
    if not attach:
        print("[NG] 找不到图片 attach 目录（ms/attach/<md5(session)>）。")
        print("     确认微信账号 xwechat_files 目录存在，或用 --wechat-root 指定。")
        return 1

    self_wxid = _pick_self_wxid(acc_dir, args.self_wxid)
    print(f"attach: {attach}")
    print(f"账号目录: {acc_dir} | self_wxid: {self_wxid}")
    if not args.self_wxid and self_wxid == os.path.basename(acc_dir):
        print("[WARN] 未能从账号目录自动剥离 4 位后缀，self_wxid 可能不对；建议用 --self-wxid 显式指定")

    files = _walk_imgs(attach)
    if not files:
        print("[NG] attach 目录下没有 Img/*.dat")
        return 1
    print(f"本地图片 base: {len(files)}")

    # 候选 UIN + 密钥验证（用一个小 _t.dat 试解，能出图即对）
    cands = ([args.uin] if args.uin else _kvcomm_candidate_uins())
    uin = None
    aes_key = xor_key = None
    sample = None
    for rec in files.values():
        if "t" in rec:
            sample = rec["t"]; break
        if "h" in rec:
            sample = rec["h"]; break
        if "o" in rec:
            sample = rec["o"]; break
    if not sample:
        print("[NG] 没有可试解的 .dat 样本")
        return 1
    sdata = open(sample, "rb").read()
    for c in cands:
        try:
            u = int(c)
        except ValueError:
            continue
        ak, xk = derive_keys(u, self_wxid)
        if _looks_like_image(decrypt_v2(sdata, ak, xk) or b""):
            uin, aes_key, xor_key = u, ak, xk
            break
    if uin is None:
        print("[NG] 图片密钥验证失败；候选 UIN:", cands or "(空)",
              "。请确认微信在运行过（kvcomm 有数据），或 --uin 手动指定数字 code。")
        if sys.platform == "darwin":
            print("     macOS 可检查: ls ~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/*/kvcomm/key_*.statistic")
        return 1
    print(f"图片密钥: UIN={uin} aes_key={aes_key.decode()} xor=0x{xor_key:02x}")

    # ---------- 解密所有原图，建 md5 / length 索引 ----------
    bases = {}
    for base, rec in files.items():
        info = {"paths": rec}
        if "o" in rec:
            try:
                raw = open(rec["o"], "rb").read()
            except OSError:
                raw = b""
            out = decrypt_v2(raw, aes_key, xor_key) if raw else None
            info["o_bytes"] = out
            if out:
                info["md5"] = hashlib.md5(out).hexdigest()
                info["len"] = len(out)
        bases[base] = info

    by_md5, by_len = {}, {}
    for b, info in bases.items():
        if info.get("md5"):
            by_md5.setdefault(info["md5"], []).append(b)
            by_len.setdefault(info["len"], []).append(b)

    # ---------- 读图片消息（local_type 低 32 位 == 3） ----------
    id2name = load_name2id(db)
    con = open_ro(db)
    rows = con.execute(
        f'SELECT local_id, create_time, real_sender_id, message_content, '
        f'WCDB_CT_message_content FROM "{table}" '
        f'WHERE (local_type & 4294967295) = 3 ORDER BY create_time, sort_seq'
    ).fetchall()
    con.close()

    img_dir = os.path.join(args.out_dir, "images")
    os.makedirs(img_dir, exist_ok=True)
    # 幂等：清掉上一次 manifest 列出的图片，避免重跑时同名冲突生成 _2
    _old_man = os.path.join(img_dir, "manifest.json")
    if os.path.exists(_old_man):
        try:
            for _ent in json.load(open(_old_man, encoding="utf-8")).get("images", {}).values():
                _f = _ent.get("file")
                if _f:
                    try:
                        os.remove(os.path.join(img_dir, _f))
                    except OSError:
                        pass
        except Exception:
            pass

    # 先建立 md5 / length -> 消息列表
    msg_list = []
    for lid, ts, sid, mc, ct in rows:
        content = decompress(mc, ct)
        m_md5 = re.search(r'(?<![a-zA-Z])md5="([0-9a-fA-F]+)"', content)
        m_len = re.search(r'(?<![a-zA-Z])length="(\d+)"', content)
        msg_list.append({
            "lid": lid, "ts": ts, "sid": sid,
            "md5": m_md5.group(1).lower() if m_md5 else "",
            "length": int(m_len.group(1)) if m_len else 0,
            "content": content,
        })

    def _pick(msg):
        """按 md5 优先、length 兜底，返回 (base, method)。"""
        if msg["md5"] and msg["md5"] in by_md5:
            return by_md5[msg["md5"]][0], "md5"
        cand = by_len.get(msg["length"], []) if msg["length"] else []
        if len(cand) == 1:
            return cand[0], "length"
        if len(cand) > 1 and msg["md5"]:
            for b in cand:
                if bases[b].get("md5") == msg["md5"]:
                    return b, "md5"
        return None, ""

    def _who(sid):
        u = id2name.get(sid, "")
        return "我" if (self_wxid and u == self_wxid) else "对方"

    images = {}
    used_bases = set()
    n_md5 = n_len = n_miss = n_fail = 0
    for msg in msg_list:
        base, method = _pick(msg)
        if not base:
            n_miss += 1
            continue
        if method == "md5":
            n_md5 += 1
        else:
            n_len += 1

        ts_str = dt.datetime.fromtimestamp(msg["ts"]).strftime("%Y%m%d_%H%M%S")
        who = _who(msg["sid"])
        stem = os.path.join(img_dir, f"{ts_str}_{who}")
        # 同名冲突（同秒同人）-> 加序号
        if os.path.exists(stem + ".png") or os.path.exists(stem + ".jpg"):
            k = 2
            while os.path.exists(f"{stem}_{k}.png") or os.path.exists(f"{stem}_{k}.jpg"):
                k += 1
            stem = f"{stem}_{k}"

        info = bases[base]
        out_path, src, wh = _save_decoded(info.get("o_bytes") or b"", stem)
        if out_path is None:
            # 回退 1: _h.dat（通常直出 PNG）
            if "h" in info["paths"]:
                try:
                    hb = decrypt_v2(open(info["paths"]["h"], "rb").read(), aes_key, xor_key)
                except OSError:
                    hb = None
                if hb:
                    out_path, src, wh = _save_decoded(hb, stem)
            # 回退 2: _t.dat（通常直出 JPEG 缩略图）
            if out_path is None and "t" in info["paths"]:
                try:
                    tb = decrypt_v2(open(info["paths"]["t"], "rb").read(), aes_key, xor_key)
                except OSError:
                    tb = None
                if tb:
                    out_path, src, wh = _save_decoded(tb, stem)
        if out_path is None:
            n_fail += 1
            continue

        used_bases.add(base)
        images[str(msg["lid"])] = {
            "file": os.path.basename(out_path),
            "src": src,
            "match": method,
            "w": wh[0] if wh else None,
            "h": wh[1] if wh else None,
            "md5": bases[base].get("md5", ""),
        }

    manifest = {
        "session": args.session,
        "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "images": images,
        "stats": {
            "image_msgs": len(msg_list),
            "exported": len(images),
            "no_local_cache": n_miss,
            "convert_failed": n_fail,
            "matched_by_md5": n_md5,
            "matched_by_length": n_len,
            "local_bases": len(bases),
        },
    }
    man_path = os.path.join(img_dir, "manifest.json")
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    st = manifest["stats"]
    print(f"图片消息: {st['image_msgs']} | 已导出: {st['exported']} "
          f"(md5 {n_md5} / length {n_len}) | 本地无缓存: {st['no_local_cache']} "
          f"| 转图失败: {n_fail}")
    print(f"[OK] 图片写入 {img_dir}（manifest: {man_path}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
