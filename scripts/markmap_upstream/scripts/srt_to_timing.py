#!/usr/bin/env python3
"""真人配音 → 时间轴（macOS / Windows 通用）
输入：你自己录好的整段配音 MP3/M4A/WAV + 配套 SRT
输出：video/script.json、video/timing.json、assets/audio/demo_tts.wav（48k 单声道 16bit）

用法（在 <项目>/tools 下）：
  python3 srt_to_timing.py                                # 自动找 source/ 下的 *.srt 和 *.mp3/*.m4a/*.wav
  python3 srt_to_timing.py <配音.srt> <配音.mp3> [--voice 鹿哥] [--no-wav]
规则：每条 SRT cue = 一个 clause；按 cue 结尾标点（。？！!?）归并成句子。
换稿/重录后重跑本脚本即可，后面镜头/笔迹/字幕不用改结构。
"""
import glob, json, os, re, subprocess, sys, wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SR = 48000
TS = re.compile(r'(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)')


def sec(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, '0')[:3]) / 1000


def read_text(path):
    raw = open(path, 'rb').read()
    for enc in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SystemExit(f'读不了 SRT 编码：{path}（请另存为 UTF-8）')


def parse_srt(path):
    text = read_text(path).replace('\r\n', '\n').replace('\r', '\n')
    cues = []
    for block in re.split(r'\n\s*\n', text.strip()):
        lines = [l.strip() for l in block.split('\n') if l.strip()]
        if len(lines) < 3:
            continue
        # 找到时间码所在行（有的 SRT 第 1 行不是序号）
        ti = next((i for i, l in enumerate(lines) if TS.search(l)), None)
        if ti is None:
            continue
        m = TS.search(lines[ti])
        g = m.groups()
        cue_text = ' '.join(lines[ti + 1:]).strip()
        if not cue_text:
            continue
        cues.append({'start': round(sec(*g[:4]), 3), 'end': round(sec(*g[4:]), 3), 'text': cue_text})
    return cues


def find_defaults():
    src = os.path.join(ROOT, 'source')
    srt = sorted(glob.glob(os.path.join(src, '*.srt')) + glob.glob(os.path.join(src, '*.SRT')))
    aud = []
    for ext in ('mp3', 'm4a', 'wav', 'aac', 'flac'):
        aud += glob.glob(os.path.join(src, f'*.{ext}')) + glob.glob(os.path.join(src, f'*.{ext.upper()}'))
    return (srt[0] if srt else None), (sorted(aud)[0] if aud else None)


def ffprobe_dur(audio):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', audio],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def to_wav(audio):
    out = os.path.join(ROOT, 'assets', 'audio', 'demo_tts.wav')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    r = subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', audio, '-vn',
                        '-ac', '1', '-ar', str(SR), '-c:a', 'pcm_s16le', out], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit('ffmpeg 转 wav 失败：\n' + r.stderr[-600:])
    with wave.open(out, 'rb') as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getframerate() == SR, 'wav 格式异常'
    return out


def main():
    args = sys.argv[1:]
    voice = '真人'
    no_wav = '--no-wav' in args
    if '--voice' in args:
        i = args.index('--voice')
        voice = args[i + 1]
        del args[i:i + 2]
    if no_wav:
        args.remove('--no-wav')
    pos = [a for a in args if not a.startswith('--')]
    if len(pos) >= 2:
        srt, audio = pos[0], pos[1]
    else:
        ds, da = find_defaults()
        srt = pos[0] if len(pos) == 1 else ds
        audio = da
        if not srt or not audio:
            raise SystemExit('没找到配音文件。用法：python3 srt_to_timing.py <配音.srt> <配音.mp3>\n'
                             '或把 mp3 + srt 放进项目 source/ 目录再直接运行。')
    for p in (srt, audio):
        if not os.path.exists(p):
            raise SystemExit(f'文件不存在：{p}')

    cues = parse_srt(srt)
    if not cues:
        raise SystemExit(f'SRT 里没解析到字幕条目：{srt}')
    dur = ffprobe_dur(audio)

    sentences, cur = [], []
    for c in cues:
        cur.append(c)
        if c['text'][-1] in '。？！!?':
            sentences.append(cur)
            cur = []
    if cur:
        sentences.append(cur)

    t_out, s_out = [], []
    for i, cls in enumerate(sentences):
        clauses = [{'text': c['text'], 'start': round(c['start'], 3), 'end': round(c['end'], 3),
                    'dur': round(c['end'] - c['start'], 3)} for c in cls]
        t_out.append({'i': i, 'text': ''.join(c['text'] for c in cls), 'start': clauses[0]['start'],
                      'end': clauses[-1]['end'], 'clauses': clauses})
        s_out.append({'text': ''.join(c['text'] for c in cls), 'clauses': [c['text'] for c in cls]})

    wav_rel = 'assets/audio/demo_tts.wav'
    if not no_wav:
        to_wav(audio)
    total = dur if dur > 0 else (t_out[-1]['end'] if t_out else 0.0)

    os.makedirs(os.path.join(ROOT, 'video'), exist_ok=True)
    json.dump({'voice': voice, 'audio': '../' + wav_rel,
               'note': '由配音 SRT 自动生成：每条 SRT 分句 = 一个 clause；按句末标点（。？！）归并为句子。',
               'sentences': s_out},
              open(os.path.join(ROOT, 'video', 'script.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    json.dump({'sr': SR, 'total': round(total, 3), 'audio': wav_rel,
               'note': '配音总时长取音频实际时长；分句时间取 SRT 时间码。',
               'sentences': t_out},
              open(os.path.join(ROOT, 'video', 'timing.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(f'sentences={len(t_out)} clauses={len(cues)} total={total:.3f}s')
    print(f'  → video/script.json + video/timing.json' + ('' if no_wav else ' + assets/audio/demo_tts.wav (48k mono 16bit)'))


if __name__ == '__main__':
    main()