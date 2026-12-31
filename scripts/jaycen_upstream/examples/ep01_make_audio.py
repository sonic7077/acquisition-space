#!/usr/bin/env python3
"""正片 v2 声轨：旁白 + BGM 铺底（sweet-september，人声闪避）+ 纯代码合成 8-bit 音效（逐帧对位）。
输出 audio/mix_raw.wav（44.1k 立体声，191.9s），再交给 ffmpeg 两遍 loudnorm 母带。
v2 音效升级：新增 算盘 / 翻纸页 / 石头 / 盖章 音色；金币流改成连续细碎声；滚数字出 tick；
BGM 在人声出现时自动让位（约 −4dB）。
"""
import json
import os
import wave
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SR = 44100
DUR = 191.9
N = int(round(SR * DUR))

_c = json.load(open(os.path.join(ROOT, "out", "cues_times.json")))
STARTS = _c["starts"]
ENDS = _c["ends"]
CUTS = [28.95, 39.66, 52.88, 67.00, 76.72, 80.00, 97.92, 128.60, 155.68]


def C(i):
    return STARTS[i]


# ---------------------------------------------------------------- 基础音色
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


# ---------------------------------------------------------------- v2 新音色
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


# ---------------------------------------------------------------- 时间线（v2 · 67 句 / 10 镜头 / 9 切点）
def build_sfx():
    sfx = np.zeros(N, np.float32)

    def put(t, sig, gain=1.0):
        i = int(round(t * SR))
        if i < 0 or i >= N:
            return
        j = min(N, i + len(sig))
        sfx[i:j] += sig[: j - i] * gain

    def roll(t0, dur, base=900.0, n=8, vol=0.085):
        for k in range(n):
            put(t0 + 0.08 + k * (dur / n), tick(base + k * 40, vol))

    def coin_stream(t0, t1, step=0.22, vol=0.075, f=960.0):
        """连续金币流：细碎、密集"""
        k = 0
        t = t0
        while t < t1:
            put(t, coin(vol * (0.7 + 0.5 * ((k * 37) % 10) / 10.0), f + (k % 4) * 45), 1.0)
            t += step * (0.8 + 0.4 * (((k * 13) % 7) / 7.0))
            k += 1

    # 切点转场 whoosh（9 处）
    for k, cy in enumerate(CUTS):
        put(cy - 0.21, whoosh(0.42, 0.28, seed=41 + k))

    # ============ 镜头 0：夜市街口（0–28.95） ============
    put(0.34, whoosh(0.22, 0.16, seed=10))               # 名片滑入
    put(0.55, pop(380, 760, 0.09, 0.22))                 # 翻牌屏
    k = 0
    t = 0.42
    while t < C(7) - 0.2:
        put(t, coin(0.13, 880 + (k % 3) * 60))
        t += 0.84
        k += 1
    put(C(2), pop(400, 800, 0.09, 0.24))                 # 主角指向牌面 + 保费箱开盖
    put(C(3), tick(700, 0.1))
    roll(C(3) + 0.05, 1.2, 860, 8)
    put(C(3) + 1.3, ding(1568.0, 0.5, 0.22))
    put(C(4) - 0.02, glitch(0.10, 0.18, seed=31))
    roll(C(4) + 0.05, 1.2, 780, 8)
    put(C(4) + 1.32, ding(1318.5, 0.5, 0.20))
    put(C(5), pop(420, 880, 0.08, 0.24))
    put(C(5) + 0.06, coin(0.20, 1046.5))
    put(C(6), pop(460, 760, 0.07, 0.16))
    put(C(7) - 0.02, glitch(0.10, 0.20, seed=32))
    put(C(7) + 0.04, thud(0.36, 95, 46, 0.26, 13.0))
    put(C(7) + 0.16, ding(1174.7, 0.45, 0.18))
    put(C(8) + 0.02, thud(0.40, 100, 48, 0.28, 13.0))    # 黑团冒出
    put(C(8) + 0.05, pop(420, 260, 0.09, 0.22))
    put(C(8) + 0.10, ding(1318.5, 0.5, 0.20))
    put(C(9), pop(500, 860, 0.07, 0.18))

    # ============ 镜头 1a：账房宽景（28.95–39.66） ============
    put(C(10), pop(380, 760, 0.09, 0.24))                # 牌匾 + 分流
    put(C(10) + 0.06, abacus(7, 0.05, 0.15))             # 算盘：分三只口袋
    put(C(11) + 0.08, coin(0.22))
    coin_stream(C(11) + 0.5, C(14) - 0.3, step=0.22, vol=0.075, f=940.0)
    roll(C(13) + 0.05, 1.4, 800, 9)
    put(C(13) + 1.62, ding(1568.0, 0.5, 0.22))           # 2.4 万亿落定

    # ============ 镜头 2a：准备金特写（39.66–52.88） ============
    put(C(14), pop(400, 780, 0.09, 0.26))                # 第二只口袋
    put(C(14) + 0.08, coin(0.22, 880))
    coin_stream(C(14) + 0.55, C(18) + 0.2, step=0.24, vol=0.085, f=820.0)   # 金币落进保险柜
    put(C(15) + 0.1, tick(640, 0.09))                    # 时间轴
    put(C(15) + 0.9, tick(700, 0.09))
    put(C(16), pop(420, 820, 0.08, 0.20))
    put(C(16) + 0.06, coin(0.16, 1100))
    put(C(17), pop(400, 760, 0.08, 0.22))                # 责任准备金闪名
    put(C(17) + 0.05, ding(1318.5, 0.45, 0.20))
    t = C(17) + 0.05                                      # 转盘咔哒
    while t < C(18) - 0.15:
        put(t, tick(560, 0.06))
        t += 0.14
    put(C(18), thud(0.34, 100, 50, 0.24, 14.0))          # 借条「欠未来的账」
    put(C(18) + 0.03, page(0.22, 0.14, seed=61))

    # ============ 镜头 1b：账房宽景（52.88–67.0） ============
    put(C(19), pop(400, 780, 0.09, 0.26))                # 第三只口袋
    put(C(19) + 0.08, coin(0.22, 1046.5))
    for i in range(4):
        put(C(20) + (0, 0.65, 1.35, 2.05)[i], pop(420 + i * 45, 800 + i * 45, 0.07, 0.20))
    put(C(22) + 0.02, chirp(900, 320, 0.22, vol=0.22, decay=10.0))
    put(C(22) + 0.1, abacus(6, 0.05, 0.14))
    put(C(22) + 0.62, coin(0.24))
    put(C(22) + 0.72, pop(360, 640, 0.10, 0.24))
    for k, dt in enumerate((0.95, 1.25, 1.55)):
        put(C(22) + dt, coin(0.16, 900 + k * 90))
    coin_stream(C(22) + 1.9, C(24) - 0.55, step=0.2, vol=0.07, f=980.0)
    put(C(23) + 0.15, sq(1568, 0.04, 0.12, 55.0))        # ✓
    put(C(23) + 0.30, ding(2093.0, 0.3, 0.16))

    # ============ 镜头 2b：打盹近景（67.0–76.72） ============
    put(C(24), pop(360, 700, 0.09, 0.22))                # Zzz
    put(C(24) + 0.5, tick(680, 0.07))
    put(C(24) + 1.0, tick(620, 0.06))
    put(C(25) - 0.02, glitch(0.10, 0.18, seed=51))
    put(C(25) + 0.04, chirp(300, 700, 0.20, vol=0.18, decay=10.0))   # 齿轮转起
    put(C(25) + 0.12, abacus(5, 0.045, 0.12, f0=720))
    put(C(25) + 0.2, ding(1568.0, 0.4, 0.20))
    for dt in (0.55, 1.0, 1.45):
        put(C(25) + dt, coin(0.15, 920 + int(dt * 100) % 120))
    put(C(26) + 0.02, thud(0.36, 110, 55, 0.24, 14.0))   # 法律书
    put(C(26) + 0.06, page(0.24, 0.16, seed=62))
    put(C(26) + 0.10, ding(1318.5, 0.45, 0.18))

    # ============ 镜头 2c：翻法条书（76.72–80.0） ============
    for k, ft in enumerate((C(27) - 0.05, C(27) + 0.42, C(27) + 0.86)):
        put(ft, page(0.30, 0.18, seed=70 + k))            # 三次翻页
    put(C(27) - 0.05, whoosh(0.34, 0.14, seed=73))       # 放大镜滑入
    put(C(27) + 0.12, ding(1046.5, 0.4, 0.14))
    put(C(27) + 1.0, ding(1568.0, 0.4, 0.14))

    # ============ 镜头 2d：法条碑（80.0–97.92） ============
    put(CUTS[5] + 0.0, stone(0.46, 0.6, seed=81))        # 石碑落定
    put(CUTS[5] + 0.1, thud(0.42, 90, 44, 0.30, 12.0))
    put(C(28) + 0.02, ding(1174.7, 0.4, 0.16))
    put(C(29), pop(400, 760, 0.08, 0.22))
    for i, (ci, f) in enumerate(((30, 1318.5), (31, 1480.0), (32, 1760.0), (33, 1975.5))):
        put(C(ci), pop(420 + i * 20, 800 + i * 20, 0.08, 0.26))
        put(C(ci) + 0.14, ding(f, 0.35, 0.18))
    put(C(34), ding(2637.0, 0.35, 0.12))
    for i in range(4):
        put(C(34) + i * 0.18, tick(1000 + i * 90, 0.08))

    # ============ 镜头 3：分配盘（97.92–128.60） ============
    roll(C(35) + 0.05, 1.7, 840, 12)
    put(C(35) + 0.1, abacus(8, 0.05, 0.13, f0=640))
    put(C(35) + 1.85, ding(1568.0, 0.5, 0.22))           # 38.48 万亿落定
    put(C(36) + 0.1, pop(420, 760, 0.07, 0.16))
    for ci, f in ((37, 1318.5), (38, 1480.0)):
        put(C(ci), pop(380, 720, 0.09, 0.22))
        put(C(ci) + 0.16, ding(f, 0.35, 0.18))
    for dt, f in ((0, 1568.0), (1.12, 1760.0)):          # 股票 10.1 / 基金 5.3
        put(C(39) + dt, pop(380, 720, 0.09, 0.22))
        put(C(39) + dt + 0.16, ding(f, 0.35, 0.18))
    put(C(40), pop(430, 760, 0.08, 0.22))                # 两项 15.4%
    put(C(40) + 0.14, click(0.24))
    put(C(41), pop(380, 720, 0.09, 0.22))
    put(C(41) + 0.16, ding(1975.5, 0.35, 0.18))
    put(C(42), pop(380, 720, 0.09, 0.22))
    put(C(42) + 0.16, ding(2217.5, 0.35, 0.18))
    put(C(43) - 0.02, glitch(0.10, 0.18, seed=61))
    put(C(43) + 0.05, stamp(0.44))                       # 红章「大头」
    put(C(43) + 0.12, ding(1568.0, 0.45, 0.20))
    put(C(44), pop(380, 700, 0.08, 0.20))                # 小合同
    put(C(44) + 0.06, page(0.2, 0.12, seed=64))

    # ============ 镜头 4：监管室（128.60–155.68） ============
    put(C(45), pop(380, 760, 0.09, 0.24))
    put(C(48) - 0.02, tick(700, 0.1))
    roll(C(48) + 0.0, 1.4, 820, 10)
    put(C(48) + 1.58, ding(1568.0, 0.5, 0.22))
    put(C(49) + 0.02, glitch(0.10, 0.18, seed=71))       # 红线 100%
    put(C(49) + 0.10, ding(1174.7, 0.4, 0.18))
    put(C(50), pop(400, 780, 0.08, 0.22))                # 高出红线（绿弧）
    put(C(50) + 0.08, ding(1760.0, 0.4, 0.18))
    put(C(51), pop(380, 760, 0.09, 0.24))                # 右面板
    roll(C(52) - 0.02, 1.8, 760, 12)                     # 折线逐段画出
    put(C(53) + 0.1, ding(1760.0, 0.45, 0.20))           # 5.4% 落定
    put(C(54), pop(400, 780, 0.09, 0.24))                # 补回准备金
    put(C(54) + 0.10, coin(0.20, 987.8))

    # ============ 镜头 5：回到夜市（155.68–191.9） ============
    put(C(55), pop(380, 760, 0.09, 0.22))
    for ci, f in ((56, 1318.5), (57, 1568.0), (58, 1760.0)):   # 三格木架依次点亮
        put(C(ci), pop(420, 780, 0.08, 0.24))
        put(C(ci) + 0.05, coin(0.18, f))
        put(C(ci) + 0.22, ding(f, 0.35, 0.16))
    put(C(59), thud(0.32, 110, 55, 0.20, 16.0))          # 金条横幅
    put(C(59) + 0.06, pop(400, 760, 0.08, 0.20))
    coin_stream(C(60) + 0.1, C(64) - 0.1, step=0.3, vol=0.06, f=950.0)   # 池子里转
    put(C(61), pop(430, 780, 0.08, 0.22))                # 只看广告？打叉
    put(C(61) + 0.12, glitch(0.10, 0.16, seed=81))
    for dt, f in ((0.0, 1318.5), (1.15, 1568.0), (2.35, 1760.0)):  # 三标签
        put(C(62) - 0.04 + dt, pop(430, 800, 0.08, 0.24))
        put(C(62) - 0.04 + dt + 0.1, ding(f, 0.32, 0.15))
    put(C(63) + 0.50, pop(420, 260, 0.09, 0.22))         # 黑团气泡
    put(C(64) - 0.04, thud(0.46, 100, 44, 0.30, 12.0))   # 金板拍下（黑团压扁）
    put(C(64) + 0.02, coin(0.26, 987.8))
    put(C(64) + 0.10, ding(1568.0, 0.4, 0.18))
    put(C(65) - 0.05, pop(360, 760, 0.10, 0.22))         # 黑团弹回
    put(C(65) + 0.30, stamp(0.42))                       # 红印「守」
    put(C(65) + 0.36, ding(2093.0, 0.5, 0.20))
    put(C(66) - 0.06, pop(380, 760, 0.10, 0.24))         # 落版
    put(C(66) + 0.10, ding(1318.5, 0.6, 0.20))

    return sfx


# ---------------------------------------------------------------- 读 wav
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


def voice_duck(v, attack=0.40, release=0.022, depth=0.42, thr=0.02, full=0.10):
    """人声闪避：旁白开口时把 BGM 压下去（约 −4~−5 dB）"""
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


def main():
    voice = read_wav(os.path.join(HERE, "narration.wav"))
    bed = read_wav(os.path.join(HERE, "bed.wav"))

    mix = np.zeros((N, 2), np.float32)
    v = voice[:N]
    mix[: len(v)] += v

    # BGM：人声闪避后再叠进去
    duck = voice_duck(v)
    b = bed[:N] * duck[:, None]
    mix[: len(b)] += b
    print(f"bed duck: min={duck.min():.2f} mean={duck.mean():.2f} (voice_active_ratio={(duck < 0.8).mean():.2f})")

    s = build_sfx()
    mix[:, 0] += s * 0.70
    mix[:, 1] += s * 0.70

    # 软膝限幅（只在 >0.9 的瞬态上起作用）
    a = np.abs(mix)
    knee = np.where(a > 0.9, 0.9 + 0.08 * np.tanh((a - 0.9) / 0.08), a)
    mix = np.sign(mix) * knee.astype(np.float32)
    peak = float(np.abs(mix).max())
    print(f"voice={len(voice)/SR:.2f}s bed={len(bed)/SR:.2f}s sfx_peak={float(np.abs(s).max()):.2f} mix_peak={peak:.3f}")
    write_wav(os.path.join(HERE, "mix_raw.wav"), mix)


if __name__ == "__main__":
    main()