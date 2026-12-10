"""On-demand & background cached preview demo generator for Pixel and Lanshu video styles."""
from __future__ import annotations

import fcntl
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
import wave

import numpy as np

if __package__:
    from .lanshu_builtin import render_builtin_lanshu
    from .pixel_video import render as render_pixel
    from .video_schemes import LANSHU_STYLES, PIXEL_STYLES
else:
    from lanshu_builtin import render_builtin_lanshu
    from pixel_video import render as render_pixel
    from video_schemes import LANSHU_STYLES, PIXEL_STYLES

LOG = logging.getLogger(__name__)

_DEMO_SCRIPTS = {
    'arcade': (
        '复古街机风 · 三步拆解客户为什么找你',
        '第一步：先说客户真实痛点。\n第二步：给出清晰对照方案。\n第三步：留下自然咨询理由。',
        [[0.0, 1.2, '第一步：先说客户真实痛点'], [1.2, 2.4, '第二步：给出清晰对照方案'], [2.4, 3.6, '第三步：留下自然咨询理由']],
    ),
    'console': (
        '像素大字报 · 3倍咨询效率从哪来',
        '核心提醒：不要只发产品参数。\n对比一下：讲场景转化提升 3 倍。\n最后记住这一条执行原则。',
        [[0.0, 1.2, '核心提醒：不要只发产品参数'], [1.2, 2.4, '讲清场景，咨询效率提升 3 倍'], [2.4, 3.6, '记住这一条内容执行原则']],
    ),
    'quest': (
        '游戏剧情讲解 · 顾问如何建立信任',
        '今天分享一个真实客户故事。\n先帮家人看清合同里的关键保障。\n把复杂条款讲明白，信任自然建立。',
        [[0.0, 1.2, '今天分享一个真实客户故事'], [1.2, 2.4, '先帮家人看清关键保障条款'], [2.4, 3.6, '把条款讲明白，信任自然建立']],
    ),
}


def _write_demo_audio(path: Path, seconds: float = 3.6, sample_rate: int = 24000, *, chime: bool = False) -> None:
    n = int(round(seconds * sample_rate))
    t = np.linspace(0.0, seconds, n, endpoint=False)
    if chime:
        # Gentle pleasant warm chord progression for Lanshu demo preview
        freqs = (261.63, 329.63, 392.0, 523.25)
        sig = sum(np.sin(2.0 * np.pi * f * t) * (0.045 / (idx + 1)) for idx, f in enumerate(freqs))
        env = np.minimum(1.0, t / 0.25) * np.minimum(1.0, (seconds - t) / 0.35)
        sig = sig * env
    else:
        # Subtle pulse bed for Pixel demo (pixkit layers full 8-bit BGM + SFX on top)
        sig = np.sin(2.0 * np.pi * 220.0 * t) * 0.012
    pcm = np.clip(sig * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def ensure_style_demo(data_dir: Path, scheme: str, variant: str, *, skill_dir: Path) -> Path | None:
    if scheme == 'pixel' and variant not in PIXEL_STYLES:
        return None
    if scheme == 'lanshu' and variant not in LANSHU_STYLES:
        return None
    if scheme not in ('pixel', 'lanshu'):
        return None

    demo_dir = Path(data_dir) / 'video-style-demos' / scheme
    target = demo_dir / f'{variant}.mp4'
    if target.is_file() and target.stat().st_size > 1024:
        return target

    demo_dir.mkdir(parents=True, exist_ok=True)
    lock_path = demo_dir / f'.{variant}.lock'
    with lock_path.open('a') as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        if target.is_file() and target.stat().st_size > 1024:
            return target
        with TemporaryDirectory(prefix=f'.demo-{scheme}-{variant}-', dir=demo_dir) as tmp:
            work = Path(tmp)
            if scheme == 'pixel':
                title, body, captions = _DEMO_SCRIPTS.get(variant, _DEMO_SCRIPTS['arcade'])
                _write_demo_audio(work / 'narration.wav', seconds=3.6, chime=False)
                (work / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
                manifest = work / 'job.json'
                manifest.write_text(json.dumps({
                    'title': title,
                    'body': body,
                    'scheme': 'pixel',
                    'variant': variant,
                    'external_covers': True,
                    'prompt': '',
                }, ensure_ascii=False), encoding='utf-8')
                render_pixel(manifest, skill_dir)
                rendered = work / 'video.mp4'
            else:
                style_name, style_desc = LANSHU_STYLES[variant]
                title = f'{style_name} · 风格示例'
                body = f'{style_desc}。用结构化画面讲清业务重点，让客户一眼看懂核心价值。'
                captions = [
                    [0.0, 1.2, f'{style_name}：16:9 图解讲解示例'],
                    [1.2, 2.4, style_desc],
                    [2.4, 3.6, '把核心观点拆解为清晰视觉卡片'],
                ]
                _write_demo_audio(work / 'narration.wav', seconds=3.6, chime=True)
                (work / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
                storyboard = {
                    'duration': 3.6,
                    'beats': [
                        {'kind': 'opening', 'label': style_name, 'cue': style_name, 'summary': style_desc, 'start': 0.0, 'end': 1.3},
                        {'kind': 'compare', 'label': '对比拆解', 'cue': '核心对比', 'summary': body, 'points': ['只讲参数：客户难共鸣', '讲清场景与方案：转化清晰'], 'start': 1.3, 'end': 2.5},
                        {'kind': 'steps', 'label': '三步落地', 'cue': '结构清晰', 'summary': body, 'points': ['聚焦真实问题', '图表对比结论', '自然引导咨询'], 'start': 2.5, 'end': 3.6},
                    ],
                }
                rendered = render_builtin_lanshu(
                    work,
                    {'title': title, 'body': body, 'variant': variant, 'prompt': ''},
                    storyboard,
                    width=960,
                    height=540,
                    fps=20,
                    include_outro=False,
                )
            if rendered.is_file() and rendered.stat().st_size > 1024:
                staging = demo_dir / f'.tmp-{variant}.mp4'
                staging.write_bytes(rendered.read_bytes())
                staging.replace(target)
                return target
    return None
