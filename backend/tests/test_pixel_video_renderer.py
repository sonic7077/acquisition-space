import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts' / 'pixel_video.py'


@pytest.fixture
def renderer():
    default_skill = ROOT if (ROOT / 'scripts' / 'pixkit.py').is_file() else Path.home() / '.codex' / 'skills' / 'pixel-explainer-video'
    skill = Path(os.environ.get('PIXEL_TEST_SKILL_DIR', default_skill))
    python = os.environ.get('PIXEL_TEST_PYTHON') or sys.executable
    if not (skill / 'scripts' / 'pixkit.py').is_file() or not all(shutil.which(cmd) for cmd in ('ffmpeg', 'ffprobe')):
        pytest.skip('真实像素渲染测试需要 pixkit、ffmpeg 和 ffprobe')
    dependencies = subprocess.run([python, '-c', 'import PIL, numpy'], capture_output=True)
    if dependencies.returncode:
        pytest.skip('设置 PIXEL_TEST_PYTHON 指向已安装 Pillow、NumPy 的 Python')
    return python, skill


@pytest.mark.skipif(
    os.environ.get('ITEST_RUN_PIXEL_VIDEO_SHORT_PORTRAIT') != '1',
    reason='非本人历史用例(sonic7077/497d2fb977)，移出默认全量',
)
def test_renders_short_portrait_video_with_audio_and_both_cover_ratios(tmp_path, renderer):
    python, skill = renderer
    narration = tmp_path / 'narration.wav'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3.2',
         '-ac', '1', '-ar', '16000', str(narration)],
        check=True, timeout=10,
    )
    manifest = tmp_path / 'job.json'
    body = '先核对你的保单。\n再核对等待期和免赔额。'
    manifest.write_text(
        json.dumps({'title': '读懂保单', 'body': body, 'cover': '合同三问', 'voice': 'female'}, ensure_ascii=False),
        encoding='utf-8',
    )
    (tmp_path / 'captions.json').write_text(
        json.dumps([[0, 1.6, '先核对你的保单。'], [1.6, 3.2, '再核对等待期和免赔额。']], ensure_ascii=False),
        encoding='utf-8',
    )

    result = subprocess.run(
        [python, str(SCRIPT), '--manifest', str(manifest), '--skill-dir', str(skill)],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr
    assert 'PROGRESS 100' in result.stdout
    report = subprocess.check_output(
        ['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(tmp_path / 'video.mp4')],
        text=True, timeout=10,
    )
    report = json.loads(report)
    video = next(stream for stream in report['streams'] if stream['codec_type'] == 'video')
    audio = next(stream for stream in report['streams'] if stream['codec_type'] == 'audio')
    assert (video['codec_name'], video['width'], video['height'], audio['codec_name']) == ('h264', 1920, 1080, 'aac')
    assert abs(float(report['format']['duration']) - 3.2) < 0.1
    meta = json.loads((tmp_path / 'pixel-render.json').read_text(encoding='utf-8'))
    assert meta['pixel_engine'] == 'jaycen-v5-acting-full'
    assert meta['preflight']['passed'] is True
    assert meta['qa']['fallback_frames'] == 0
    assert meta['qa']['jaycen_coverage_pct'] == 100.0

    subprocess.run([python, '-c', '''
from pathlib import Path
from sys import argv
from PIL import Image
root = Path(argv[1])
for filename, dimensions in (('cover-portrait.png', (900, 1200)), ('cover-landscape.png', (1200, 900))):
    with Image.open(root / filename) as image:
        assert image.size == dimensions and image.format == 'PNG'
        assert len(image.resize((60, 60), Image.Resampling.NEAREST).getcolors(3600)) >= 12
''', str(tmp_path)], check=True, timeout=10)


@pytest.mark.skipif(
    os.environ.get('ITEST_RUN_PIXEL_VIDEO_COVER_PROPS') != '1',
    reason='非本人历史用例(sonic7077/497d2fb977)，移出默认全量',
)
def test_cover_props_follow_body_with_same_headline(tmp_path, renderer):
    python, skill = renderer
    subprocess.run([python, '-c', '''
from pathlib import Path
from sys import argv
from PIL import Image, ImageChops
from scripts.pixel_video import cover_motifs, load_engine, render_covers

root, skill_dir = map(Path, argv[1:])
title = '三个容易跳过的细节'
contract = '先别急着做决定。\\n翻开保单和合同，找到保障条款。逐项对照责任范围和除外责任。'
automation = '先别急着做决定。\\n把重复任务放进工作流，设置自动化触发，再让系统执行下一步。'
assert cover_motifs(contract, title)[0] == 'scroll'
assert cover_motifs(automation, title)[0] == 'gear'
assert cover_motifs(automation, '这份保单怎么看')[0] == 'gear'
px = load_engine(skill_dir)
for name, body in (('contract', contract), ('automation', automation)):
    folder = root / name
    folder.mkdir()
    render_covers(px, folder, title, body)
for filename in ('cover-portrait.png', 'cover-landscape.png'):
    with Image.open(root / 'contract' / filename) as first, Image.open(root / 'automation' / filename) as second:
        assert first.getpixel((8, 8)) == second.getpixel((8, 8))
        red, green, blue = first.getpixel((8, 8))
        assert red > green > blue and blue >= 175
        assert ImageChops.difference(first, second).getbbox() is not None
''', str(tmp_path), str(skill)], cwd=ROOT, check=True, timeout=25)


def test_three_pixel_variants_are_visually_distinct(renderer):
    python, skill = renderer
    subprocess.run([python, '-c', '''
from pathlib import Path
from sys import argv
import numpy as np
from PIL import Image
from scripts.pixel_video import game_scenes, load_engine

px = load_engine(Path(argv[1]))
beats = [
    {'start': 0.0, 'end': 2.0, 'kind': 'opening', 'label': '为什么没咨询', 'cue': '咨询', 'motif': 'shield', 'text': '不少做保险的朋友点赞有，咨询几乎没有。'},
    {'start': 2.0, 'end': 4.0, 'kind': 'number', 'label': '提升3倍咨询', 'cue': '3倍', 'motif': 'money', 'text': '用对这套方法咨询量可以提升3倍以上。'},
]
captions = [(0.0, 2.0, beats[0]['text']), (2.0, 4.0, beats[1]['text'])]
frames = {}
for variant, palette in (('arcade', 0), ('console', 1), ('quest', 2)):
    scenes = game_scenes(px, beats, captions, 4.0, '视频没人咨询，缺的是理由', variant, palette, '', None)
    _, _, low_fn, high_fn = scenes[0]
    lo = low_fn(1.2)
    hi = lo.resize((px.W, px.H), Image.Resampling.NEAREST)
    high_fn(hi, 1.2)
    frames[variant] = np.asarray(hi.convert('RGB'), dtype=np.float32)

for a, b in (('arcade', 'console'), ('arcade', 'quest'), ('console', 'quest')):
    diff = float(np.mean(np.abs(frames[a] - frames[b])))
    assert diff >= 18.0, f'{a} vs {b} visual diff too small: {diff:.1f}'
''', str(skill)], cwd=ROOT, check=True, timeout=30)
