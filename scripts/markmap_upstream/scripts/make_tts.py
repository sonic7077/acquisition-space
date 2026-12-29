#!/usr/bin/env python3
"""占位配音：读 video/script.json，逐分句用系统 TTS 合成，拼成一条 wav 并输出分句时间轴 timing.json。
- macOS：say -v Tingting（script.json 的 voice/rate 生效）
- Windows：PowerShell System.Speech（自动挑已装的中文语音包，忽略 mac 的 Tingting）
- 真人录音后：把成品 wav 放到 assets/audio/demo_tts.wav，再用字级对齐工具重出 timing.json 即可（同一 schema）。"""
import base64, json, os, subprocess, wave, sys

IS_WIN = os.name == 'nt'
IS_MAC = sys.platform == 'darwin'

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'video', 'script.json')
OUT_WAV = os.path.join(ROOT, 'assets', 'audio', 'demo_tts.wav')
OUT_TIMING = os.path.join(ROOT, 'video', 'timing.json')
TMP = os.path.join(ROOT, 'assets', 'audio', '_tmp')

LEAD_IN = 0.55
GAP_CLAUSE = 0.16
GAP_SENT = 0.42
TAIL = 2.50

# Windows 占位配音：System.Speech 48k/16bit/mono wav；文本用 UTF-8 base64 传，避开命令行编码坑
WIN_PS = r'''
param([string]$B64, [string]$OutPath, [int]$RateVal = 0)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$text = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($B64))
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$zh = @($synth.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'zh-*' } | ForEach-Object { $_.VoiceInfo.Name })
if ($zh.Count -eq 0) { [Console]::Error.WriteLine('NO_ZH_VOICE'); exit 3 }
$pick = $null
foreach ($p in @('Xiaoxiao','Huihui','Yaoyao','Kangkang','Yunxi','Xiaoyi')) {
  if (-not $pick) { $pick = $zh | Where-Object { $_ -like "*$p*" } | Select-Object -First 1 }
}
if (-not $pick) { $pick = $zh[0] }
$synth.SelectVoice($pick)
$synth.Rate = [Math]::Max(-10, [Math]::Min(10, $RateVal))
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(48000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$synth.SetOutputToWaveFile($OutPath, $fmt)
$synth.Speak($text)
$synth.Dispose()
'''

def synth(text, voice, rate, path):
    if IS_MAC:
        subprocess.run(['say', '-v', voice, '-r', str(rate), '--data-format=LEI16@48000', '-o', path, text], check=True)
    elif IS_WIN:
        ps1 = os.path.join(TMP, '_win_tts.ps1')
        if not os.path.exists(ps1):
            with open(ps1, 'w', encoding='utf-8-sig') as f:
                f.write(WIN_PS)
        b64 = base64.b64encode(text.encode('utf-8')).decode('ascii')
        rate_val = max(-10, min(10, round((rate - 190) / 25)))
        r = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                            '-File', ps1, '-B64', b64, '-OutPath', path, '-RateVal', str(rate_val)],
                           capture_output=True, text=True, encoding='utf-8', errors='replace')
        if r.returncode != 0:
            err = (r.stderr or '') + (r.stdout or '')
            if 'NO_ZH_VOICE' in err:
                raise SystemExit('Windows 没有中文语音包：设置 → 时间和语言 → 语音 → 添加「中文(简体)」语音；'
                                 '或改用真人录音覆盖 assets/audio/demo_tts.wav + 自备 timing.json')
            raise SystemExit(f'Windows TTS 失败（exit {r.returncode}）：\n{err[-800:]}')
    else:
        raise SystemExit('占位 TTS 只支持 macOS(say) 与 Windows(System.Speech)；Linux 请改用真人录音覆盖 assets/audio/demo_tts.wav 并自备 timing.json')

def read_wav(path):
    with wave.open(path, 'rb') as w:
        params = w.getparams()
        frames = w.readframes(w.getnframes())
    return params, frames

def main():
    data = json.load(open(SCRIPT, encoding='utf-8'))
    voice = data.get('voice', 'Tingting')
    rate = data.get('rate', 190)
    os.makedirs(TMP, exist_ok=True)
    os.makedirs(os.path.dirname(OUT_WAV), exist_ok=True)

    base_params = None
    out_frames = bytearray()
    sr = 48000

    def silence(sec):
        n = int(round(sec * sr))
        # 16-bit mono
        return b'\x00\x00' * n

    t = 0.0
    out_frames += silence(LEAD_IN)
    t += LEAD_IN

    sentences = []
    for si, s in enumerate(data['sentences']):
        s_start = t
        clauses_out = []
        for ci, ctext in enumerate(s['clauses']):
            fn = os.path.join(TMP, f'c_{si}_{ci}.wav')
            synth(ctext, voice, rate, fn)
            params, frames = read_wav(fn)
            if base_params is None:
                base_params = params
                assert params.framerate == 48000, params
                assert params.sampwidth == 2, params
                assert params.nchannels == 1, params
            dur = params.nframes / params.framerate
            c_start = t
            out_frames += frames
            t += dur
            c_end = t
            clauses_out.append({'text': ctext, 'start': round(c_start, 3), 'end': round(c_end, 3), 'dur': round(dur, 3)})
            if ci < len(s['clauses']) - 1:
                out_frames += silence(GAP_CLAUSE)
                t += GAP_CLAUSE
        s_end = t
        sentences.append({'i': si, 'text': s['text'], 'start': round(s_start, 3), 'end': round(s_end, 3), 'clauses': clauses_out})
        if si < len(data['sentences']) - 1:
            out_frames += silence(GAP_SENT)
            t += GAP_SENT
        else:
            out_frames += silence(TAIL)
            t += TAIL

    with wave.open(OUT_WAV, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(out_frames)

    timing = {'sr': sr, 'total': round(t, 3), 'audio': 'assets/audio/demo_tts.wav',
              'note': '占位 TTS 时间轴（分句级）；换真人配音后用字级对齐工具重出',
              'sentences': sentences}
    json.dump(timing, open(OUT_TIMING, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print('total:', timing['total'])
    for s in sentences:
        print(f"S{s['i']}: {s['start']:6.2f} - {s['end']:6.2f}  {s['text'][:24]}")

if __name__ == '__main__':
    main()