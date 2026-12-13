from __future__ import annotations

import io
import time
import wave

from fastapi.testclient import TestClient
import httpx

from backend.app.db import Record, business_today
from backend.app.integrations import tikhub, transcript
from backend.app.integrations.common import tikhub_budget_key
from backend.app.main import create_app
from backend.app.manage import reset_password


def _make_wav_bytes(seconds: int, rate: int = 16_000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        # Write low-cost silence PCM frames
        chunk = b'\x00\x00' * rate
        for _ in range(seconds):
            w.writeframes(chunk)
    return buf.getvalue()


def _setup_app(tmp_path, daily_budget: int = 1):
    app = create_app(tmp_path)
    reset_password(app, 'admin', 'Admin-123456!')
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'Admin-123456!'}).status_code == 200
    assert client.put(
        '/api/settings',
        json={'collection': {'enabled': True, 'api_key': 'test-key-123', 'daily_budget': daily_budget}},
    ).status_code == 200
    team = client.post('/api/teams', json={'name': '增长组'}).json()
    ip = client.post('/api/ips', json={'name': '测试IP', 'team_id': team['id']}).json()
    return app, client, ip


def test_douyin_mplatform_followers_count_fallback():
    parsed = tikhub.author({
        'uid': '998877',
        'nickname': '测试博主',
        'follower_count': 0,
        'mplatform_followers_count': 88500,
    })
    assert parsed['followers'] == 88500


def test_budget_exhausted_blocks_search_retry_comments_and_transcript_upfront(tmp_path, monkeypatch):
    app, client, ip = _setup_app(tmp_path, daily_budget=1)
    monkeypatch.setattr(transcript, 'local_whisper', lambda: ('faster-whisper', 'base'))

    # Seed one TikHub Douyin material
    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '测试长视频',
        'platform': '抖音',
        'platform_id': '7123456789012345678',
        'source': 'https://www.douyin.com/video/7123456789012345678',
        'source_type': 'tikhub',
        'duration': 60,
    }).json()

    # Exhaust today's budget (1/1) for admin
    me = client.get('/api/auth/me').json()
    with app.state.Session() as db:
        db.add(Record(
            id=tikhub_budget_key(me['id'], business_today()),
            kind='integration_budget',
            owner_id=me['id'],
            payload={'calls': 1, 'user_id': me['id'], 'events': []},
        ))
        db.commit()

    # 1. Keyword search blocked upfront with 429 and zero wasted queue rows
    before_runs = len(client.get('/api/collection/runs').json())
    res_search = client.post('/api/collection/search', json={
        'ip_id': ip['id'],
        'platforms': ['douyin'],
        'keywords': '轻创业',
        'pages': 1,
        'max_videos': 5,
        'per_word_limit': 5,
        'comment_pages': 1,
    })
    assert res_search.status_code == 429, res_search.text
    assert '已用满' in res_search.json()['detail']
    assert len(client.get('/api/collection/runs').json()) == before_runs

    # 2. Comment backfill blocked upfront with 429
    res_cmt = client.post(f'/api/collection/materials/{mat["id"]}/comments', json={'pages': 1})
    assert res_cmt.status_code == 429, res_cmt.text
    assert '已用满' in res_cmt.json()['detail']

    # 3. Transcript background retry is DECOUPLED from the 100-call collection search quota and stays allowed (202)
    res_tr = client.post(f'/api/materials/{mat["id"]}/transcript?background=true', json={})
    assert res_tr.status_code == 202, res_tr.text
    # Collection search quota count remains untouched at 1/1
    assert client.get('/api/collection/status').json()['today_calls'] == 1


def test_saved_media_urls_transcribe_with_zero_tikhub_calls_and_gzip_enabled(tmp_path, monkeypatch):
    """Materials carrying saved media_urls from search transcribe with 0 TikHub calls even when collection quota is exhausted."""
    app, client, ip = _setup_app(tmp_path, daily_budget=1)
    monkeypatch.setattr(transcript, 'local_whisper', lambda: ('faster-whisper', 'base'))
    monkeypatch.setattr(transcript, 'transcribe_locally', lambda *a, **kw: '免TikHub直链转写成功。')

    wav = _make_wav_bytes(2, rate=16_000)
    tikhub_calls = []
    cdn_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            tikhub_calls.append(str(request.url))
            return httpx.Response(500)
        if request.url.host.endswith('.zjcdn.com'):
            cdn_calls.append(str(request.url))
            return httpx.Response(200, headers={'Content-Type': 'audio/wav', 'Content-Length': str(len(wav))}, content=wav)
        return httpx.Response(404)

    app.state.integration_transport = httpx.MockTransport(handler)

    # Exhaust collection search quota 1/1
    me = client.get('/api/auth/me').json()
    with app.state.Session() as db:
        db.add(Record(
            id=tikhub_budget_key(me['id'], business_today()),
            kind='integration_budget',
            owner_id=me['id'],
            payload={'calls': 1, 'user_id': me['id'], 'events': []},
        ))
        db.commit()

    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '带缓存直链素材',
        'body': '测试正文' * 300,
        'platform': '抖音',
        'platform_id': '7123456789012345601',
        'source': 'https://www.douyin.com/video/7123456789012345601',
        'source_type': 'tikhub',
        'duration': 20,
        'media_urls': ['https://v3-dy-o.zjcdn.com/cached.wav'],
    }).json()

    res = client.post(f'/api/materials/{mat["id"]}/transcript', json={})
    assert res.status_code == 200, res.text
    assert res.json()['text'] == '免TikHub直链转写成功。'
    assert tikhub_calls == []
    assert len(cdn_calls) == 1
    assert client.get('/api/collection/status').json()['today_calls'] == 1

    # Verify GZipMiddleware compresses large JSON responses cleanly
    gz = client.get('/api/records/materials', headers={'Accept-Encoding': 'gzip'})
    assert gz.status_code == 200
    assert gz.headers.get('content-encoding') == 'gzip'


def test_download_media_resumes_from_http_range_checkpoint(tmp_path):
    full_payload = b'A' * 1024 + b'B' * 1024
    seen_ranges: list[str | None] = []
    call_no = {'n': 0}

    class _DroppingStream(httpx.SyncByteStream):
        def __init__(self, first_part: bytes):
            self._first = first_part

        def __iter__(self):
            yield self._first
            raise httpx.ReadTimeout('simulated mid-stream drop')

    def handler(request: httpx.Request) -> httpx.Response:
        call_no['n'] += 1
        rng = request.headers.get('range')
        seen_ranges.append(rng)
        if call_no['n'] == 1:
            return httpx.Response(
                200,
                headers={'Content-Type': 'video/mp4', 'Content-Length': str(len(full_payload))},
                stream=_DroppingStream(full_payload[:1024]),
            )
        assert rng == 'bytes=1024-'
        return httpx.Response(
            206,
            headers={
                'Content-Type': 'video/mp4',
                'Content-Range': f'bytes 1024-{len(full_payload) - 1}/{len(full_payload)}',
                'Content-Length': str(len(full_payload) - 1024),
            },
            content=full_payload[1024:],
        )

    out_file = tmp_path / 'original.media'
    stages: list[tuple[int, str]] = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        transcript.download_media(
            http,
            'https://v3-dy-o.zjcdn.com/video.mp4',
            out_file,
            time.monotonic(),
            lambda p, s: stages.append((p, s)),
        )

    assert seen_ranges == [None, 'bytes=1024-']
    assert out_file.read_bytes() == full_payload
    assert not (tmp_path / 'original.media.part').exists()


def test_long_video_segmented_checkpoint_resumes_without_extra_tikhub_budget(tmp_path, monkeypatch):
    """Long video (>150s) splits into 120s chunks, saves per-chunk progress, and resumes from failed chunk with 0 extra TikHub calls."""
    app, client, ip = _setup_app(tmp_path, daily_budget=1)
    monkeypatch.setattr(transcript, 'local_whisper', lambda: ('faster-whisper', 'base'))
    monkeypatch.setattr(transcript, 'LONG_VIDEO_SEGMENT_THRESHOLD', 20)
    monkeypatch.setattr(transcript, 'AUDIO_SEGMENT_SECONDS', 10)

    long_wav = _make_wav_bytes(25, rate=16_000)  # 25s -> 3 chunks (10s + 10s + 5s)
    tikhub_calls = []
    cdn_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            tikhub_calls.append(str(request.url))
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'status_code': 0,
                    'aweme_detail': {
                        'video': {'play_addr': {'url_list': ['https://v3-dy-o.zjcdn.com/long.wav']}},
                    },
                },
            })
        if request.url.host.endswith('.zjcdn.com'):
            cdn_calls.append(str(request.url))
            return httpx.Response(200, headers={'Content-Type': 'audio/wav', 'Content-Length': str(len(long_wav))}, content=long_wav)
        return httpx.Response(404)

    app.state.integration_transport = httpx.MockTransport(handler)

    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '超长干货口播视频',
        'platform': '抖音',
        'platform_id': '7123456789012345699',
        'source': 'https://www.douyin.com/video/7123456789012345699',
        'source_type': 'tikhub',
        'duration': 337.667,
    }).json()

    transcribed_chunks: list[str] = []
    fail_once = {'chunk2': True}

    def fake_transcribe(spec, audio, folder, progress, **kwargs):
        name = audio.name
        transcribed_chunks.append(name)
        progress(100)
        if name == 'chunk-002.wav' and fail_once['chunk2']:
            fail_once['chunk2'] = False
            raise transcript.RetryableTranscriptError('模拟第三段超时中断')
        return f'片段内容[{name}]'

    monkeypatch.setattr(transcript, 'transcribe_locally', fake_transcribe)

    # First run: calls TikHub once (consuming 1/1 budget), completes chunk-000 & chunk-001, fails on chunk-002.
    url = f'/api/materials/{mat["id"]}/transcript'
    assert client.post(url + '?background=true', json={}).status_code == 202
    assert transcript.run_next_transcript(app) is True
    assert len(tikhub_calls) == 1
    assert len(cdn_calls) == 1
    assert transcribed_chunks == ['chunk-000.wav', 'chunk-001.wav', 'chunk-002.wav']

    # Collection search quota is NOT touched by transcript link refresh (0/1),
    # while independent transcript link ledger records 1 call, and resuming uses 0 extra calls!
    assert client.get('/api/collection/status').json()['today_calls'] == 0
    # Fast-forward retry_at so worker picks it immediately
    with app.state.Session() as db:
        for r in db.query(Record).filter(Record.kind == 'material_transcript').all():
            r.payload = {**r.payload, 'retry_at': 0}
        db.commit()

    assert transcript.run_next_transcript(app) is True
    final = client.get(url).json()
    assert final['status'] == 'completed'
    assert final['text'] == '片段内容[chunk-000.wav]\n片段内容[chunk-001.wav]\n片段内容[chunk-002.wav]'
    # Verify NO second TikHub call, NO second video download, and chunks 0 & 1 were NOT re-transcribed!
    assert len(tikhub_calls) == 1
    assert len(cdn_calls) == 1
    assert transcribed_chunks == ['chunk-000.wav', 'chunk-001.wav', 'chunk-002.wav', 'chunk-002.wav']
    # Cache directory cleaned up after completion
    cache_root = app.state.data_dir / 'transcript-cache'
    assert not list(cache_root.iterdir())


def test_download_media_follows_allowlisted_cdn_redirect_and_blocks_unsafe_redirect(tmp_path):
    import pytest
    from backend.app.integrations import transcript
    import time as _time

    payload = b'RIFF' + b'\x00' * 100
    seen_hosts = []

    def handler(req: httpx.Request):
        seen_hosts.append(req.url.host)
        if req.url.host == 'v26-web.douyinvod.com':
            return httpx.Response(302, headers={'Location': 'https://v9-cold.zjcdn.com/edge.mp4'})
        if req.url.host == 'v9-cold.zjcdn.com':
            return httpx.Response(200, headers={'Content-Type': 'video/mp4', 'Content-Length': str(len(payload))}, content=payload)
        if req.url.host == 'v1-bad.douyinvod.com':
            return httpx.Response(302, headers={'Location': 'http://127.0.0.1/secret'})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as http:
        out_ok = tmp_path / 'ok.media'
        transcript.download_media(
            http, 'https://v26-web.douyinvod.com/origin.mp4', out_ok, _time.monotonic(), lambda *_: None, platform='抖音',
        )
        assert out_ok.read_bytes() == payload
        assert seen_hosts == ['v26-web.douyinvod.com', 'v9-cold.zjcdn.com']

        out_bad = tmp_path / 'bad.media'
        with pytest.raises(transcript.IntegrationError):
            transcript.download_media(
                http, 'https://v1-bad.douyinvod.com/origin.mp4', out_bad, _time.monotonic(), lambda *_: None, platform='抖音',
            )
        assert '127.0.0.1' not in seen_hosts


def test_audio_file_overwrites_stale_target_with_ffmpeg_y(tmp_path, monkeypatch):
    from backend.app.integrations import transcript

    src = tmp_path / 'original.media'
    src.write_bytes(b'\x00\x00\x00\x18ftypmp42')
    stale_target = tmp_path / 'audio.wav'
    # Simulate leftover corrupted partial wav from an interrupted prior run
    stale_target.write_bytes(b'corrupted-partial-bytes')

    recorded_cmd = []

    def fake_run(cmd, **kwargs):
        recorded_cmd.extend(cmd)
        assert '-y' in cmd
        assert not stale_target.exists()  # Must be pre-unlinked before ffmpeg runs
        stale_target.write_bytes(_make_wav_bytes(1))

    monkeypatch.setattr(transcript, 'ffmpeg_executable', lambda: '/usr/bin/ffmpeg')
    monkeypatch.setattr(transcript.subprocess, 'run', fake_run)

    result = transcript.audio_file(src, stale_target)
    assert result == stale_target
    assert '-y' in recorded_cmd
    assert 'flv,mpegts' in ' '.join(recorded_cmd)

