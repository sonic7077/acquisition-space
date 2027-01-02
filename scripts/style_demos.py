"""Versioned, style-tailored showcase demo generator for Pixel (3 styles) and Lanshu (10 2D styles).

Generates official-grade 1080p style preview clips using:
- Native 16:9 Pixkit engine for Pixel styles (arcade / console / quest)
- Real HyperFrames 1920x1080@30fps engine for all 10 2D Lanshu styles when ready

Tracks each demo with a sidecar `.meta.json` (`DEMO_VERSION` + render engine) so stale pre-upgrade
or fallback demos are automatically regenerated once full runtime (HyperFrames + Whisper) is ready.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import wave

import numpy as np

if __package__:
    from .flat_runtime import render_flat, runtime_ready as flat_rt_ready
    from .jaycen_bridge import jaycen_ready as jaycen_px_ready
    from .lanshu_runtime import render_lanshu, runtime_ready as lanshu_hf_ready
    from .lanshu_video import mix_narration
    from .markmap_runtime import render_markmap, runtime_ready as markmap_rt_ready
    from .pixel_video import render as render_pixel
    from .video_schemes import FLAT_STYLES, LANSHU_STYLES, MARKMAP_STYLES, PIXEL_STYLES
else:
    from flat_runtime import render_flat, runtime_ready as flat_rt_ready
    from jaycen_bridge import jaycen_ready as jaycen_px_ready
    from lanshu_runtime import render_lanshu, runtime_ready as lanshu_hf_ready
    from lanshu_video import mix_narration
    from markmap_runtime import render_markmap, runtime_ready as markmap_rt_ready
    from pixel_video import render as render_pixel
    from video_schemes import FLAT_STYLES, LANSHU_STYLES, MARKMAP_STYLES, PIXEL_STYLES

LOG = logging.getLogger(__name__)

DEMO_VERSION = 'v4-full-20261220'
PIXEL_DEMO_VERSION = 'v8-jaycen-v5-full-20261231'
MARKMAP_DEMO_VERSION = 'v5-markmap-full-20261231'
FLAT_DEMO_VERSION = 'v2-flat-20261230'
DEMO_DURATION = 6.6


def demo_version_for(scheme: str) -> str:
    if scheme == 'pixel':
        return PIXEL_DEMO_VERSION
    if scheme == 'markmap':
        return MARKMAP_DEMO_VERSION
    if scheme == 'flat':
        return FLAT_DEMO_VERSION
    return DEMO_VERSION

_WARM_LOCK = Lock()
_WARM_THREADS: dict[str, Thread] = {}
_WARM_STATE: dict[str, dict] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _probe_mp4(path: Path) -> dict:
    info = {'width': 0, 'height': 0, 'duration': 0.0, 'size_bytes': 0}
    if not path.is_file():
        return info
    info['size_bytes'] = path.stat().st_size
    try:
        import av
        with av.open(str(path)) as container:
            if container.duration:
                info['duration'] = round(float(container.duration) / float(av.time_base), 2)
            vs = next((s for s in container.streams if s.type == 'video'), None)
            if vs is not None:
                info['width'] = int(vs.width or 0)
                info['height'] = int(vs.height or 0)
    except Exception:
        pass
    return info


def _demo_paths(data_dir: Path, scheme: str, variant: str) -> tuple[Path, Path]:
    demo_dir = Path(data_dir) / 'video-style-demos' / scheme
    return demo_dir / f'{variant}.mp4', demo_dir / f'{variant}.meta.json'


def demo_poster_path(data_dir: Path, scheme: str, variant: str) -> Path:
    return Path(data_dir) / 'video-style-demos' / scheme / f'{variant}.poster.jpg'


def ensure_style_demo_poster(
    data_dir: Path,
    scheme: str,
    variant: str,
    *,
    mp4_path: Path | None = None,
    width: int = 480,
    target_sec: float = 2.0,
) -> Path | None:
    """Extract and disk-cache a lightweight JPEG poster frame (~15-25 KB) next to a style demo MP4.

    Reuses the cached JPEG whenever it is at least as new as the source MP4; invalidates automatically
    when the MP4 is regenerated. Uses PyAV + Pillow first, with ffmpeg CLI fallback.
    """
    src_mp4 = Path(mp4_path) if mp4_path is not None else _demo_paths(data_dir, scheme, variant)[0]
    if not src_mp4.is_file():
        return None
    poster = demo_poster_path(data_dir, scheme, variant)
    try:
        if poster.is_file() and poster.stat().st_size > 1000:
            if poster.stat().st_mtime >= src_mp4.stat().st_mtime:
                return poster
    except OSError:
        pass

    poster.parent.mkdir(parents=True, exist_ok=True)
    tmp_poster = poster.with_name(f'.{poster.stem}.{os.getpid()}.tmp.jpg')
    extracted = False

    # Fast path: PyAV decode single representative frame around target_sec
    try:
        import av
        from PIL import Image

        with av.open(str(src_mp4)) as container:
            vstream = next((s for s in container.streams if s.type == 'video'), None)
            if vstream is not None:
                dur = float(container.duration) / float(av.time_base) if container.duration else 0.0
                seek_sec = min(target_sec, dur * 0.35) if dur > 0.6 else 0.0
                if seek_sec > 0.1:
                    try:
                        container.seek(int(seek_sec * av.time_base), any_frame=False, backward=True)
                    except Exception:
                        pass
                chosen_img = None
                for frame in container.decode(vstream):
                    t = float(frame.time) if frame.time is not None else 0.0
                    chosen_img = frame.to_image()
                    if t >= max(0.0, seek_sec - 0.15):
                        break
                if chosen_img is None:
                    container.seek(0)
                    for frame in container.decode(vstream):
                        chosen_img = frame.to_image()
                        break
                if chosen_img is not None:
                    img = chosen_img.convert('RGB')
                    if img.width > width:
                        new_h = max(2, round(img.height * width / img.width) // 2 * 2)
                        img = img.resize((width, new_h), Image.Resampling.LANCZOS)
                    img.save(str(tmp_poster), format='JPEG', quality=82, optimize=True)
                    if tmp_poster.is_file() and tmp_poster.stat().st_size > 500:
                        os.replace(tmp_poster, poster)
                        extracted = True
    except Exception as exc:
        LOG.debug('PyAV poster extract fallback for %s/%s: %s', scheme, variant, exc)
    finally:
        if not extracted:
            tmp_poster.unlink(missing_ok=True)

    if extracted:
        return poster

    # Fallback: ffmpeg single-frame grab
    try:
        import shutil
        import subprocess

        ff = shutil.which('ffmpeg')
        if ff:
            for ss in (str(target_sec), '0.2'):
                proc = subprocess.run(
                    [
                        ff, '-y', '-v', 'error', '-nostdin',
                        '-ss', ss, '-i', str(src_mp4),
                        '-frames:v', '1',
                        '-vf', f'scale=min({width}\\,iw):-2',
                        '-q:v', '5',
                        str(tmp_poster),
                    ],
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                if proc.returncode == 0 and tmp_poster.is_file() and tmp_poster.stat().st_size > 500:
                    os.replace(tmp_poster, poster)
                    return poster
                tmp_poster.unlink(missing_ok=True)
    except Exception as exc:
        LOG.warning('ffmpeg poster extract failed for %s/%s: %s', scheme, variant, exc)
        tmp_poster.unlink(missing_ok=True)

    return poster if poster.is_file() else None


def read_demo_meta(data_dir: Path, scheme: str, variant: str) -> dict | None:
    _, meta_path = _demo_paths(data_dir, scheme, variant)
    if not meta_path.is_file():
        return None
    try:
        parsed = json.loads(meta_path.read_text(encoding='utf-8'))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def is_demo_fresh(
    data_dir: Path,
    scheme: str,
    variant: str,
    *,
    require_hyperframes: bool | None = None,
) -> bool:
    target, _ = _demo_paths(data_dir, scheme, variant)
    if not target.is_file() or target.stat().st_size <= 1024:
        return False
    meta = read_demo_meta(data_dir, scheme, variant)
    expected_ver = demo_version_for(scheme)
    if not meta or meta.get('version') != expected_ver:
        return False
    if scheme == 'lanshu':
        hf_needed = require_hyperframes is not False
        if hf_needed and meta.get('engine') != 'hyperframes':
            return False
    return True


def _write_demo_audio(path: Path, seconds: float = DEMO_DURATION, sample_rate: int = 24000, *, style: str = 'lanshu') -> None:
    """Synthesize pleasant, rhythmic showcase background audio (8-bit chiptune for Pixel, warm Rhodes chords for Lanshu)."""
    n = int(round(seconds * sample_rate))
    t = np.linspace(0.0, seconds, n, endpoint=False)
    sig = np.zeros(n, dtype=np.float64)

    if style == 'pixel':
        # Playful 8-bit chiptune arpeggio across 3 musical bars (C major -> F major -> G major -> C)
        notes = [
            261.63, 329.63, 392.00, 523.25, 392.00, 329.63,
            349.23, 440.00, 523.25, 698.46, 523.25, 440.00,
            392.00, 493.88, 587.33, 783.99, 587.33, 493.88,
            523.25, 659.25, 783.99, 1046.50,
        ]
        step = seconds / len(notes)
        for idx, freq in enumerate(notes):
            s0 = int(round(idx * step * sample_rate))
            s1 = min(n, int(round((idx + 1) * step * sample_rate)))
            if s1 <= s0:
                continue
            lt = np.linspace(0.0, (s1 - s0) / sample_rate, s1 - s0, endpoint=False)
            # Soft square/triangle blend (pleasant, zero harsh clipping)
            tone = 0.65 * np.sin(2.0 * np.pi * freq * lt) + 0.22 * np.sin(2.0 * np.pi * (freq * 3.0) * lt) * 0.33
            env = np.minimum(1.0, lt / 0.015) * np.exp(-lt * 4.5)
            sig[s0:s1] += tone * env * 0.14
        # Soft bass pulse on beat boundaries
        for b_idx, b_freq in enumerate((130.81, 174.61, 196.00)):
            s0 = int(round(b_idx * (seconds / 3.0) * sample_rate))
            s1 = min(n, int(round((b_idx + 1) * (seconds / 3.0) * sample_rate)))
            lt = np.linspace(0.0, (s1 - s0) / sample_rate, s1 - s0, endpoint=False)
            sig[s0:s1] += np.sin(2.0 * np.pi * b_freq * lt) * np.exp(-lt * 1.6) * 0.07
    else:
        # Warm Rhodes-like chord progression across 3 beats (Cmaj7 -> Am7 -> Fmaj7/G)
        chords = [
            (261.63, 329.63, 392.00, 493.88),
            (220.00, 261.63, 329.63, 392.00),
            (174.61, 261.63, 329.63, 440.00),
        ]
        bar = seconds / len(chords)
        for idx, chord in enumerate(chords):
            s0 = int(round(idx * bar * sample_rate))
            s1 = min(n, int(round((idx + 1) * bar * sample_rate)))
            lt = np.linspace(0.0, (s1 - s0) / sample_rate, s1 - s0, endpoint=False)
            env = np.minimum(1.0, lt / 0.08) * np.minimum(1.0, ((s1 - s0) / sample_rate - lt) / 0.18) * np.exp(-lt * 0.55)
            bar_sig = sum(
                (np.sin(2.0 * np.pi * f * lt) + 0.18 * np.sin(4.0 * np.pi * f * lt)) * (0.052 / (1 + 0.25 * k))
                for k, f in enumerate(chord)
            )
            sig[s0:s1] += bar_sig * env

    fade = np.minimum(1.0, t / 0.12) * np.minimum(1.0, (seconds - t) / 0.25)
    pcm = np.clip(sig * fade * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


# Reusable rich visual blocks with exact schemas expected by performed_beats.js & pixel_video.py
_CMP_AD = {
    'left_title': '传统硬广',
    'left_body': '只堆产品参数，划走快',
    'right_title': '信息图解',
    'right_body': '痛点场景 + 清晰结论',
    'verdict': '精准咨询提升 3 倍',
}
_BARS_CONV = [
    {'label': '纯产品背书', 'value': 24, 'max': 100, 'value_text': '24%', 'tone': 'warn'},
    {'label': '普通口播', 'value': 52, 'max': 100, 'value_text': '52%', 'tone': 'default'},
    {'label': '完全体图解', 'value': 88, 'max': 100, 'value_text': '88%', 'tone': 'accent'},
]
_FORMULA_GROWTH = {
    'parts': [
        {'text': '痛点场景', 'sub': '真实焦虑', 'role': 'term'},
        {'text': '×', 'role': 'op'},
        {'text': '证据对比', 'sub': '一眼看清', 'role': 'term'},
        {'text': '=', 'role': 'op'},
        {'text': '3倍咨询', 'sub': '主动私信', 'role': 'res'},
    ],
}
_RECEIPT_AUDIT = {
    'header': '高转化内容核对单',
    'rows': [
        {'k': '痛点钩子开场', 'v': '+45% 完播'},
        {'k': '对比图表拆解', 'v': '3.0x 咨询'},
        {'k': '自然资料指引', 'v': '0 限流风险'},
    ],
    'total': '稳定获客闭环',
}
_STEPS_3 = [
    {'title': '第1步', 'detail': '切中客户真实疑问'},
    {'title': '第2步', 'detail': '用对比与数据讲透逻辑'},
    {'title': '第3步', 'detail': '给出清晰行动指引'},
]
_DIALOGUE_DEMO = [
    {'speaker': 'client', 'text': '同样讲专业知识，为什么别人咨询多 3 倍？'},
    {'speaker': 'host', 'text': '把枯燥条款换成场景对比和证据清单，客户一看就懂！'},
]


def _make_pixel_demo(variant: str) -> tuple[str, str, list, dict]:
    style_name, style_desc = PIXEL_STYLES[variant]
    d = DEMO_DURATION
    b1, b2 = round(d / 3.0, 2), round(2.0 * d / 3.0, 2)

    if variant == 'console':
        title = '科技终端 · 3 倍咨询转化公式拆解'
        body = '精准获客等于痛点场景乘以证据对比。实测痛点开场完播 88%，核对清单跑通获客闭环。'
        captions = [
            [0.0, b1, '核心公式：痛点场景 × 证据对比 = 3倍精准咨询。'],
            [b1, b2, '遥测实测：结构化图解完播 88%，远超纯参数口播。'],
            [b2, d, '按三项核对清单落地，稳定产出高咨询视频。'],
        ]
        beats = [
            {
                'start': 0.0, 'end': b1, 'kind': 'opening', 'layout': 'formula',
                'headline': '科技终端 · 获客公式推演', 'label': '核心公式',
                'subline': style_desc[:28], 'cue': '3倍咨询', 'cue_at': 0.45,
                'keywords': ['公式', '场景'], 'motif': 'shield', 'stamp': '系统推演', 'scene_bg': 'classroom',
                'text': captions[0][2], 'formula': _FORMULA_GROWTH,
            },
            {
                'start': b1, 'end': b2, 'kind': 'number', 'layout': 'bars',
                'headline': '不同内容形态完播率遥测', 'label': '数据遥测',
                'subline': 'CRT 柱状图一眼看清转化差距', 'cue': '88%', 'cue_at': b1 + 0.4,
                'keywords': ['88%', '完播'], 'motif': 'money', 'stamp': '实测数据', 'scene_bg': 'stage',
                'text': captions[1][2], 'bars': _BARS_CONV,
            },
            {
                'start': b2, 'end': d, 'kind': 'close', 'layout': 'receipt',
                'headline': '高转化爆款核对清单', 'label': '落地清单',
                'subline': '每条视频照单核查，稳定起量', 'cue': '闭环', 'cue_at': b2 + 0.4,
                'keywords': ['清单', '闭环'], 'motif': 'map', 'stamp': '核验通过', 'scene_bg': 'hall',
                'text': captions[2][2], 'receipt': _RECEIPT_AUDIT,
            },
        ]
    elif variant == 'quest':
        title = '冒险图鉴 · 从痛点到信任的通关路径'
        body = '告别盲目发视频，一路打通痛点共鸣、证据拆解与信任成交三个地标，三步拿下精准咨询。'
        captions = [
            [0.0, b1, '告别盲目堆参数，场景图解让咨询翻 3 倍。'],
            [b1, b2, '通关三大地标：痛点共鸣、证据拆解、信任成交。'],
            [b2, d, '按三步图鉴落地，让客户主动来找你。'],
        ]
        beats = [
            {
                'start': 0.0, 'end': b1, 'kind': 'opening', 'layout': 'compare',
                'headline': '冒险图鉴 · 策略对决', 'label': '策略对比',
                'subline': style_desc[:28], 'cue': '3倍咨询', 'cue_at': 0.45,
                'keywords': ['对比', '图鉴'], 'motif': 'shield', 'stamp': '策略对比', 'scene_bg': 'stage',
                'text': captions[0][2], 'compare': _CMP_AD,
            },
            {
                'start': b1, 'end': b2, 'kind': 'steps', 'layout': 'journey',
                'headline': '客户信任升级通关路线', 'label': '通关地标',
                'subline': 'RPG 地图串联核心说服节点', 'cue': '升级', 'cue_at': b1 + 0.4,
                'keywords': ['地标', '信任'], 'motif': 'map', 'stamp': 'LEVEL UP', 'scene_bg': 'hall',
                'text': captions[1][2], 'landmarks': ['痛点共鸣', '证据拆解', '信任成交'], 'level_up': True,
            },
            {
                'start': b2, 'end': d, 'kind': 'close', 'layout': 'steps',
                'headline': '三步拿捏高咨询', 'label': '通关步骤',
                'subline': '暖琥珀像素风，亲和力拉满', 'cue': '三步', 'cue_at': b2 + 0.4,
                'keywords': ['三步', '获客'], 'motif': 'money', 'stamp': '任务达成', 'scene_bg': 'classroom',
                'text': captions[2][2], 'steps': _STEPS_3,
            },
        ]
    else:  # arcade
        title = '街机闯关 · 三步拆解高咨询爆款'
        body = '同样发视频，讲场景比堆参数咨询多 3 倍。实测结构化图解完播 88%，三步立刻起量。'
        captions = [
            [0.0, b1, '同样发视频，为什么别人咨询多 3 倍？'],
            [b1, b2, '实测结构化像素图解完播 88%，远超纯参数介绍。'],
            [b2, d, '按这三步闯关落地，让精准客户主动找你。'],
        ]
        beats = [
            {
                'start': 0.0, 'end': b1, 'kind': 'opening', 'layout': 'compare',
                'headline': f'{style_name} · 爆款策略对决', 'label': '核心对比',
                'subline': style_desc[:28], 'cue': '3倍咨询', 'cue_at': 0.45,
                'keywords': ['对比', '场景'], 'motif': 'shield', 'stamp': '核心对比', 'scene_bg': 'stage',
                'text': captions[0][2], 'compare': _CMP_AD,
            },
            {
                'start': b1, 'end': b2, 'kind': 'number', 'layout': 'bars',
                'headline': '不同表达方式完播率实测', 'label': '数据拆解',
                'subline': '红金霓虹柱状图，视觉记忆强', 'cue': '88%', 'cue_at': b1 + 0.4,
                'keywords': ['88%', '完播'], 'motif': 'money', 'stamp': '高分突破', 'scene_bg': 'classroom',
                'text': captions[1][2], 'bars': _BARS_CONV,
            },
            {
                'start': b2, 'end': d, 'kind': 'close', 'layout': 'steps',
                'headline': '三步打造爆款获客视频', 'label': '三步落地',
                'subline': '套用官方像素组件，高密输出', 'cue': '三步', 'cue_at': b2 + 0.4,
                'keywords': ['三步', '获客'], 'motif': 'map', 'stamp': '通关指南', 'scene_bg': 'hall',
                'text': captions[2][2], 'steps': _STEPS_3,
            },
        ]

    sb = {
        'title': title,
        'duration': d,
        'source': 'ai_storyboard',
        'chapters': [
            {'n': 1, 'title': f'{style_name}视觉开场', 'start': 0.0},
            {'n': 2, 'title': '数据与逻辑拆解', 'start': b1},
            {'n': 3, 'title': '三步行动落地', 'start': b2},
        ],
        'recap_points': [
            {'title': '痛点直击', 'text': '开场点出真实业务卡点'},
            {'title': '图解对比', 'text': '用官方像素组件一眼看懂'},
            {'title': '精准获客', 'text': '三步结构带动主动咨询'},
        ],
        'beats': beats,
    }
    return title, body, captions, sb


# Tailored 3-beat layout triads showcasing each of the 10 official 2D Lanshu visual kits
_LANSHU_PROFILES: dict[str, tuple[tuple[str, str, str], str]] = {
    'editorial': (('compare', 'receipt', 'steps'), '暖白纸与朱红重点，适合高信任专业解析'),
    'signal': (('bars', 'formula', 'steps'), '暗色科技遥测仪表盘，数据趋势一目了然'),
    'notebook': (('compare', 'steps', 'bars'), '方格纸手帐荧光笔标记，亲切好读易收藏'),
    'paper': (('compare', 'bars', 'steps'), '立体书折页弹出卡片，多层次视觉叙事'),
    'comic': (('compare', 'bars', 'steps'), '波普漫画网点冲击波，强节奏抓注意力'),
    'drafting': (('formula', 'compare', 'steps'), '工程蓝图网格与公式标注，条理清晰严谨'),
    'chalkboard': (('formula', 'bars', 'steps'), '黑板粉笔板书推演，老师讲课式高信任感'),
    'reasoning': (('formula', 'number', 'steps'), '逻辑公式与核心指标逐步推导，说服力强'),
    'casefile': (('receipt', 'compare', 'steps'), '软木板案卷证据清单配红章，深度拆解利器'),
    'sitcom': (('dialogue', 'receipt', 'steps'), '双人舞台对话配现场证据，还原客户真实问答'),
}


def _make_lanshu_demo(variant: str) -> tuple[str, str, list, dict]:
    style_name, style_desc = LANSHU_STYLES[variant]
    layouts, tagline = _LANSHU_PROFILES.get(variant, (('compare', 'bars', 'steps'), style_desc))
    d = DEMO_DURATION
    b1, b2 = round(d / 3.0, 2), round(2.0 * d / 3.0, 2)
    title = f'{style_name} · 蓝书官方完全体示例'
    body = f'{style_name}风格：{tagline}。用官方 HyperFrames 信息图讲清业务价值，实测完播率达 88%。'
    captions = [
        [0.0, b1, f'蓝书「{style_name}」：{tagline}。'],
        [b1, b2, '官方组件搭配数据与证据拆解，完播率提升至 88%。'],
        [b2, d, '三步跑通高转化内容，让精准客户主动咨询。'],
    ]

    def _beat(idx: int, start: float, end: float, layout: str) -> dict:
        base = {
            'start': start, 'end': end,
            'kind': 'opening' if idx == 0 else ('close' if idx == 2 else 'number'),
            'layout': layout,
            'subline': style_desc[:30],
            'cue_at': round(start + 0.4, 2),
            'keywords': [style_name, '完全体'],
            'motif': ('shield', 'money', 'map')[idx],
            'scene_bg': ('stage', 'classroom', 'hall')[idx],
            'text': captions[idx][2],
        }
        if layout == 'compare':
            return {**base, 'headline': f'{style_name} · 信息图对比', 'label': '核心对比',
                    'cue': '3倍咨询', 'stamp': '核心对比', 'compare': _CMP_AD}
        if layout == 'bars':
            return {**base, 'headline': '不同表达方式完播率对比', 'label': '数据拆解',
                    'cue': '88%', 'stamp': '实测 88%', 'bars': _BARS_CONV}
        if layout == 'formula':
            return {**base, 'headline': f'{style_name} · 高转化公式推导', 'label': '公式推演',
                    'cue': '3倍咨询', 'stamp': '核心公式', 'formula': _FORMULA_GROWTH}
        if layout == 'receipt':
            return {**base, 'headline': '高转化内容证据核对单', 'label': '证据清单',
                    'cue': '闭环', 'stamp': '证据核验', 'receipt': _RECEIPT_AUDIT}
        if layout == 'number':
            return {**base, 'headline': '结构化图解实测完播率', 'label': '关键指标',
                    'cue': '88%', 'stamp': '实测领先',
                    'metric': {'value': 88, 'unit': '%', 'display': '88%', 'caption': '结构化信息图平均完播率'}}
        if layout == 'dialogue':
            return {**base, 'headline': '客户最常问的获客难题', 'label': '真实对话',
                    'cue': '3倍咨询', 'stamp': '双人对话', 'dialogue': _DIALOGUE_DEMO}
        return {**base, 'headline': '三步打造爆款获客视频', 'label': '三步落地',
                'cue': '三步', 'stamp': '落地步骤', 'steps': _STEPS_3}

    beats = [
        _beat(0, 0.0, b1, layouts[0]),
        _beat(1, b1, b2, layouts[1]),
        _beat(2, b2, d, layouts[2]),
    ]
    sb = {
        'title': title,
        'duration': d,
        'source': 'ai_storyboard',
        'chapters': [
            {'n': 1, 'title': f'{style_name}核心风格', 'start': 0.0},
            {'n': 2, 'title': '证据与数据拆解', 'start': b1},
            {'n': 3, 'title': '三步行动落地', 'start': b2},
        ],
        'recap_points': [
            {'title': '风格辨识', 'text': tagline[:24]},
            {'title': '结构图解', 'text': '官方 HyperFrames 组件直观表达'},
            {'title': '高效获客', 'text': '三步闭环提升精准咨询'},
        ],
        'beats': beats,
    }
    return title, body, captions, sb


def _cleanup_stale_demo_temps(demo_dir: Path, max_age_seconds: float = 1800.0) -> None:
    """Remove orphaned `.demo-*` temporary directories and retired style demo files."""
    if not demo_dir.is_dir():
        return
    import shutil
    cutoff = datetime.now(timezone.utc).timestamp() - max_age_seconds
    valid_variants = set(PIXEL_STYLES) if demo_dir.name == 'pixel' else (
        set(LANSHU_STYLES) if demo_dir.name == 'lanshu' else None
    )
    for entry in demo_dir.iterdir():
        if entry.name.startswith('.demo-') and entry.is_dir():
            try:
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                pass
            continue
        if valid_variants is not None and entry.is_file():
            stem = entry.name
            if stem.endswith('.meta.json'):
                var = stem[:-len('.meta.json')]
            elif stem.endswith('.mp4'):
                var = stem[:-len('.mp4')]
            elif stem.startswith('.') and stem.endswith('.lock'):
                var = stem[1:-len('.lock')]
            else:
                continue
            if var and not var.startswith('.tmp-') and var not in valid_variants:
                try:
                    entry.unlink(missing_ok=True)
                except OSError:
                    pass


def _make_markmap_demo() -> tuple[str, str, list, str]:
    title = '家庭保障三层配置思维导图'
    body = '第一层先配百万医疗险兜底大额住院，第二层配重疾险补偿收入损失，第三层按家庭支出补齐意外与寿险。'
    d = DEMO_DURATION
    b1, b2 = round(d / 3.0, 2), round(2.0 * d / 3.0, 2)
    captions = [
        [0.0, b1, '第一层：百万医疗险，解决大额住院医药费。'],
        [b1, b2, '第二层：重疾险给付，补偿术后 3 年收入断档。'],
        [b2, d, '第三层：意外与定寿，守住全家现金流底线。'],
    ]
    outline = """# 家庭保障三层配置

## 一、百万医疗险
- 报销大额住院费
- 覆盖院外靶向药
- 每年几百元杠杆高

## 二、重疾险给付
- 确诊达标直接赔钱
- 补偿 3 年收入损失
- 保额建议 30–50 万

## 三、意外与定寿
- 覆盖日常摔伤烫伤
- 兜底房贷与教育金
- 先保大人再保小孩
"""
    return title, body, captions, outline


def _make_flat_demo() -> tuple[str, str, list[list], dict]:
    d = DEMO_DURATION
    b1, b2 = round(d / 3.0, 2), round(d * 2.0 / 3.0, 2)
    title = '家庭保障三笔钱怎么分配'
    body = '先去窗口把基础医保办稳，再到深夜书桌算清预算账，最后对照宣传栏避开常见误区。'
    captions = [
        [0.0, b1, '第一步先去窗口，把基础医保和报销底线打稳。'],
        [b1, b2, '第二步坐下来算清账，大额住院交给百万医疗兜底。'],
        [b2, d, '第三步核对条款对比，按需配置绝不白花冤枉钱。'],
    ]
    plan = {
        'title': title,
        'topic': '平涂矢量实景拆解',
        'duration': d,
        'badge': None,
        'shots': [
            {
                'from': 0.0, 'to': b1, 'sceneAt': 0.0, 'stage': 'service_window',
                'cam': {'cx': 960, 'cy': 540, 'k': 1.0}, 'trans': 'cut',
                'tab': '镜 01', 'pot': '基础医保打底',
                'props': {
                    'sign': '保障规划服务窗口', 'screen_top': '优 先 顺 序', 'screen_big': 'STEP 1',
                    'screen_sub': '先确认基础医保', 'screen_wait': '报销底线最关键',
                    'banner': '第一步：先把基础医保这道地基打稳', 'doc_text': '医保单', 'stamp': '已打底',
                },
                'overlays': [{'kind': 'huazi', 'text': '先打稳地基', 'x': 740, 'y': 340, 'at': 0.55, 'until': b1 - 0.1}],
            },
            {
                'from': b1, 'to': b2, 'sceneAt': b1, 'stage': 'night_desk',
                'cam': {'cx': 970, 'cy': 660, 'k': 1.45}, 'trans': 'dissolve',
                'tab': '镜 02', 'pot': '算清医疗账',
                'props': {
                    'calc_num': '3913', 'paper_title': '家庭年度保障拆解',
                    'paper_expr': '基础医保 + 百万医疗', 'paper_result': '大额住院不发愁',
                },
                'overlays': [{'kind': 'burst', 'ch': '!', 'x': 1148, 'y': 530, 'at': 0.45, 'until': (b2 - b1) - 0.1}],
            },
            {
                'from': b2, 'to': d, 'sceneAt': b2, 'stage': 'notice_board',
                'cam': {'cx': 1047, 'cy': 500, 'k': 1.38}, 'trans': 'push',
                'tab': '镜 03', 'pot': '避坑三核对',
                'props': {
                    'board_title': '保障避坑核心对照', 'ok_title': '按需搭配', 'ok_sub': '先保大风险',
                    'no_title': '盲目跟风', 'no_sub': '易花冤枉钱',
                    'chips': ['核对续保', '看清外购药', '如实告知'],
                },
                'overlays': [{'kind': 'ring', 'x': 986, 'y': 428, 'rx': 62, 'ry': 62, 'at': 0.3, 'color': '#3d8f4f'}],
            },
        ],
        'subtitles': captions,
        'actions': [
            {'t': round(b1 - 0.06, 2), 'action': 'whoosh', 'variant': 'short', 'direction': 'ltr'},
            {'t': round(b2 - 0.06, 2), 'action': 'whoosh', 'variant': 'short', 'direction': 'rtl'},
        ],
        'source': 'demo_flat_plan',
    }
    return title, body, captions, plan


def ensure_style_demo(
    data_dir: Path,
    scheme: str,
    variant: str,
    *,
    skill_dir: Path,
    force: bool = False,
) -> Path | None:
    if scheme == 'pixel' and variant not in PIXEL_STYLES:
        return None
    if scheme == 'lanshu' and variant not in LANSHU_STYLES:
        return None
    if scheme == 'markmap' and variant not in MARKMAP_STYLES:
        return None
    if scheme == 'flat' and variant not in FLAT_STYLES:
        return None
    if scheme not in ('pixel', 'lanshu', 'markmap', 'flat'):
        return None

    target, meta_path = _demo_paths(data_dir, scheme, variant)
    if not force and is_demo_fresh(data_dir, scheme, variant):
        return target

    demo_dir = target.parent
    demo_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_demo_temps(demo_dir)
    lock_path = demo_dir / f'.{variant}.lock'
    with lock_path.open('a') as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        if not force and is_demo_fresh(data_dir, scheme, variant):
            return target
        with TemporaryDirectory(prefix=f'.demo-{scheme}-{variant}-', dir=demo_dir) as tmp:
            work = Path(tmp)
            engine_used = 'pixkit'
            hf_error = None
            if scheme == 'pixel':
                title, body, captions, sb = _make_pixel_demo(variant)
                _write_demo_audio(work / 'narration.wav', seconds=DEMO_DURATION, style='pixel')
                (work / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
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
                engine_used = 'pixkit+jaycen-v5' if jaycen_px_ready() else 'pixkit'
            elif scheme == 'markmap':
                if not markmap_rt_ready():
                    return None
                title, body, captions, outline_md = _make_markmap_demo()
                _write_demo_audio(work / 'narration.wav', seconds=DEMO_DURATION, style='lanshu')
                (work / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
                (work / 'markmap_outline.md').write_text(outline_md, encoding='utf-8')
                manifest = work / 'job.json'
                manifest.write_text(json.dumps({
                    'title': title,
                    'body': body,
                    'scheme': 'markmap',
                    'variant': variant,
                    'aspect_ratio': '16:9',
                    'external_covers': True,
                    'prompt': '',
                }, ensure_ascii=False), encoding='utf-8')
                render_markmap(manifest)
                rendered = work / 'video.mp4'
                engine_used = 'markmap'
            elif scheme == 'flat':
                if not flat_rt_ready():
                    return None
                title, body, captions, flat_plan = _make_flat_demo()
                _write_demo_audio(work / 'narration.wav', seconds=DEMO_DURATION, style='lanshu')
                (work / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
                (work / 'flat_plan.json').write_text(json.dumps(flat_plan, ensure_ascii=False), encoding='utf-8')
                manifest = work / 'job.json'
                manifest.write_text(json.dumps({
                    'title': title,
                    'body': body,
                    'scheme': 'flat',
                    'variant': variant,
                    'aspect_ratio': '16:9',
                    'external_covers': True,
                    'prompt': '',
                }, ensure_ascii=False), encoding='utf-8')
                render_flat(manifest)
                rendered = work / 'video.mp4'
                engine_used = 'flat_stagekit'
            else:
                title, body, captions, sb = _make_lanshu_demo(variant)
                _write_demo_audio(work / 'narration.wav', seconds=DEMO_DURATION, style='lanshu')
                (work / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
                (work / 'storyboard.json').write_text(json.dumps(sb, ensure_ascii=False), encoding='utf-8')
                manifest = work / 'job.json'
                manifest.write_text(json.dumps({
                    'title': title,
                    'body': body,
                    'scheme': 'lanshu',
                    'variant': variant,
                    'external_covers': True,
                    'prompt': '',
                }, ensure_ascii=False), encoding='utf-8')
                if not lanshu_hf_ready():
                    return None
                render_lanshu(manifest)
                mix_narration(work)
                rendered = work / 'video.mp4'
                engine_used = 'hyperframes'

            if rendered.is_file() and rendered.stat().st_size > 1024:
                staging = demo_dir / f'.tmp-{variant}.mp4'
                staging.write_bytes(rendered.read_bytes())
                staging.replace(target)
                probe = _probe_mp4(target)
                meta = {
                    'version': demo_version_for(scheme),
                    'scheme': scheme,
                    'variant': variant,
                    'engine': engine_used,
                    **probe,
                    'hf_error': hf_error,
                    'updated_at': _now_iso(),
                }
                meta_tmp = demo_dir / f'.tmp-{variant}.meta.json'
                meta_tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
                meta_tmp.replace(meta_path)
                try:
                    ensure_style_demo_poster(data_dir, scheme, variant, mp4_path=target)
                except Exception as exc:
                    LOG.debug('Pre-generating style demo poster for %s/%s skipped: %s', scheme, variant, exc)
                return target
    return None


def demos_status(data_dir: Path) -> dict:
    """Summarize freshness and engine coverage for all Pixel + Lanshu + Markmap + Flat style demos."""
    data_dir = Path(data_dir).resolve()
    hf_ready = lanshu_hf_ready()
    fresh_pixel = 0
    fresh_hyperframes = 0
    fresh_markmap = 0
    fresh_flat = 0
    builtin_fallback = 0
    pending: list[str] = []
    errors: dict[str, str] = {}

    for variant in PIXEL_STYLES:
        if is_demo_fresh(data_dir, 'pixel', variant, require_hyperframes=hf_ready):
            fresh_pixel += 1
        else:
            pending.append(f'pixel/{variant}')

    for variant in LANSHU_STYLES:
        meta = read_demo_meta(data_dir, 'lanshu', variant)
        if is_demo_fresh(data_dir, 'lanshu', variant):
            if meta and meta.get('engine') == 'hyperframes':
                fresh_hyperframes += 1
            else:
                builtin_fallback += 1
        else:
            pending.append(f'lanshu/{variant}')
        if meta and meta.get('version') == DEMO_VERSION and meta.get('hf_error'):
            errors[f'lanshu/{variant}'] = str(meta['hf_error'])

    for variant in MARKMAP_STYLES:
        if is_demo_fresh(data_dir, 'markmap', variant):
            fresh_markmap += 1
        else:
            pending.append(f'markmap/{variant}')

    for variant in FLAT_STYLES:
        if is_demo_fresh(data_dir, 'flat', variant):
            fresh_flat += 1
        else:
            pending.append(f'flat/{variant}')

    total = len(PIXEL_STYLES) + len(LANSHU_STYLES) + len(MARKMAP_STYLES) + len(FLAT_STYLES)
    ready = fresh_pixel + fresh_hyperframes + fresh_markmap + fresh_flat + builtin_fallback
    key = str(data_dir)
    with _WARM_LOCK:
        th = _WARM_THREADS.get(key)
        warming = bool(th and th.is_alive())
        warm_info = dict(_WARM_STATE.get(key) or {})

    if ready >= total and not warming:
        state = 'ready'
    elif warming:
        state = 'warming'
    elif ready > 0:
        state = 'partial'
    else:
        state = 'pending'

    return {
        'version': PIXEL_DEMO_VERSION,
        'total': total,
        'ready': ready,
        'fresh_pixel': fresh_pixel,
        'fresh_hyperframes': fresh_hyperframes,
        'fresh_markmap': fresh_markmap,
        'fresh_flat': fresh_flat,
        'builtin_fallback': builtin_fallback,
        'pending': pending,
        'errors': errors,
        'state': state,
        'current': warm_info.get('current') if warming else None,
    }


def ensure_all_style_demos_async(
    data_dir: Path,
    *,
    skill_dir: Path,
    force: bool = False,
) -> bool:
    """Start a single-flight low-priority background thread to pre-warm/update all 15 style demos."""
    if not force:
        if os.environ.get('PYTEST_CURRENT_TEST'):
            return False
        if os.environ.get('ACQUISITION_AUTO_DEMOS', '1').strip().lower() in ('0', 'false', 'no', 'off'):
            return False
        if demos_status(data_dir)['state'] == 'ready':
            return False

    data_path = Path(data_dir).resolve()
    key = str(data_path)
    with _WARM_LOCK:
        existing = _WARM_THREADS.get(key)
        if existing and existing.is_alive():
            return False

        def _runner() -> None:
            for sub in ('pixel', 'lanshu', 'markmap', 'flat'):
                _cleanup_stale_demo_temps(data_path / 'video-style-demos' / sub)
            targets = (
                [('pixel', v) for v in PIXEL_STYLES]
                + [('lanshu', v) for v in LANSHU_STYLES]
                + [('markmap', v) for v in MARKMAP_STYLES]
                + [('flat', v) for v in FLAT_STYLES]
            )
            for scheme, variant in targets:
                if not force and is_demo_fresh(data_path, scheme, variant):
                    try:
                        mp4_p = _demo_paths(data_path, scheme, variant)[0]
                        if mp4_p.is_file():
                            ensure_style_demo_poster(data_path, scheme, variant, mp4_path=mp4_p)
                    except Exception:
                        pass
                    continue
                with _WARM_LOCK:
                    _WARM_STATE[key] = {'current': f'{scheme}/{variant}', 'updated_at': _now_iso()}
                try:
                    ensure_style_demo(data_path, scheme, variant, skill_dir=skill_dir, force=force)
                except Exception as exc:
                    LOG.warning('Background style demo %s/%s failed: %s', scheme, variant, exc)
            try:
                from .lanshu_runtime import cleanup_hyperframes_history_cache
                cleanup_hyperframes_history_cache()
            except Exception:
                pass
            with _WARM_LOCK:
                _WARM_STATE.pop(key, None)

        thread = Thread(target=_runner, name='style-demos-warmup', daemon=True)
        _WARM_THREADS[key] = thread
        thread.start()
        return True
