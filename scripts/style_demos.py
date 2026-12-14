"""On-demand & background cached preview demo generator for Pixel and Lanshu video styles.

Generates high-density official-grade style showcase clips (using 16:9 native pixkit for Pixel
and real HyperFrames for Lanshu when available, with rich built-in fallback otherwise).
"""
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
    from .lanshu_runtime import render_lanshu, runtime_ready as lanshu_hf_ready
    from .lanshu_video import mix_narration
    from .pixel_video import render as render_pixel
    from .video_schemes import LANSHU_STYLES, PIXEL_STYLES
else:
    from lanshu_builtin import render_builtin_lanshu
    from lanshu_runtime import render_lanshu, runtime_ready as lanshu_hf_ready
    from lanshu_video import mix_narration
    from pixel_video import render as render_pixel
    from video_schemes import LANSHU_STYLES, PIXEL_STYLES

LOG = logging.getLogger(__name__)

_DEMO_SCRIPTS = {
    'arcade': (
        '复古街机风 · 三步拆解高咨询内容',
        '同样发视频，为什么别人咨询多 3 倍？对比发现，讲清场景比堆参数转化高 85%。按这三步落地，立刻起量。',
        [
            [0.0, 1.4, '同样发视频，为什么别人咨询多 3 倍？'],
            [1.4, 2.8, '对比发现，讲清场景比堆参数转化高 85%。'],
            [2.8, 4.2, '按这三步落地，让客户主动来找你。'],
        ],
    ),
    'console': (
        '科技终端 · 3 倍咨询效率从哪来',
        '别再只发产品参数。数据对比显示，痛点开场转化 82%，纯介绍仅 18%。用核心公式拆解转化链路。',
        [
            [0.0, 1.4, '避坑提醒：别再只发产品参数。'],
            [1.4, 2.8, '实测对比：痛点开场 82%，纯介绍仅 18%。'],
            [2.8, 4.2, '用清晰公式拆解，效率提升 3 倍。'],
        ],
    ),
    'quest': (
        '冒险图鉴 · 从痛点到信任的通关路径',
        '先看客户真实担心，再一路打通三个关键节点，最后把复杂条款讲明白，信任自然建立。',
        [
            [0.0, 1.4, '先看清客户最真实的担心。'],
            [1.4, 2.8, '一路打通痛点、方案与证明三个节点。'],
            [2.8, 4.2, '把复杂条款讲明白，信任自然建立。'],
        ],
    ),
}


def _demo_rich_storyboard(title: str, style_name: str, style_desc: str, duration: float = 4.2) -> dict:
    return {
        'title': title,
        'duration': duration,
        'source': 'ai_storyboard',
        'chapters': [
            {'n': 1, 'title': f'{style_name}视觉拆解', 'start': 0.0},
            {'n': 2, 'title': '核心数据与对比', 'start': 1.4},
        ],
        'recap_points': [
            {'title': '痛点直击', 'text': '开场点出真实业务卡点'},
            {'title': '数据对比', 'text': '用图表一眼看清差异'},
            {'title': '清晰落地', 'text': '三步框架带动客户咨询'},
        ],
        'beats': [
            {
                'start': 0.0, 'end': 1.4, 'kind': 'opening', 'layout': 'compare',
                'headline': f'{style_name} · 信息图对比', 'label': '核心对比',
                'subline': style_desc[:28], 'cue': '对比', 'cue_at': 0.35,
                'keywords': ['对比', '场景'], 'motif': 'shield', 'stamp': '核心对比', 'scene_bg': 'stage',
                'text': f'{style_name}：同样发内容，讲场景比堆参数更容易带来精准咨询。',
                'compare': {
                    'left_title': '传统硬广', 'left_body': '只堆产品参数，客户划走快',
                    'right_title': '信息图讲解', 'right_body': '场景痛点 + 清晰结论，主动私信',
                    'verdict': '转化提升 3 倍',
                },
            },
            {
                'start': 1.4, 'end': 2.8, 'kind': 'number', 'layout': 'bars',
                'headline': '不同表达方式咨询率对比', 'label': '数据拆解',
                'subline': '结构化图解让完播与留资显著领先', 'cue': '85%', 'cue_at': 1.75,
                'keywords': ['85%', '完播'], 'motif': 'money', 'stamp': '实测数据', 'scene_bg': 'classroom',
                'text': '实测结构化图解完播率达 85%，咨询意向明显高于纯口播。',
                'bars': [
                    {'label': '纯产品背书', 'value': 24, 'max': 100, 'value_text': '24%', 'tone': 'warn'},
                    {'label': '普通口播', 'value': 52, 'max': 100, 'value_text': '52%', 'tone': 'default'},
                    {'label': '官方图解', 'value': 85, 'max': 100, 'value_text': '85%', 'tone': 'accent'},
                ],
            },
            {
                'start': 2.8, 'end': duration, 'kind': 'close', 'layout': 'steps',
                'headline': '三步打造爆款获客视频', 'label': '三步落地',
                'subline': '套用官方组件，高密输出', 'cue': '三步', 'cue_at': 3.1,
                'keywords': ['三步', '获客'], 'motif': 'map', 'stamp': '落地步骤', 'scene_bg': 'hall',
                'text': '锁定痛点、图表拆解、自然留钩，三步跑通高转化内容。',
                'steps': [
                    {'title': '第1步', 'detail': '切中客户真实疑问'},
                    {'title': '第2步', 'detail': '用对比/数据讲透逻辑'},
                    {'title': '第3步', 'detail': '给出清晰行动指引'},
                ],
            },
        ],
    }


def _write_demo_audio(path: Path, seconds: float = 4.2, sample_rate: int = 24000, *, chime: bool = False) -> None:
    n = int(round(seconds * sample_rate))
    t = np.linspace(0.0, seconds, n, endpoint=False)
    if chime:
        freqs = (261.63, 329.63, 392.0, 523.25)
        sig = sum(np.sin(2.0 * np.pi * f * t) * (0.045 / (idx + 1)) for idx, f in enumerate(freqs))
        env = np.minimum(1.0, t / 0.25) * np.minimum(1.0, (seconds - t) / 0.35)
        sig = sig * env
    else:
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
                style_name, style_desc = PIXEL_STYLES[variant]
                _write_demo_audio(work / 'narration.wav', seconds=4.2, chime=False)
                (work / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
                sb = _demo_rich_storyboard(title, style_name, style_desc, duration=4.2)
                if variant == 'quest':
                    sb['beats'][1]['layout'] = 'journey'
                    sb['beats'][1]['landmarks'] = ['痛点', '方案', '信任']
                    sb['beats'][1]['level_up'] = True
                (work / 'storyboard.json').write_text(json.dumps(sb, ensure_ascii=False), encoding='utf-8')
                manifest = work / 'job.json'
                manifest.write_text(json.dumps({
                    'title': title,
                    'body': body,
                    'scheme': 'pixel',
                    'variant': variant,
                    'aspect_ratio': '16:9',
                    'external_covers': True,
                    'prompt': '',
                }, ensure_ascii=False), encoding='utf-8')
                render_pixel(manifest, skill_dir)
                rendered = work / 'video.mp4'
            else:
                style_name, style_desc = LANSHU_STYLES[variant]
                title = f'{style_name} · 官方风格示例'
                body = f'{style_desc}。用结构化信息图讲清业务重点，让客户一眼看懂核心价值。'
                captions = [
                    [0.0, 1.4, f'{style_name}：同样发内容，讲场景比堆参数更易转化。'],
                    [1.4, 2.8, '实测结构化图解完播率达 85%，明显领先纯口播。'],
                    [2.8, 4.2, '锁定痛点、图表拆解、自然留钩，三步跑通获客。'],
                ]
                _write_demo_audio(work / 'narration.wav', seconds=4.2, chime=True)
                (work / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
                sb = _demo_rich_storyboard(title, style_name, style_desc, duration=4.2)
                (work / 'storyboard.json').write_text(json.dumps(sb, ensure_ascii=False), encoding='utf-8')
                manifest = work / 'job.json'
                manifest.write_text(json.dumps({
                    'title': title, 'body': body, 'scheme': 'lanshu', 'variant': variant,
                    'external_covers': True, 'prompt': '',
                }, ensure_ascii=False), encoding='utf-8')
                if lanshu_hf_ready():
                    try:
                        render_lanshu(manifest)
                        mix_narration(work)
                        rendered = work / 'video.mp4'
                    except Exception as exc:
                        LOG.warning('HyperFrames style demo failed for %s (%s); using built-in fallback', variant, exc)
                        rendered = render_builtin_lanshu(
                            work, {'title': title, 'body': body, 'variant': variant, 'prompt': ''}, sb,
                            width=960, height=540, fps=20, include_outro=False,
                        )
                else:
                    rendered = render_builtin_lanshu(
                        work, {'title': title, 'body': body, 'variant': variant, 'prompt': ''}, sb,
                        width=960, height=540, fps=20, include_outro=False,
                    )
            if rendered.is_file() and rendered.stat().st_size > 1024:
                staging = demo_dir / f'.tmp-{variant}.mp4'
                staging.write_bytes(rendered.read_bytes())
                staging.replace(target)
                return target
    return None
