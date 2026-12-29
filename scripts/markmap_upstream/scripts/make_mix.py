#!/usr/bin/env python3
"""混音：人声（assets/audio/demo_tts.wav）+ 笔迹音效（按 timeline.json 每条笔迹的 t0/t1/kind 合成）+ 轻 BGM（程序化 lo-fi 循环，人声下自动闪避）
输出 assets/audio/mix.wav（48k 立体声 16bit），给 ffmpeg 合成成片用。
用法: python3 make_mix.py [--no-bgm] [--no-sfx] [--bgm 1.0] [--sfx 1.0]
定稿约定（鹿哥 2026-12-28）：默认既不加 BGM 也不加笔迹音效，mix.wav = 人声（双声道同相）；
需要时可在 storyboard.audio 里显式设 bgm/sfx true 或临时传 --bgm/--sfx。
换真人录音后重跑本脚本即可；timeline.json 变了（笔迹时间轴）也要重跑。
"""
import json, os, sys, wave
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SR = 48000

def read_wav_mono(path):
    with wave.open(path, 'rb') as w:
        assert w.getframerate() == SR, 'expect 48k wav: ' + path
        assert w.getsampwidth() == 2, 'expect 16bit wav: ' + path
        nch = w.getnchannels(); n = w.getnframes()
        frames = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
        if nch > 1:
            frames = frames.reshape(-1, nch).mean(axis=1)
    return frames

def write_wav_stereo(path, L, R):
    n = min(len(L), len(R))
    data = np.stack([L[:n], R[:n]], axis=1)
    data = np.clip(data, -1.0, 1.0)
    pcm = (data * 32767.0).astype(np.int16)
    with wave.open(path, 'wb') as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(pcm.tobytes())

def band_noise(n, rng, center, sigma):
    """高斯带通白噪声（log 频率域软掩膜），归一化到峰值 1"""
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, 1.0 / SR)
    mask = np.exp(-0.5 * ((np.log(freqs + 1.0) - np.log(center)) / sigma) ** 2)
    out = np.fft.irfft(spec * mask, n)
    return out / (np.max(np.abs(out)) + 1e-9)

def env_ar(n, attack=0.012, release=0.03):
    env = np.ones(n, dtype=np.float32)
    a = min(n, int(attack * SR)); r = min(n, int(release * SR))
    if a > 0: env[:a] = np.linspace(0, 1, a)
    if r > 0: env[-r:] = np.linspace(1, 0, r)
    return env

def pencil_sfx(dur, rng, seed):
    n = max(64, int(dur * SR))
    t = np.arange(n, dtype=np.float32) / SR
    if seed == 'marker':
        sig = band_noise(n, rng, 1700, 0.55) * 0.75
        f0 = 1080 + 130 * np.sin(2 * np.pi * 3.3 * t + rng.uniform(0, 6.28))
        phase = 2 * np.pi * np.cumsum(f0) / SR
        sig = sig + 0.24 * np.sin(phase)
        grain = 0.80 + 0.20 * np.abs(np.sin(2 * np.pi * (8 + 2 * rng.random()) * t + rng.uniform(0, 6.28)))
    else:
        sig = band_noise(n, rng, 3300, 0.50)
        grain = 0.70 + 0.30 * np.abs(np.sin(2 * np.pi * (13 + 4 * rng.random()) * t + rng.uniform(0, 6.28)))
    shape = 0.72 + 0.28 * np.sin(np.pi * np.linspace(0, 1, n)) ** 0.6
    return sig * grain * shape * env_ar(n)

def pop_sfx(rng):
    n = int(0.095 * SR)
    t = np.arange(n, dtype=np.float32) / SR
    f = 215 * np.exp(-t * 24) + 92
    sig = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 40)
    click = rng.standard_normal(n) * np.exp(-t * 320) * 0.22
    return (sig + click) * env_ar(n, 0.002, 0.02)

def midi(n):
    return 440.0 * 2 ** ((n - 69) / 12.0)

def synth_bgm(total_n, rng):
    """程序化轻 lo-fi：暖色电钢 pad + 拇指琴旋律 + 软贝斯 + 沙锤，8 小节循环，立体声"""
    BPM = 82.0
    beat = 60.0 / BPM
    bar = 4 * beat
    bars = 8
    loop_n = int(round(bars * bar * SR))
    L = np.zeros(loop_n, dtype=np.float32); R = np.zeros(loop_n, dtype=np.float32)

    chords = [
        [48, 55, 59, 64],  # Cmaj7
        [45, 52, 55, 60],  # Am7
        [41, 48, 52, 57],  # Fmaj7
        [43, 50, 55, 59],  # G6
        [48, 55, 59, 64],
        [45, 52, 55, 60],
        [41, 48, 52, 57],
        [43, 50, 55, 59],
    ]
    melody = [
        [72, 76, 79, 76, 84, 79, 76, 79],
        [69, 72, 76, 72, 81, 76, 72, 76],
        [65, 69, 72, 69, 77, 72, 69, 72],
        [67, 71, 74, 71, 79, 74, 71, 74],
        [76, 79, 84, 79, 76, 72, 76, 79],
        [72, 76, 81, 76, 72, 69, 72, 76],
        [69, 72, 77, 72, 69, 65, 69, 72],
        [71, 74, 79, 74, 71, 67, 71, 74],
    ]
    roots = [36, 33, 29, 31, 36, 33, 29, 31]
    vel = [1.0, 0.72, 0.86, 0.72, 0.95, 0.76, 0.70, 0.86]

    def add(bufL, bufR, start_s, sig, gain, pan=0.0):
        s = int(start_s * SR)
        if s >= len(bufL): return
        e = min(len(bufL), s + len(sig))
        seg = sig[:e - s] * gain
        gl = np.sqrt(0.5 * (1 - pan)); gr = np.sqrt(0.5 * (1 + pan))
        bufL[s:e] += seg * gl; bufR[s:e] += seg * gr

    # pad：每小节一组和弦长音（左右轻微失谐做宽）
    for b in range(bars):
        t0 = b * bar
        dur = bar * 1.02
        n = int(dur * SR); t = np.arange(n, dtype=np.float32) / SR
        env = (1 - np.exp(-t / 0.38)) * np.exp(-t * 0.42) * env_ar(n, 0.01, 0.25)
        for m in chords[b]:
            for (dt, buf) in ((1.0015, L), (0.9985, R)):
                f = midi(m) * dt
                sig = (np.sin(2 * np.pi * f * t) + 0.18 * np.sin(4 * np.pi * f * t + 0.4)) * env
                s = int(t0 * SR); e = min(loop_n, s + n)
                buf[s:e] += (sig[:e - s] * 0.030).astype(np.float32)

    # 拇指琴 / 电钢拨音旋律
    eighth = beat / 2
    for b in range(bars):
        for k, m in enumerate(melody[b]):
            t0 = b * bar + k * eighth + (0.012 if k % 2 else 0.0)
            f = midi(m)
            n = int(min(1.1, eighth * 2.6) * SR)
            t = np.arange(n, dtype=np.float32) / SR
            sig = (np.sin(2 * np.pi * f * t) + 0.34 * np.sin(4 * np.pi * f * t) + 0.10 * np.sin(6 * np.pi * f * t)) * np.exp(-t * 5.2) * env_ar(n, 0.004, 0.05)
            add(L, R, t0, sig.astype(np.float32), 0.062 * vel[k], pan=0.28)

    # 软贝斯：每小节第 1、3 拍
    for b in range(bars):
        f = midi(roots[b])
        for k, off in enumerate((0.0, beat * 2)):
            n = int(beat * 1.75 * SR); t = np.arange(n, dtype=np.float32) / SR
            sig = (np.sin(2 * np.pi * f * t) + 0.50 * np.sin(4 * np.pi * f * t)) * np.exp(-t * 1.6) * env_ar(n, 0.008, 0.06)
            add(L, R, b * bar + off, sig.astype(np.float32), 0.085 if k == 0 else 0.06, pan=0.0)

    # 沙锤：每个八分音符，反拍略重
    for b in range(bars):
        for k in range(8):
            n = int(0.055 * SR)
            sig = band_noise(n, rng, 6800, 0.42) * np.exp(-np.arange(n) / SR * 85)
            add(L, R, b * bar + k * eighth, sig.astype(np.float32), 0.016 if k % 2 == 0 else 0.024, pan=-0.25)

    # 轻 rim：2、4 拍
    for b in range(bars):
        for off in (beat, beat * 3):
            n = int(0.04 * SR)
            sig = band_noise(n, rng, 1900, 0.35) * np.exp(-np.arange(n) / SR * 140)
            add(L, R, b * bar + off, sig.astype(np.float32), 0.02, pan=0.12)

    def tile(x, total_n, xf=int(0.30 * SR)):
        out = np.zeros(total_n + 2 * len(x), dtype=np.float32)
        seg = x.copy()
        w_in = np.sqrt(np.linspace(0, 1, xf, dtype=np.float32))
        w_out = np.sqrt(np.linspace(1, 0, xf, dtype=np.float32))
        seg[:xf] *= w_in; seg[-xf:] *= w_out
        step = len(x) - xf
        pos = 0
        while pos < total_n:
            out[pos:pos + len(x)] += seg
            pos += step
        return out[:total_n]

    return tile(L, total_n), tile(R, total_n)

def smooth_env(x, win_s=0.12):
    w = int(win_s * SR)
    kernel = np.ones(w, dtype=np.float32) / w
    return np.convolve(np.abs(x), kernel, mode='same')

def main():
    args = sys.argv[1:]
    def flag(name): return name in args
    def opt(name, default):
        if name in args:
            return float(args[args.index(name) + 1])
        return default
    tl = json.load(open(os.path.join(ROOT, 'video', 'timeline.json'), encoding='utf-8'))
    cfg = tl.get('meta', {}).get('audioCfg', {}) or {}
    use_bgm = (not flag('--no-bgm')) and bool(cfg.get('bgm', False))
    use_sfx = (not flag('--no-sfx')) and bool(cfg.get('sfx', False))
    bgm_gain = opt('--bgm', 1.0 * float(cfg.get('bgmGain', 1.0)))
    sfx_gain = opt('--sfx', 1.0 * float(cfg.get('sfxGain', 1.0)))

    voice_path = os.path.join(ROOT, 'assets', 'audio', 'demo_tts.wav')
    voice = read_wav_mono(voice_path)
    video_dur = float(tl['meta']['videoDuration'])
    total_n = int(round(video_dur * SR))
    if len(voice) < total_n:
        voice = np.pad(voice, (0, total_n - len(voice)))
    else:
        voice = voice[:total_n]
    voice_peak = float(np.max(np.abs(voice))) or 1.0
    voice_rms = float(np.sqrt(np.mean(voice[np.abs(voice) > 0.01] ** 2))) if np.any(np.abs(voice) > 0.01) else 0.05

    L = voice * 0.95
    R = voice * 0.95

    # ---- 笔迹音效 ----
    rng = np.random.default_rng(20261228)
    sfxL = np.zeros(total_n, dtype=np.float32); sfxR = np.zeros(total_n, dtype=np.float32)
    count = 0
    if use_sfx:
        strokes = tl.get('strokes', [])
        for s in strokes:
            kind = s.get('kind')
            t0 = float(s['t0']); t1 = float(s['t1'])
            pop_t = None
            if kind == 'sticky':
                pop_t = t0
                t0 = t0 + float(s.get('popDur', 0.16))
                t1 = t0 + float(s.get('textDur', max(0.3, t1 - t0)))
            elif kind == 'brace' and s.get('text'):
                pass
            dur = max(0.08, t1 - t0)
            if kind == 'highlight':
                sig = pencil_sfx(dur, rng, 'marker') * (0.140 * voice_peak / 0.9) * sfx_gain
            elif kind == 'sticky':
                sig = pencil_sfx(dur, rng, 'pencil') * (0.080 * voice_peak / 0.9) * sfx_gain
            elif kind in ('label', 'num'):
                sig = pencil_sfx(dur, rng, 'pencil') * (0.090 * voice_peak / 0.9) * sfx_gain
            elif kind == 'underline':
                sig = pencil_sfx(dur, rng, 'pencil') * (0.095 * voice_peak / 0.9) * sfx_gain
            else:
                sig = pencil_sfx(dur, rng, 'pencil') * (0.105 * voice_peak / 0.9) * sfx_gain
            a = int(t0 * SR); e = min(total_n, a + len(sig))
            if e > a:
                sfxL[a:e] += sig[:e - a] * 0.90; sfxR[a:e] += sig[:e - a] * 1.0
            if pop_t is not None:
                pop = pop_sfx(rng) * (0.130 * voice_peak / 0.9) * sfx_gain
                a = int(pop_t * SR); e = min(total_n, a + len(pop))
                if e > a:
                    sfxL[a:e] += pop[:e - a] * 0.9; sfxR[a:e] += pop[:e - a] * 1.0
            count += 1
    L += sfxL; R += sfxR

    # ---- BGM + 闪避 ----
    bgm_info = 'off'
    if use_bgm:
        bl, br = synth_bgm(total_n, np.random.default_rng(7))
        rms = float(np.sqrt(np.mean((bl + br) ** 2 / 4))) or 1e-6
        target = voice_rms * 0.155 * bgm_gain
        g = target / rms
        bl *= g; br *= g
        env = smooth_env(voice, 0.16)
        env = env / (np.percentile(env, 95) + 1e-6)
        env = np.clip(env, 0, 1)
        env = smooth_env(env.astype(np.float32), 0.10)
        duck = 1.0 - 0.58 * env
        fi = int(0.45 * SR); fo = int(1.5 * SR)
        duck[:fi] *= np.linspace(0.0, 1.0, fi); duck[-fo:] *= np.linspace(1.0, 0.0, fo)
        L += bl * duck; R += br * duck
        bgm_info = f'on rms={target:.4f} (voice_rms={voice_rms:.4f})'

    peak = float(max(np.max(np.abs(L)), np.max(np.abs(R))))
    if peak > 0.985:
        L *= 0.985 / peak; R *= 0.985 / peak
        print(f'limited: peak {peak:.3f} -> 0.985')
    out = os.path.join(ROOT, 'assets', 'audio', 'mix.wav')
    write_wav_stereo(out, L, R)
    print(f'wrote {os.path.relpath(out, ROOT)}  dur={total_n / SR:.3f}s  sfx={count}  bgm={bgm_info}  peak={peak:.3f}')

if __name__ == '__main__':
    main()