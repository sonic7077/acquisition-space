#!/usr/bin/env python3
"""通用语音准备：定位会话语音 -> SILK 解码 WAV -> 按天拼接长音频 + 时间戳清单。

不写死任何 wxid / 路径；会话由 --session 指定，其余靠解密库里的 ID 映射自动还原。

关键映射（实测，勿混用）：
  * VoiceInfo.chat_name_id  ->  media_*.db 的 Name2Id.rowid（本脚本用这个）
  * Message.real_sender_id  ->  message_*.db 的 Name2Id.rowid
  * FTS 的 session_id       ->  message_fts.db 的 name2id.rowid（另一套，别拿语音用）

第三方依赖: pysilk（pip install pysilk --no-cache-dir）

用法:
    python prepare_voices.py --decrypted-dir decrypted \
        --session wxid_xxxxxxxxxxxx12 --out-dir out

产出:
    <out-dir>/voice_wav/<local_id>_<ts>.wav   逐条语音解码结果
    <out-dir>/voice_wav/index.json            local_id -> wav / ts / 时长
    <out-dir>/voice_days/YYYY-MM-DD.wav       按天拼接的长音频（供 AudioTranscribe）
    <out-dir>/voice_days/manifest.json        每天的 wav 路径 + 每条语音的起止秒数
    <out-dir>/voice_days/待转录清单.txt        要转录哪些天、每天多少条/多长
"""
import argparse
import collections
import datetime as dt
import glob
import io
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import wave


SR = 24000          # 微信 SILK 采样率，实测解码后与 voicelength 一致
GAP_SEC = 1.6       # 相邻语音之间插静音，便于 ASR 切分与时间戳还原
SILK_MAGIC = b"#!SILK_V3"
OPUS_MAGIC = b"#!OPUS_RAW_V1"   # 新版语音：13B magic + 3B 头 + 循环[2B LE 包长 + opus 包]


def open_ro(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def find_media_db(root):
    """找含 VoiceInfo 表的 media_*.db，多个候选时取 VoiceInfo 行数最多的。

    解密目录里常同时有 biz_media_0.db 和 media_0.db，两者都有 VoiceInfo 表，
    但 biz_media 只放少量企业消息语音（实测 1 条），主库才有全部私聊/群语音。
    按 glob 顺序取第一个会误选 biz_media 导致"Name2Id 里找不到会话"。
    """
    best, best_n = None, -1
    for p in sorted(glob.glob(os.path.join(root, "**", "*.db"), recursive=True)):
        try:
            con = open_ro(p)
            hit = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='VoiceInfo'"
            ).fetchone()
            if hit:
                n = con.execute("SELECT COUNT(*) FROM VoiceInfo").fetchone()[0]
                if n > best_n:
                    best, best_n = p, n
            con.close()
        except sqlite3.Error:
            continue
    return best


def find_chat_id(con, session):
    """从 media 库 Name2Id 取 session 对应的 rowid（= VoiceInfo.chat_name_id）。"""
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")]
    for t in tables:
        if "name2id" not in t.lower():
            continue
        cols = [c[1] for c in con.execute(f'PRAGMA table_info("{t}")')]
        name_col = next((c for c in cols if c.lower() in
                         ("user_name", "username", "name")), None)
        if not name_col:
            continue
        row = con.execute(
            f'SELECT rowid FROM "{t}" WHERE "{name_col}"=?', (session,)
        ).fetchone()
        if row:
            return int(row[0])
    return None


OGG_CRC_TABLE = []
for _i in range(256):
    _r = _i << 24
    for _ in range(8):
        _r = ((_r << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if _r & 0x80000000 else (_r << 1) & 0xFFFFFFFF
    OGG_CRC_TABLE.append(_r)


def _ogg_crc(data):
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ OGG_CRC_TABLE[((crc >> 24) & 0xFF) ^ b]
    return crc


def _ogg_page(data, serial, seq, granule, header_type):
    segs = []
    n = len(data)
    while n >= 255:
        segs.append(255)
        n -= 255
    segs.append(n)
    page = bytearray(b"OggS" + bytes([0, header_type]))
    page += struct.pack("<q", granule)
    page += struct.pack("<II", serial, seq)
    page += b"\x00\x00\x00\x00"
    page += bytes([len(segs)]) + bytes(segs) + data
    page[22:26] = struct.pack("<I", _ogg_crc(page))
    return bytes(page)


def _opus_packet_samples(pkt):
    """按 TOC 算一个 opus 包解码后的样本数（48kHz），用于 Ogg granule。"""
    if not pkt:
        return 960
    toc = pkt[0]
    cfg, code = toc >> 3, toc & 3
    if cfg < 12:
        ms = (10, 20, 40, 60)[cfg & 3]
    elif cfg < 16:
        ms = (10, 20)[cfg & 1]
    else:
        ms = (2.5, 5, 10, 20)[cfg & 3]
    if code == 0:
        cnt = 1
    elif code in (1, 2):
        cnt = 2
    else:
        cnt = (pkt[1] & 0x3F) if len(pkt) > 1 else 1
    return max(1, int(ms * 48 * max(1, cnt)))


def decode_opus(raw, sr, ffmpeg):
    """把 #!OPUS_RAW_V1 封成 Ogg Opus 再交给 ffmpeg 解码为 sr 单声道 s16 PCM。"""
    if not raw.startswith(OPUS_MAGIC):
        raise ValueError("不是 OPUS_RAW_V1")
    pos = len(OPUS_MAGIC) + 3
    packets = []
    while pos + 2 <= len(raw):
        (n,) = struct.unpack_from("<H", raw, pos)
        pos += 2
        if n == 0 or pos + n > len(raw):
            break
        packets.append(raw[pos:pos + n])
        pos += n
    if not packets:
        return None
    serial = 0x57434858
    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 1, 0, 48000, 0, 0)
    vendor = b"wechat"
    tags = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0)
    ogg = bytearray()
    ogg += _ogg_page(head, serial, 0, 0, 0x02)
    ogg += _ogg_page(tags, serial, 1, 0, 0x00)
    seq, gran = 2, 0
    for i, pkt in enumerate(packets):
        gran += _opus_packet_samples(pkt)
        ogg += _ogg_page(pkt, serial, seq, gran, 0x04 if i == len(packets) - 1 else 0x00)
        seq += 1
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(sr), "pipe:1"],
        input=bytes(ogg), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f"ffmpeg 解码 opus 失败: {proc.stderr.decode('utf-8', 'replace')[:200]}")
    return proc.stdout


def decode_one(voice_data, pysilk, sr=SR, ffmpeg=None):
    """微信语音体带前缀，SILK/OPUS 头在中间；定位后解码为 sr 单声道 PCM。"""
    raw = bytes(voice_data or b"")
    if raw.startswith(OPUS_MAGIC) or OPUS_MAGIC in raw[:64]:
        if not ffmpeg:
            raise RuntimeError("OPUS 语音需要 ffmpeg，但系统未找到")
        return decode_opus(raw, sr, ffmpeg)
    pos = raw.find(SILK_MAGIC)
    if pos < 0:
        return None
    inp, out = io.BytesIO(raw[pos:]), io.BytesIO()
    pysilk.decode(inp, out, sr)
    pcm = out.getvalue()
    return pcm or None


def main():
    ap = argparse.ArgumentParser(description="准备微信语音转写素材")
    ap.add_argument("--decrypted-dir", required=True, help="解密输出目录")
    ap.add_argument("--session", required=True, help="会话 username（wxid 或 xxx@chatroom）")
    ap.add_argument("--out-dir", required=True, help="导出目录")
    args = ap.parse_args()

    try:
        import pysilk
    except ImportError:
        print("[NG] 缺 pysilk: pip install pysilk --no-cache-dir")
        return 2

    media_db = find_media_db(args.decrypted_dir)
    if not media_db:
        print("[NG] 未找到含 VoiceInfo 的 media 库；确认解密成功且目录正确")
        return 1
    con = open_ro(media_db)
    ffmpeg = shutil.which("ffmpeg")
    chat_id = find_chat_id(con, args.session)
    if chat_id is None:
        con.close()
        print(f"[NG] media 库 Name2Id 里找不到会话: {args.session}")
        print("     群聊请确认 username 完整；私聊请用 wxid 而非备注名")
        return 1
    try:
        rows = con.execute(
            "SELECT create_time, local_id, voice_data FROM VoiceInfo "
            "WHERE chat_name_id=? ORDER BY create_time", (chat_id,)
        ).fetchall()
    except sqlite3.Error as e:
        con.close()
        print(f"[NG] 查询 VoiceInfo 失败: {e}")
        return 1
    con.close()

    if not rows:
        print(f"[=] 会话 {args.session} 无语音消息，跳过语音准备")
        return 0

    wav_dir = os.path.join(args.out_dir, "voice_wav")
    day_dir = os.path.join(args.out_dir, "voice_days")
    os.makedirs(wav_dir, exist_ok=True)
    os.makedirs(day_dir, exist_ok=True)

    index, ok, fail = {}, 0, 0
    fail_detail = []
    for ts, lid, vd in rows:
        try:
            pcm = decode_one(vd, pysilk, SR, ffmpeg)
        except Exception as e:
            pcm = None
            fail_detail.append(f"lid={lid} err={e}")
        if not pcm:
            fail += 1
            fail_detail.append(f"lid={lid} 无有效PCM(格式={bytes(vd or b'')[:16]!r})")
            continue
        path = os.path.join(wav_dir, f"{lid}_{ts}.wav")
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(pcm)
        index[str(lid)] = {"wav": path, "ts": ts,
                           "sec": round(len(pcm) / 2 / SR, 2)}
        ok += 1

    json.dump(index, open(os.path.join(wav_dir, "index.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)

    byday = collections.defaultdict(list)
    for lid, v in index.items():
        day = dt.datetime.fromtimestamp(v["ts"]).strftime("%Y-%m-%d")
        byday[day].append((v["ts"], int(lid), v["wav"]))

    manifest, todo = {}, []
    gap = b"\x00\x00" * int(SR * GAP_SEC)
    for day, items in sorted(byday.items()):
        items.sort()
        frames = bytearray()
        segs = []
        pos = 0
        for ts, lid, wav_path in items:
            with wave.open(wav_path, "rb") as w:
                pcm = w.readframes(w.getnframes())
            segs.append({"lid": lid, "ts": ts,
                         "start": round(pos / SR, 3),
                         "end": round((pos + len(pcm) // 2) / SR, 3)})
            frames += pcm
            pos += len(pcm) // 2
            frames += gap
            pos += int(SR * GAP_SEC)
        dst = os.path.join(day_dir, f"{day}.wav")
        with wave.open(dst, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(bytes(frames))
        manifest[day] = {"wav": dst, "segs": segs,
                         "duration": round(pos / SR, 1), "count": len(segs)}
        todo.append(f"{day}.wav\t{len(segs)} 条\t{pos/SR/60:.1f} 分钟")

    json.dump(manifest, open(os.path.join(day_dir, "manifest.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    todo_path = os.path.join(day_dir, "待转录清单.txt")
    with open(todo_path, "w", encoding="utf-8") as f:
        f.write("请逐天调用 AudioTranscribe 转录左侧 wav，\n")
        f.write("并把结果写入同目录 trans_YYYY-MM-DD.txt（保留 [起,止,speaker] 行首）。\n\n")
        f.write("\n".join(todo) + "\n")

    total = sum(v["sec"] for v in index.values())
    print(f"[OK] 解码 {ok} 条语音，失败 {fail} 条，总时长 {total/60:.1f} 分钟")
    if fail_detail:
        print("[WARN] 失败明细（前 10 条）:")
        for line in fail_detail[:10]:
            print("   ", line)
    print(f"[OK] 拼接 {len(manifest)} 天 -> {day_dir}")
    print(f"[OK] 待转录清单 -> {todo_path}")
    print("[NEXT] 逐天转录后，运行 export_chat.py 时加 --trans-dir 指向 voice_days 即可回填")
    return 0


if __name__ == "__main__":
    sys.exit(main())
