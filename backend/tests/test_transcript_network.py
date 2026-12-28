import os
import sys
from textwrap import dedent

import httpx
import pytest
from fastapi import HTTPException

from backend.app.integrations import transcript


def platform_detail(platform, payload):
    material = {
        'platform': platform,
        'platform_id': '7372484719365098803' if platform == '抖音' else '697c0eee000000000a03c308',
        'content_type': 'video',
    }
    requests = []

    def upstream(request):
        requests.append(request)
        assert request.url.host in ('api.tikhub.dev', 'api.tikhub.io')
        return httpx.Response(200, json={'code': 200, 'data': payload})

    with httpx.Client(transport=httpx.MockTransport(upstream)) as http:
        try:
            return transcript.response_media(http, transcript.video_identity(material), 'fake-token-for-test')
        finally:
            assert len(requests) == 1


def test_douyin_filter_detail_identifies_unavailable_video():
    with pytest.raises(HTTPException) as exc:
        platform_detail('抖音', {
            'status_code': 10209,
            'aweme_detail': None,
            'filter_detail': {'detail_msg': 'provider diagnostic that should not be copied'},
        })
    assert exc.value.status_code == 422
    assert '原视频不可公开访问' in exc.value.detail
    assert 'provider diagnostic' not in exc.value.detail


def test_douyin_uses_bitrate_media_when_primary_address_is_missing_or_malformed():
    assert platform_detail('抖音', {'aweme_detail': {'video': {
        'play_addr_h264': {'url_list': None},
        'play_addr': ['non-object value'],
        'bit_rate': [
            {'play_addr': {'url_list': ['https://invalid.example/private', 'https://v26-web.douyinvod.com/clip.mp4']}},
        ],
    }}}) == ['https://v26-web.douyinvod.com/clip.mp4']


def test_xhs_uses_only_allowed_backup_urls_from_the_video_stream():
    assert platform_detail('小红书', {'data': [{'note_list': [
        {'video': {'media': {'stream': {'h264': [{
            'master_url': 'https://sns-video-bd.xhscdn.com/clip.mp4',
            'backup_urls': ['https://invalid.example/private', 'https://sns-video-bd.xhscdn.com/backup.mp4'],
        }]}}}},
    ]}]}) == [
        'https://sns-video-bd.xhscdn.com/clip.mp4',
        'https://sns-video-bd.xhscdn.com/backup.mp4',
    ]


def test_xhs_accepts_rednote_video_cdn_and_skips_subtitles_and_lookalikes():
    assert platform_detail('小红书', {'code': 0, 'data': [{
        'type': 'video',
        'video_info_v2': {'media': {
            'video': {'subtitles': {'source': [{'url': 'https://sns-subtitle-s10.rednotecdn.com/clip.srt'}]}},
            'stream': {'h264': [{
                'master_url': 'https://sns-v11.rednotecdn.com/clip.mp4',
                'backup_urls': ['https://sns-v27.rednotecdn.com/clip.mp4',
                                'https://sns-v27.rednotecdn.com.example.test/clip.mp4',
                                'https://sns-i11.rednotecdn.com/cover.jpg'],
            }]},
        }},
    }]}) == [
        'https://sns-v11.rednotecdn.com/clip.mp4',
        'https://sns-v27.rednotecdn.com/clip.mp4',
    ]


def test_douyin_accepts_its_provider_returned_zjcdn_video_hosts():
    assert platform_detail('抖音', {'aweme_detail': {'video': {
        'play_addr': {'url_list': [
            'https://v5-dy-ov-experiment.zjcdn.com/clip.mp4',
            'https://v3-dy-o.zjcdn.com/clip.mp4',
            'https://v3-dy-o.zjcdn.com.example.org/clip.mp4',
            'https://www.douyin.com/aweme/v1/play/',
        ]},
    }}}) == [
        'https://v5-dy-ov-experiment.zjcdn.com/clip.mp4',
        'https://v3-dy-o.zjcdn.com/clip.mp4',
    ]


def test_douyin_prefers_pure_audio_track_and_skips_video_only_dash_variants():
    urls = platform_detail('抖音', {'aweme_detail': {'video': {
        'bit_rate_audio': [
            {
                'audio_meta': {
                    'size': 12_671_148,
                    'bitrate': 193_562,
                    'format': 'dash',
                    'media_type': 'audio',
                    'url_list': {
                        'main_url': 'https://v5-dy-ov-experiment.zjcdn.com/audio-192k.m4a',
                        'backup_url': 'https://v3-dy-o.zjcdn.com/audio-192k.m4a',
                        'fallback_url': 'https://www.douyin.com/aweme/v1/play/?video_id=abc',
                    },
                },
            },
            {
                'audio_meta': {
                    'size': 4_500_000,
                    'bitrate': 64_000,
                    'format': 'dash',
                    'media_type': 'audio',
                    'url_list': {
                        'main_url': 'https://v5-dy-ov-experiment.zjcdn.com/audio-64k.m4a',
                        'backup_url': 'https://v3-dy-o.zjcdn.com/audio-64k.m4a',
                    },
                },
            },
        ],
        'play_addr_h264': {
            'data_size': 138_788_768,
            'url_list': ['https://v5-dy-ov-experiment.zjcdn.com/orig-138mb.mp4'],
        },
        'bit_rate': [
            {
                'bit_rate': 504_351,
                'format': 'dash',
                'video_extra': '{"format":"dash"}',
                'play_addr': {'data_size': 33_018_156, 'url_list': ['https://v5-dy-ov-experiment.zjcdn.com/dash-video-only.mp4']},
            },
            {
                'bit_rate': 555_092,
                'format': 'mp4',
                'play_addr': {'data_size': 36_340_070, 'url_list': ['https://v5-dy-ov-experiment.zjcdn.com/muxed-36mb.mp4']},
            },
        ],
    }}})
    assert urls[0] == 'https://v5-dy-ov-experiment.zjcdn.com/audio-64k.m4a'
    assert urls[1] == 'https://v3-dy-o.zjcdn.com/audio-64k.m4a'
    assert urls[2] == 'https://v5-dy-ov-experiment.zjcdn.com/muxed-36mb.mp4'
    assert urls[3] == 'https://v5-dy-ov-experiment.zjcdn.com/orig-138mb.mp4'
    assert 'https://v5-dy-ov-experiment.zjcdn.com/dash-video-only.mp4' not in urls


def test_douyin_skips_dash_video_only_even_without_bit_rate_audio():
    urls = platform_detail('抖音', {'aweme_detail': {'video': {
        'play_addr': {'url_list': ['https://v3-dy-o.zjcdn.com/orig.mp4']},
        'bit_rate': [
            {
                'bit_rate': 300_000,
                'video_extra': '{"PktOffsetMap":"","format":"dash"}',
                'play_addr': {'data_size': 10_000_000, 'url_list': ['https://v5-dy-ov-experiment.zjcdn.com/video-only-dash.mp4']},
            },
            {
                'bit_rate': 500_000,
                'format': 'mp4',
                'play_addr': {'data_size': 15_000_000, 'url_list': ['https://v5-dy-ov-experiment.zjcdn.com/muxed-mp4.mp4']},
            },
        ],
    }}})
    assert urls == [
        'https://v5-dy-ov-experiment.zjcdn.com/muxed-mp4.mp4',
        'https://v3-dy-o.zjcdn.com/orig.mp4',
    ]


def test_local_whisper_reports_live_progress_before_process_exits(tmp_path):
    fake_whisper = tmp_path / 'fake_whisper.py'
    fake_whisper.write_text(dedent(r'''
        import sys
        import time
        from pathlib import Path

        script = Path(__file__)
        sys.stderr.write('provider log containing 99%| that must be ignored\r 25%| partial')
        sys.stderr.flush()
        deadline = time.monotonic() + 2
        while not script.with_suffix('.ack').exists():
            if time.monotonic() >= deadline:
                sys.exit(1)
            time.sleep(0.02)
        sys.stderr.write('\r 20%| stale\r100%| complete\n')
        sys.stderr.flush()
        script.with_suffix('.txt').write_text('原始逐字稿。', encoding='utf-8')
    '''), encoding='utf-8')
    observed = []

    def progress(percent):
        observed.append(percent)
        if percent == 25:
            assert not fake_whisper.with_suffix('.txt').exists()
            fake_whisper.with_suffix('.ack').touch()

    assert transcript.transcribe_locally((sys.executable, 'unused-model'), fake_whisper, tmp_path, progress) == '原始逐字稿。'
    assert observed == [25, 100]


def test_local_whisper_reaps_process_when_progress_is_interrupted(tmp_path):
    fake_whisper = tmp_path / 'fake_whisper.py'
    fake_whisper.write_text(dedent(r'''
        import os
        import sys
        import time
        from pathlib import Path

        Path(__file__).with_suffix('.pid').write_text(str(os.getpid()))
        sys.stderr.write('\r 25%| partial')
        sys.stderr.flush()
        time.sleep(2)
    '''), encoding='utf-8')

    def progress(_percent):
        raise HTTPException(409, '转写任务已变更')

    with pytest.raises(HTTPException, match='转写任务已变更'):
        transcript.transcribe_locally((sys.executable, 'unused-model'), fake_whisper, tmp_path, progress)
    with pytest.raises(ProcessLookupError):
        os.kill(int(fake_whisper.with_suffix('.pid').read_text()), 0)
    assert transcript.LOCAL_ASR.acquire(blocking=False)
    transcript.LOCAL_ASR.release()


def _make_fake_model_dir(root):
    model_dir = root / 'faster-whisper-base'
    model_dir.mkdir(parents=True, exist_ok=True)
    for name, min_bytes in transcript.FASTER_WHISPER_FILES:
        (model_dir / name).write_bytes(b'x' * min(min_bytes, 64))
    return model_dir


def test_faster_whisper_runs_in_isolated_subprocess_and_streams_progress(tmp_path, monkeypatch):
    fake_worker = tmp_path / 'fake_fw_worker.py'
    pid_file = tmp_path / 'child.pid'
    fake_worker.write_text(dedent(f'''
        import argparse, os, sys
        from pathlib import Path
        parser = argparse.ArgumentParser()
        parser.add_argument('--model-dir', required=True)
        parser.add_argument('--audio', required=True)
        parser.add_argument('--output', required=True)
        parser.add_argument('--threads', type=int, default=1)
        parser.add_argument('--beam-size', type=int, default=2)
        parser.add_argument('--language', default='')
        args = parser.parse_args()
        Path({str(pid_file)!r}).write_text(str(os.getpid()))
        sys.stderr.write('STAGE:0:加载本机 Whisper 模型\\nPROGRESS:30\\nPROGRESS:100\\n')
        sys.stderr.flush()
        Path(args.output).write_text('子进程隔离转写成功。', encoding='utf-8')
    '''), encoding='utf-8')

    model_dir = tmp_path / 'model-root'
    monkeypatch.setattr(transcript, 'FASTER_WHISPER_WORKER', fake_worker)
    monkeypatch.setattr(transcript, 'ensure_faster_whisper_model', lambda *a, **kw: model_dir)
    audio = tmp_path / 'sample.wav'
    audio.write_bytes(b'RIFF')

    pcts: list[int] = []
    stages: list[tuple[int, str]] = []
    out = transcript.transcribe_locally(
        ('faster-whisper', 'base'),
        audio,
        tmp_path,
        pcts.append,
        model_dir=model_dir,
        stage_progress=lambda p, s: stages.append((p, s)),
    )
    assert out == '子进程隔离转写成功。'
    assert int(pid_file.read_text()) != os.getpid()
    assert 30 in pcts and 100 in pcts
    assert any('加载本机 Whisper 模型' in s for _, s in stages)


def test_faster_whisper_subprocess_sigkill_does_not_crash_parent_and_is_retryable(tmp_path, monkeypatch):
    fake_worker = tmp_path / 'oom_worker.py'
    fake_worker.write_text(dedent('''
        import os, signal
        os.kill(os.getpid(), signal.SIGKILL)
    '''), encoding='utf-8')
    monkeypatch.setattr(transcript, 'FASTER_WHISPER_WORKER', fake_worker)
    monkeypatch.setattr(transcript, 'ensure_faster_whisper_model', lambda *a, **kw: tmp_path)
    audio = tmp_path / 'sample.wav'
    audio.write_bytes(b'RIFF')

    with pytest.raises(transcript.RetryableTranscriptError, match='信号 9'):
        transcript.transcribe_locally(('faster-whisper', 'base'), audio, tmp_path, lambda _: None)
    assert transcript.LOCAL_ASR.acquire(blocking=False)
    transcript.LOCAL_ASR.release()


def test_faster_whisper_subprocess_timeout_kills_child_and_retries(tmp_path, monkeypatch):
    fake_worker = tmp_path / 'hang_worker.py'
    pid_file = tmp_path / 'hang.pid'
    fake_worker.write_text(dedent(f'''
        import os, time
        from pathlib import Path
        Path({str(pid_file)!r}).write_text(str(os.getpid()))
        time.sleep(30)
    '''), encoding='utf-8')
    monkeypatch.setattr(transcript, 'FASTER_WHISPER_WORKER', fake_worker)
    monkeypatch.setattr(transcript, 'ensure_faster_whisper_model', lambda *a, **kw: tmp_path)
    monkeypatch.setattr(transcript, 'local_asr_timeout', lambda _audio: 0.3)
    audio = tmp_path / 'sample.wav'
    audio.write_bytes(b'RIFF')

    with pytest.raises(transcript.RetryableTranscriptError, match='超时'):
        transcript.transcribe_locally(('faster-whisper', 'base'), audio, tmp_path, lambda _: None)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert transcript.LOCAL_ASR.acquire(blocking=False)
    transcript.LOCAL_ASR.release()


def test_long_video_timeout_covers_5_to_10_minute_videos(tmp_path):
    import wave
    wav_path = tmp_path / 'long.wav'
    with wave.open(str(wav_path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(100)  # lightweight synthetic header representing 338s audio
        w.writeframes(b'\x00\x00' * 33800)
    timeout = transcript.local_asr_timeout(wav_path)
    assert timeout >= 400
    assert timeout <= transcript.MAX_LOCAL_ASR_TIMEOUT
    assert transcript.TRANSCRIPT_LEASE_SECONDS > transcript.MAX_LOCAL_ASR_TIMEOUT
