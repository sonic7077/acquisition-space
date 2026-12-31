#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
audio_kit.py — 音效合成库 + 混音 / BGM 铺底 / 两遍 loudnorm 母带 / 封装（纯代码，零采样素材）

从 ep01《保险公司拿你的钱去干什么了？》的 audio/make_audio.py + make_bed.py 抽出并通用化
（ep01 工程里是内联版，数值与本库逐函数一致）。

音色（返回 float32 单声道数组，SR=44100）：
  基础：sq(f,dur,vol,decay,duty) / chirp(f0,f1,dur,vol,decay,wave) / whoosh(dur,vol,seed)
        ding(f,dur,vol,decay) / thud(vol,f0,f1,dur,decay) / glitch(dur,vol,seed)
        click(vol) / pop(f0,f1,dur,vol) / coin(vol,f) / tick(f,vol)
  v2 ：wood(f,vol) 算盘珠 / abacus(n,gap,vol,f0) 一串算盘 / page(vol,dur,seed) 翻纸页
        stone(vol,dur,seed) 石头落定 / stamp(vol) 盖章（闷响+纸响）
事件：
  put(sfx, t, sig, gain=1.0)                 把一个音色贴到 sfx 轨的 t 秒处
  roll(sfx, t0, dur, base=900, n=8, vol=.085) 滚数字 tick 串
  coin_stream(sfx, t0, t1, step=.22, vol=.075, f=960) 连续金币流
  read_wav / write_wav（只读 44.1k 16bit 立体声/单声道 wav）
混音：
  voice_duck(v, N, ...)  人声闪避包络（旁白开口时 BGM 压 ~4–5dB）
  mix_final(voice_path, bed_path, sfx, out_path, dur=None, sfx_gain=0.70)
       = 旁白 + BGM×闪避 + 音效×0.70 → 软膝限幅(0.9/0.08) → mix_raw.wav
母带/封装（CLI）：
  python3 audio_kit.py bed    --mp3 audio/sweet-september.mp3 --dur 191.9 --out audio/bed.wav
  python3 audio_kit.py master --src audio/mix_raw.wav --dst audio/mix_master.wav
  python3 audio_kit.py mux    --video out/silent.mp4 --audio audio/mix_master.wav --out out/片名_1080p.mp4
  python3 audio_kit.py lufs   --src out/片名_1080p.mp4

坑：loudnorm 第二遍的参数名是 measured_I / measured_TP / measured_LRA / measured_thresh / offset /
    linear=true —— 写成 target_offset 会报 "Option not found"（offset 是输入项，target_offset 只是第一遍
    JSON 里的字段名，值可以拿来喂 offset）。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import wave

import numpy as np

SR = 44100
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"


# =====================================================================
#  基础音色
# =====================================================================
def sq(f, dur, vol=0.3, decay=18.0, duty=0.5):
    n = int(SR * dur)
    t = np.arange(n) / SR
    s = np.where((t * f) % 1.0 < duty, 1.0, -1.0)
    return (s * np.exp(-t * decay) * vol).astype(np.float32)


def chirp(f0, f1, dur, vol=0.3, decay=20.0, wave="sine"):
    n = int(SR * dur)
    t = np.arange(n) / SR
    f = f0 + (f1 - f0) * (t / dur)
    ph = 2 * np.pi * np.cumsum(f) / SR
    s = np.where(np.sin(ph) >= 0, 1.0, -1.0) if wave == "sq" else np.sin(ph)
    return (s * np.exp(-t * decay) * vol).astype(np.float32)


def whoosh(dur=0.26, vol=0.30, seed=3):
    n = int(SR * dur)
    t = np.arange(n) / SR
    rng = np.random.default_rng(seed)
    x = rng.uniform(-1, 1, n).astype(np.float32)
    out = np.empty(n, np.float32)
    acc = 0.0
    for i in range(n):
        u = i / n
        a = 0.55 - 0.45 * u
        acc = acc * (1 - a) + x[i] * a
        out[i] = acc
    out /= max(1e-6, np.abs(out).max())
    env = np.sin(np.pi * np.clip(t / dur, 0, 1)) ** 1.4
    return (out * env * vol).astype(np.float32)


def ding(f=1568.0, dur=0.55, vol=0.26, decay=7.5):
    n = int(SR * dur)
    t = np.arange(n) / SR
    s = (np.sin(2 * np.pi * f * t) * 1.0 +
         np.sin(2 * np.pi * f * 2.0 * t) * 0.35 +
         np.sin(2 * np.pi * f * 3.0 * t) * 0.15)
    s *= (1 - 0.25 * (t * f % 1.0))
    return (s * np.exp(-t * decay) * vol / 1.5).astype(np.float32)


def thud(vol=0.5, f0=95.0, f1=44.0, dur=0.28, decay=13.0):
    return chirp(f0, f1, dur, vol=vol, decay=decay, wave="sine")


def glitch(dur=0.14, vol=0.30, seed=7):
    n = int(SR * dur)
    rng = np.random.default_rng(seed)
    hold = 220
    x = np.repeat(rng.uniform(-1, 1, n // hold + 1), hold)[:n].astype(np.float32)
    t = np.arange(n) / SR
    gate = (np.sin(2 * np.pi * 22 * t) > -0.2).astype(np.float32)
    return (x * gate * np.exp(-t * 12.0) * vol).astype(np.float32)


def click(vol=0.34):
    a = sq(1046.5, 0.03, vol=vol, decay=85.0)
    b = chirp(1400, 700, 0.05, vol=vol * 0.5, decay=60.0)
    return np.concatenate([a, b])


def pop(f0=360.0, f1=820.0, dur=0.085, vol=0.30):
    return chirp(f0, f1, dur, vol=vol, decay=26.0, wave="sine")


def coin(vol=0.26, f=987.8):
    a = sq(f, 0.065, vol=vol, decay=10.0)
    b = sq(f * 1.335, 0.22, vol=vol, decay=14.0)
    return np.concatenate([a, b])


def tick(f=900.0, vol=0.09):
    return sq(f, 0.02, vol=vol, decay=100.0)


# =====================================================================
#  v2 新音色（算盘 / 翻页 / 石头 / 盖章）
# =====================================================================
def wood(f=760.0, vol=0.20):
    """算盘珠子：短木响 + 一点噪声"""
    a = sq(f, 0.022, vol=vol, decay=130.0, duty=0.3)
    rng = np.random.default_rng(int(f) % 997)
    n = int(SR * 0.012)
    nz = (rng.uniform(-1, 1, n) * np.exp(-np.arange(n) / SR * 300) * vol * 0.5).astype(np.float32)
    return np.concatenate([a, nz])


def abacus(n=7, gap=0.048, vol=0.15, f0=620.0):
    """一串算盘珠：噼里啪啦"""
    parts = []
    rng = np.random.default_rng(13)
    for k in range(n):
        f = f0 * (1.0 + 0.08 * rng.uniform(-1, 1)) + (k % 3) * 55
        parts.append(wood(f, vol * (0.75 + 0.35 * rng.random())))
        parts.append(np.zeros(int(SR * (gap * (0.7 + 0.6 * rng.random()))), np.float32))
    return np.concatenate(parts)


def page(vol=0.24, dur=0.16, seed=5):
    """翻纸页：带一点嘶的噪声横扫"""
    n = int(SR * dur)
    rng = np.random.default_rng(seed)
    x = rng.uniform(-1, 1, n).astype(np.float32)
    x = np.diff(x, prepend=0.0)          # 高通 → 更“纸”
    u = np.arange(n) / n
    env = (u ** 0.5) * np.exp(-((1 - u) * 4.5)) + 0.55 * np.exp(-u * 14)
    out = x * env * vol
    return out.astype(np.float32)


def stone(vol=0.42, dur=0.55, seed=9):
    """石头：低频隆隆 + 落定"""
    n = int(SR * dur)
    rng = np.random.default_rng(seed)
    x = rng.uniform(-1, 1, n).astype(np.float32)
    out = np.empty(n, np.float32)
    acc = 0.0
    for i in range(n):
        acc = acc * 0.988 + x[i] * 0.012
        out[i] = acc
    out /= max(1e-6, np.abs(out).max())
    t = np.arange(n) / SR
    env = np.clip(t / 0.04, 0, 1) * np.exp(-t * 6.5)
    sub = chirp(72, 38, dur, vol=0.55, decay=6.0, wave="sine")
    return (out * env * vol + sub * 0.5).astype(np.float32)


def stamp(vol=0.40):
    """盖章：闷响 + 一点纸响"""
    a = thud(vol, 130, 62, 0.18, 18.0)
    b = page(vol * 0.3, 0.1, seed=21)
    return np.concatenate([a, b])


# =====================================================================
# 事件工具（贴到 sfx 轨）
# =====================================================================
def put(sfx, t, sig, gain=1.0):
    i = int(round(t * SR))
    if i < 0 or i >= len(sfx):
        return
    j = min(len(sfx), i + len(sig))
    sfx[i:j] += sig[: j - i] * gain


def roll(sfx, t0, dur, base=900.0, n=8, vol=0.085):
    for k in range(n):
        put(sfx, t0 + 0.08 + k * (dur / n), tick(base + k * 40, vol))


def coin_stream(sfx, t0, t1, step=0.22, vol=0.075, f=960.0):
    """连续金币流：细碎、密集（ep01 起每镜点钞/落币都铺它）"""
    k = 0
    t = t0
    while t < t1:
        put(sfx, t, coin(vol * (0.7 + 0.5 * ((k * 37) % 10) / 10.0), f + (k % 4) * 45), 1.0)
        t += step * (0.8 + 0.4 * (((k * 13) % 7) / 7.0))
        k += 1


# =====================================================================
#  wav 读写 / 闪避 / 混音
# =====================================================================
def read_wav(path):
    with wave.open(path, "rb") as w:
        nch = w.getnchannels()
        sw = w.getsampwidth()
        sr = w.getframerate()
        n = w.getnframes()
        raw = w.readframes(n)
    assert sw == 2, sw
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    a = a.reshape(-1, nch)
    if nch == 1:
        a = np.repeat(a, 2, axis=1)
    if sr != SR:
        raise SystemExit(f"sample rate {sr} != {SR}")
    return a


def write_wav(path, a):
    a = np.clip(a, -0.98, 0.98)
    i = (a * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(i.tobytes())


def voice_duck(v, N, attack=0.40, release=0.022, depth=0.42, thr=0.02, full=0.10):
    """人声闪避：旁白开口时把 BGM 压下去（约 −4~−5 dB），返回 len=N 的增益包络"""
    blk = 441
    n = min(len(v), N)
    m = n // blk
    mono = v[: m * blk].mean(axis=1).reshape(m, blk)
    r = np.sqrt((mono ** 2).mean(axis=1))
    target = np.clip((r - thr) / (full - thr), 0.0, 1.0)
    env = np.zeros(m, np.float32)
    g = 0.0
    for i in range(m):
        tg = float(target[i])
        a = attack if tg > g else release
        g += (tg - g) * a
        env[i] = g
    x = (np.arange(N, dtype=np.float32) + 0.5) / blk
    e = np.interp(x, np.arange(m, dtype=np.float32) + 0.5, env).astype(np.float32)
    e = np.clip(e, 0.0, 1.0)
    return 1.0 - depth * e


def mix_final(voice_path, bed_path, sfx, out_path, dur=None, sfx_gain=0.70, soft_knee=True):
    """旁白 + BGM（人声闪避）+ 音效 → mix_raw.wav（44.1k 立体声）。返回 duck 包络。"""
    voice = read_wav(voice_path)
    bed = read_wav(bed_path)
    N = int(round(SR * dur)) if dur else len(voice)
    mix = np.zeros((N, 2), np.float32)
    v = voice[:N]
    mix[: len(v)] += v
    duck = voice_duck(v, N)
    b = bed[:N] * duck[:, None]
    mix[: len(b)] += b
    s = sfx[:N]
    mix[:, 0] += s * sfx_gain
    mix[:, 1] += s * sfx_gain
    if soft_knee:
        a = np.abs(mix)
        knee = np.where(a > 0.9, 0.9 + 0.08 * np.tanh((a - 0.9) / 0.08), a)
        mix = np.sign(mix) * knee.astype(np.float32)
    print(f"bed duck: min={duck.min():.2f} mean={duck.mean():.2f} "
          f"(voice_active_ratio={(duck < 0.8).mean():.2f})")
    print(f"voice={len(voice) / SR:.2f}s bed={len(bed) / SR:.2f}s "
          f"sfx_peak={float(np.abs(s).max()):.2f} mix_peak={float(np.abs(mix).max()):.3f}")
    write_wav(out_path, mix)
    return duck


# =====================================================================
#  BGM 铺底（sweet-september 循环 + 交叉淡入淡出 + RMS 归一）
# =====================================================================
def make_bed(mp3_path, dur, out_wav, rms_db=-32.1, xfade=1.6, fade_in=0.3, fade_out=1.4):
    """把 BGM mp3 解码并循环铺满 dur 秒 → bed.wav（RMS 对齐 -32.1dB，与 30s 样片一致）"""
    N = int(round(SR * dur))
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", mp3_path,
                          "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"],
                         capture_output=True).stdout
    x = np.frombuffer(raw, np.float32).reshape(-1, 2).copy()
    XF = int(SR * xfade)
    out = x.copy()
    while len(out) < N + XF:
        a = out[-XF:]
        b = x[:XF]
        w = np.linspace(0, 1, XF, dtype=np.float32)[:, None]
        out = np.concatenate([out[:-XF], a * (1 - w) + b * w, x[XF:]])
    out = out[:N]
    rms = float(np.sqrt(np.mean(out ** 2)))
    target = 10 ** (rms_db / 20)
    out *= target / rms
    fi, fo = int(SR * fade_in), int(SR * fade_out)
    out[:fi] *= np.linspace(0, 1, fi, dtype=np.float32)[:, None]
    out[-fo:] *= np.linspace(1, 0, fo, dtype=np.float32)[:, None]
    i = (np.clip(out, -0.98, 0.98) * 32767).astype(np.int16)
    with wave.open(out_wav, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(i.tobytes())
    print(f"{os.path.basename(out_wav)} {len(out) / SR:.2f}s  "
          f"rms={20 * np.log10(float(np.sqrt(np.mean(out ** 2)))):.1f}dB")
    return out


# =====================================================================
#  母带：两遍 loudnorm / 封装 / 响度复测
# =====================================================================
def _parse_last_json(txt):
    j0 = txt.rfind("{")
    j1 = txt.rfind("}")
    return json.loads(txt[j0:j1 + 1])


def loudnorm_master(src, dst, I=-16.0, TP=-2.0, LRA=11.0, sr=48000, linear=True):
    """两遍 loudnorm：第一遍测量，第二遍只喂 measured_* + offset（别写 target_offset）"""
    cmd1 = [FFMPEG, "-hide_banner", "-nostats", "-i", src, "-af",
            f"loudnorm=I={I}:TP={TP}:LRA={LRA}:print_format=json", "-f", "null", "-"]
    r1 = subprocess.run(cmd1, capture_output=True, text=True)
    if r1.returncode != 0:
        raise RuntimeError(r1.stderr[-1200:])
    m = _parse_last_json(r1.stderr)
    af = (f"loudnorm=I={I}:TP={TP}:LRA={LRA}"
          f":measured_I={m['input_i']}:measured_TP={m['input_tp']}"
          f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
          f":offset={m['target_offset']}:linear={'true' if linear else 'false'}")
    cmd2 = [FFMPEG, "-hide_banner", "-nostats", "-y", "-i", src, "-af", af,
            "-ar", str(sr), "-ac", "2", dst]
    r2 = subprocess.run(cmd2, capture_output=True, text=True)
    if r2.returncode != 0:
        raise RuntimeError(r2.stderr[-1200:])
    print(f"loudnorm pass1: input_i={m['input_i']} input_tp={m['input_tp']} "
          f"input_lra={m['input_lra']} input_thresh={m['input_thresh']} "
          f"target_offset={m['target_offset']}")
    return m


def mux(video, audio, out, bitrate="192k"):
    """无声母版 + 混音成品 → 成片（视频流 copy，AAC 192k 48k 立体声，faststart）"""
    cmd = [FFMPEG, "-y", "-i", video, "-i", audio, "-c:v", "copy", "-c:a", "aac",
           "-b:a", bitrate, "-ar", "48000", "-ac", "2", "-shortest",
           "-movflags", "+faststart", out]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-1200:])
    print("muxed", out)


def lufs(path):
    """ebur128 复测：返回 dict(I, LRA, peak) 并打印（成片验收口径：I≈−16 LUFS，peak≤−1 dBFS）"""
    cmd = [FFMPEG, "-hide_banner", "-nostats", "-i", path, "-filter_complex",
           "ebur128=peak=true", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    txt = r.stderr
    tail = txt[txt.rfind("Summary:"):] if "Summary:" in txt else txt
    out = {}
    mi = re.search(r"I:\s*(-?[\d.]+)\s*LUFS", tail)
    ml = re.search(r"LRA:\s*(-?[\d.]+)\s*LU", tail)
    mp = re.search(r"Peak:\s*(-?[\d.]+)\s*dBFS", tail)
    if mi:
        out["I"] = float(mi.group(1))
    if ml:
        out["LRA"] = float(ml.group(1))
    if mp:
        out["peak"] = float(mp.group(1))
    print(f"ebur128: I={out.get('I')} LUFS  LRA={out.get('LRA')} LU  Peak={out.get('peak')} dBFS")
    return out


# =====================================================================
#  CLI
# =====================================================================
def _main():
    ap = argparse.ArgumentParser(description="audio_kit — 音效/混音/母带/封装")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("bed"); p.add_argument("--mp3", required=True); p.add_argument("--dur", type=float, required=True); p.add_argument("--out", required=True); p.add_argument("--rms", type=float, default=-32.1)
    p = sub.add_parser("master"); p.add_argument("--src", required=True); p.add_argument("--dst", required=True); p.add_argument("--i", type=float, default=-16.0); p.add_argument("--tp", type=float, default=-2.0); p.add_argument("--lra", type=float, default=11.0)
    p = sub.add_parser("mux"); p.add_argument("--video", required=True); p.add_argument("--audio", required=True); p.add_argument("--out", required=True)
    p = sub.add_parser("lufs"); p.add_argument("--src", required=True)
    a = ap.parse_args()
    if a.cmd == "bed":
        make_bed(a.mp3, a.dur, a.out, rms_db=a.rms)
    elif a.cmd == "master":
        loudnorm_master(a.src, a.dst, I=a.i, TP=a.tp, LRA=a.lra)
    elif a.cmd == "mux":
        mux(a.video, a.audio, a.out)
    elif a.cmd == "lufs":
        lufs(a.src)


if __name__ == "__main__":
    _main()