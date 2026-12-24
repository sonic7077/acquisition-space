import io
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import wave

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import Record, business_today
from backend.app.main import create_app


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    from backend.app.integrations import transcript
    monkeypatch.setattr(transcript, 'local_whisper', lambda: None)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
        team = client.post('/api/teams', json={'name': '转写测试组'}).json()
        ip = client.post('/api/ips', json={'name': '对标IP', 'team_id': team['id']}).json()
        assert client.put('/api/settings', json={
            'collection': {'enabled': True, 'api_key': 'tikhub-test-key', 'daily_budget': 1},
            'transcription': {'base_url': 'https://asr.example/v1', 'model': 'whisper-1', 'api_key': 'asr-test-key'},
        }).is_success
        yield app, client, team, ip


def add_material(client, ip, **overrides):
    return client.post('/api/records/materials', json={
        'title': '作品标题', 'body': '描述不是逐字稿', 'ip_id': ip['id'], 'platform': '抖音',
        'platform_id': '7348888888888888888', 'source': 'https://www.douyin.com/video/7348888888888888888',
        **overrides,
    }).json()


def wav_body(seconds=0.1):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        wav.writeframes(b'\x00\x00' * int(seconds * 16_000))
    return buf.getvalue()


def test_material_report_requires_transcript_and_only_includes_related_data(setup):
    from backend.app.integrations.transcript import supported_identity, transcript_key

    app, client, team, ip = setup
    work = add_material(client, ip, title='当前作品', ip_id=None, likes=50)
    other = add_material(client, ip, title='另一个作品', ip_id=None, platform_id='7348888888888888889')
    url = f"/api/reports?material_id={work['id']}"
    assert client.get(url).status_code == 409
    owner = client.get('/api/auth/me').json()['id']
    with app.state.Session.begin() as db:
        row = db.get(Record, work['id'])
        db.add(Record(id=transcript_key(row.id, supported_identity(row.payload)), kind='material_transcript',
                      owner_id=owner, payload={'text': '已完成的旧转写。'}))
        db.add(Record(kind='leads', owner_id=owner, payload={'material_id': other['id'], 'contactable': True}))

    file = f"date,work_id,views,leads\n2026-12-05,{work['platform_id']},50,2\n2026-12-05,{other['platform_id']},99,3\n"
    reply = client.post('/api/metrics/import', data={'material_id': work['id'], 'platform': '抖音'},
                        files={'file': ('数据.csv', file.encode())})
    assert reply.is_success and reply.json()['added'] == 1 and len(reply.json()['errors']) == 1
    assert client.post('/api/metrics/import', data={'platform': '抖音'},
                       files={'file': ('数据.csv', file.encode())}).is_success
    report = client.get(url).json()
    assert report['material']['transcript'] == '已完成的旧转写。'
    assert report['works'] == 1 and report['views'] == 50
    assert [entry['material_id'] for entry in report['metrics']] == [work['id']]
    assert '人工登记或已标记线索 0 条' in report['sections'][3]['body']

    assert client.post('/api/users', json={'username': 'rep-member', 'name': '复盘队员', 'role': 'member',
                       'team_id': team['id'], 'password': 'Report-123456!'}).is_success
    member = TestClient(app)
    assert member.post('/api/auth/login', json={'username': 'rep-member', 'password': 'Report-123456!'}).is_success
    assert member.get(url).status_code == 403


def detail(url='https://v26-web.douyinvod.com/media.wav'):
    return httpx.Response(200, json={'code': 200, 'data': {'aweme_detail': {
        'video': {'play_addr_h264': {'url_list': [url]}},
    }}})


def test_long_video_uses_lower_bitrate_and_bounded_cloud_uploads(setup):
    app, client, _, ip = setup
    material = add_material(client, ip, duration=905.695)
    media, uploads = [], []

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return httpx.Response(200, json={'data': {'aweme_detail': {'video': {
                'play_addr': {'url_list': ['https://v26-web.douyinvod.com/original.wav']},
                'bit_rate': [
                    {'bit_rate': 800_000, 'play_addr': {'url_list': ['https://v26-web.douyinvod.com/high.wav']}},
                    {'bit_rate': 200_000, 'play_addr': {'url_list': ['https://v26-web.douyinvod.com/low.wav']}},
                ],
            }}}})
        if request.url.host == 'v26-web.douyinvod.com':
            media.append(request.url.path)
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body(905.695))
        assert request.url.host == 'asr.example'
        upload = request.read()
        sound_start = upload.index(b'RIFF')
        size = int.from_bytes(upload[sound_start + 4:sound_start + 8], 'little') + 8
        with wave.open(io.BytesIO(upload[sound_start:sound_start + size]), 'rb') as audio:
            uploads.append(audio.getnframes())
        return httpx.Response(200, json={'text': '第一段。' if len(uploads) == 1 else '第二段。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    response = client.post(f'/api/materials/{material["id"]}/transcript', json={})
    assert response.status_code == 200, response.text
    assert response.json()['text'] == '第一段。\n第二段。'
    assert media == ['/low.wav']
    assert uploads == [600 * 16_000, int(905.695 * 16_000) - 600 * 16_000]
    too_long = add_material(client, ip, platform_id='7348888888888888889', duration=1201)
    unsupported = client.post(f'/api/materials/{too_long["id"]}/transcript?background=true')
    assert unsupported.status_code == 422
    assert '20 分钟' in unsupported.json()['detail']


def test_oversize_platform_stream_tries_smaller_alternative(setup):
    app, client, _, ip = setup
    material = add_material(client, ip)
    attempted = []

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return httpx.Response(200, json={'data': {'aweme_detail': {'video': {'play_addr': {'url_list': [
                'https://v26-web.douyinvod.com/oversize.wav', 'https://v25-web.douyinvod.com/alternate.wav',
            ]}}}}})
        if request.url.host.endswith('.douyinvod.com'):
            attempted.append(request.url.path)
            if request.url.path == '/oversize.wav':
                return httpx.Response(200, headers={'Content-Type': 'audio/wav', 'Content-Length': '200000000'})
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        return httpx.Response(200, json={'text': '备用音轨。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    response = client.post(f'/api/materials/{material["id"]}/transcript', json={})
    assert response.status_code == 200, response.text
    assert attempted == ['/oversize.wav', '/alternate.wav']


def test_douyin_tries_original_stream_when_low_bitrate_has_no_decodable_audio(setup):
    app, client, _, ip = setup
    material = add_material(client, ip)
    seen = []

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            seen.append('detail')
            return httpx.Response(200, json={'data': {'aweme_detail': {'video': {
                'play_addr': {'url_list': ['https://v26.douyinvod.com/original.wav']},
                'bit_rate': [{
                    'bit_rate': 200_000, 'play_addr': {'url_list': [
                        'https://v26.douyinvod.com/low.wav',
                        'https://v27.douyinvod.com/low.wav',
                        'https://v28.douyinvod.com/low.wav',
                    ]},
                }],
            }}}})
        if request.url.host.endswith('.douyinvod.com'):
            seen.append(request.url.path)
            content = wav_body() if request.url.path == '/original.wav' else b'not playable'
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=content)
        return httpx.Response(200, json={'text': '已从备用音轨转写。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    response = client.post(f'/api/materials/{material["id"]}/transcript', json={})
    assert response.status_code == 200, response.text
    assert response.json()['text'] == '已从备用音轨转写。'
    assert seen == ['detail', '/low.wav', '/original.wav']


def test_uses_platform_media_and_asr_and_caches_without_rebilling(setup):
    app, client, _, ip = setup
    material = add_material(client, ip)
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            assert request.url.path == '/api/v1/douyin/web/fetch_one_video'
            assert request.url.params['aweme_id'] in (material['platform_id'], '7348888888888888889')
            assert request.headers['Authorization'] == 'Bearer tikhub-test-key'
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            assert 'Authorization' not in request.headers
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        assert request.url.path == '/v1/audio/transcriptions'
        assert request.headers['Authorization'] == 'Bearer asr-test-key'
        assert b'name="model"' in request.read() and b'whisper-1' in request.content and b'RIFF' in request.content
        # Other requests may take a write lock while the provider is responding.
        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            db.rollback()
        return httpx.Response(200, json={'text': '  这是真实的口播。  '})

    app.state.integration_transport = httpx.MockTransport(handler)
    url = f'/api/materials/{material["id"]}/transcript'
    r = client.post(url, json={})
    assert r.status_code == 200, r.text
    result = r.json()
    assert (result['text'], result['source'], result['cached']) == ('这是真实的口播。', 'speech_recognition', False)
    assert result['feishu']['status'] == 'skipped'
    assert client.post(url, json={}).json()['cached'] is True
    assert calls == ['api.tikhub.dev', 'v26-web.douyinvod.com', 'asr.example']
    admin_id = client.get('/api/auth/me').json()['id']
    with app.state.Session() as db:
        # Transcript media-link fallback uses its own independent ledger and never consumes collection search quota.
        assert db.get(Record, f'tikhub-budget-{business_today()}:{admin_id}') is None
        assert db.get(Record, f'tikhub-transcript-budget-{business_today()}:{admin_id}').payload['calls'] == 1
    distinct = add_material(client, ip, platform_id='7348888888888888889')
    assert client.post(f'/api/materials/{distinct["id"]}/transcript', json={}).status_code == 200


def test_public_tikhub_path_rejects_private_and_redirected_media(setup):
    app, client, _, ip = setup
    material = add_material(client, ip)
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return detail()
        if request.url.host == 'v26-web.douyinvod.com':
            return httpx.Response(302, headers={'Location': 'http://127.0.0.1/private'})
        pytest.fail('不安全地址不能被访问')

    app.state.integration_transport = httpx.MockTransport(handler)
    r = client.post(f'/api/materials/{material["id"]}/transcript', json={})
    assert r.status_code == 502
    assert calls == ['api.tikhub.dev', 'v26-web.douyinvod.com']
    assert '127.0.0.1' not in r.text


def test_xhs_video_uses_note_detail(setup):
    app, client, _, ip = setup
    material = add_material(client, ip, platform='小红书', platform_id='697c0eee000000000a03c308',
                            source='https://www.xiaohongshu.com/explore/697c0eee000000000a03c308', content_type='video')

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            assert request.url.path == '/api/v1/xiaohongshu/app_v2/get_video_note_detail'
            assert request.url.params['note_id'] == material['platform_id']
            return httpx.Response(200, json={'code': 200, 'data': {'data': [{
                'note_list': [{'note_id': material['platform_id'], 'type': 'video',
                               'video': {'media': {'stream': {'h264': [{'master_url': 'https://sns-video-bd.xhscdn.com/clip.wav'}]}}}}],
            }]}})
        if request.url.host.endswith('.xhscdn.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        return httpx.Response(200, json={'text': '小红书口播文本。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    result = client.post(f'/api/materials/{material["id"]}/transcript', json={})
    assert result.status_code == 200, result.text
    assert result.json()['text'] == '小红书口播文本。'


def test_protected_wechat_and_unconfigured_and_image_notes_have_no_paid_media_call(setup):
    app, client, _, ip = setup
    material = add_material(client, ip, platform='视频号', platform_id='14941130915890399732', source='')
    calls = []

    def handler(request):
        calls.append(request.url.host)
        assert request.url.path == '/api/v1/wechat_channels/v2/fetch_video_detail'
        assert json.loads(request.read()) == {'object_id': material['platform_id'], 'raw': False}
        return httpx.Response(200, json={'code': 200, 'data': {'media': {
            'full_url': 'https://finder.video.qq.com/clip.mp4', 'decode_key': 'kept-private',
        }}})

    app.state.integration_transport = httpx.MockTransport(handler)
    assert client.put('/api/settings', json={'transcription': {'api_key': None}}).is_success
    url = f'/api/materials/{material["id"]}/transcript'
    result = client.post(url, json={})
    assert result.status_code == 409 and '转写' in result.json()['detail']
    assert calls == []
    assert client.put('/api/settings', json={'transcription': {'api_key': 'asr-test-key'}}).is_success
    note = add_material(client, ip, platform='小红书', content_type='normal')
    assert client.post(f'/api/materials/{note["id"]}/transcript', json={}).status_code == 422
    assert calls == []
    result = client.post(url, json={})
    assert result.status_code == 422 and '加密' in result.json()['detail']
    assert 'kept-private' not in result.text and calls == ['api.tikhub.dev']


def test_member_cannot_transcribe_another_ip(setup):
    app, admin, team, ip = setup
    material = add_material(admin, ip)
    assert admin.post('/api/users', json={
        'username': 'transcript-member', 'name': '队员', 'password': 'example-password', 'role': 'member',
        'team_id': team['id'], 'ip_ids': [],
    }).is_success
    app.state.integration_transport = httpx.MockTransport(lambda _: pytest.fail('权限失败不能调用服务'))
    with TestClient(app) as member:
        url = f'/api/materials/{material["id"]}/transcript'
        assert member.post(url, json={}).status_code == 401
        assert member.post('/api/auth/login', json={'username': 'transcript-member', 'password': 'example-password'}).is_success
        assert member.post(url, json={}).status_code == 403


def test_local_asr_runs_without_remote_credentials(setup, monkeypatch):
    from backend.app.integrations import transcript
    app, client, _, ip = setup
    material = add_material(client, ip)
    assert client.put('/api/settings', json={'transcription': {'api_key': None}}).is_success
    monkeypatch.setattr(transcript, 'local_whisper', lambda: ('whisper', 'base.pt'))

    def recognize(spec, audio, folder, progress):
        assert spec == ('whisper', 'base.pt') and audio.is_file()
        progress(50)
        return '本机语音识别。'

    monkeypatch.setattr(transcript, 'transcribe_locally', recognize)

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        pytest.fail('已有本机转写，不应调用云端')

    app.state.integration_transport = httpx.MockTransport(handler)
    r = client.post(f'/api/materials/{material["id"]}/transcript', json={})
    assert r.status_code == 200, r.text
    assert r.json()['text'] == '本机语音识别。'


def test_falls_back_to_another_platform_cdn_from_same_provider_result(setup):
    app, client, _, ip = setup
    material = add_material(client, ip)
    seen = []

    def handler(request):
        seen.append(request.url.host)
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return httpx.Response(200, json={'code': 200, 'data': {'aweme_detail': {'video': {
                'play_addr_h264': {'url_list': ['https://v26-webf.douyinvod.com/stale.wav',
                                               'https://v26-web.douyinvod.com/fresh.wav']},
            }}}})
        if request.url.host == 'v26-webf.douyinvod.com':
            return httpx.Response(403)
        if request.url.host == 'v26-web.douyinvod.com':
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        return httpx.Response(200, json={'text': '成功读取备用播放源。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    r = client.post(f'/api/materials/{material["id"]}/transcript', json={})
    assert r.status_code == 200, r.text
    assert seen == ['api.tikhub.dev', 'v26-webf.douyinvod.com', 'v26-web.douyinvod.com', 'asr.example']


def test_same_video_concurrency_starts_only_one_tikhub_call(setup):
    app, client, _, ip = setup
    material = add_material(client, ip)
    provider_started, release_provider = Event(), Event()

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            provider_started.set()
            assert release_provider.wait(timeout=5)
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        return httpx.Response(200, json={'text': '只识别一次。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    url = f'/api/materials/{material["id"]}/transcript'
    with ThreadPoolExecutor(max_workers=1) as executor, TestClient(app, cookies=client.cookies) as second_client:
        first = executor.submit(client.post, url, json={})
        try:
            assert provider_started.wait(timeout=5)
            second = second_client.post(url, json={})
            assert second.status_code == 409 and '正在' in second.json()['detail']
        finally:
            release_provider.set()
        assert first.result(timeout=5).is_success
    admin_id = client.get('/api/auth/me').json()['id']
    with app.state.Session() as db:
        assert db.get(Record, f'tikhub-transcript-budget-{business_today()}:{admin_id}').payload['calls'] == 1


def test_search_queues_transcript_and_worker_reports_progress_and_syncs(setup, monkeypatch):
    from backend.app.integrations import feishu
    from backend.app.worker import run_once

    app, client, _, ip = setup
    assert client.put('/api/settings', json={'collection': {'daily_budget': 20}}).is_success
    work_id = '7348888888888888888'
    calls = []

    def sync(app_, material, text, *, before=None):
        if before:
            before()
        calls.append(('feishu', material.id, text))
        return {'status': 'synced', 'message': '飞书作品逐字稿已同步'}

    monkeypatch.setattr(feishu, 'sync_work_transcript', sync, raising=False)
    asr_started, release_asr = Event(), Event()

    def handler(request):
        if request.url.path.endswith('/fetch_general_search_v1'):
            return httpx.Response(200, json={'data': {'data': [{'aweme_info': {
                'aweme_id': work_id, 'desc': '测试搜索异步转写素材', 'video': {'duration': 5000},
            }}], 'has_more': 0}})
        if request.url.path.endswith('/fetch_video_comments'):
            return httpx.Response(200, json={'data': {'comments': [], 'has_more': 0}})
        if request.url.path.endswith('/fetch_one_video'):
            calls.append('detail')
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        assert request.url.host == 'asr.example'
        asr_started.set()
        assert release_asr.wait(5)
        return httpx.Response(200, json={'text': '搜索完成后后台识别并保存。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    run = client.post('/api/collection/search', json={
        'ip_id': ip['id'], 'keywords': '测试搜索', 'platforms': ['douyin'], 'pages': 1,
        'max_videos': 1, 'comment_pages': 1, 'enrich_authors': False,
    })
    assert run.is_success, run.text
    assert run_once(app)
    material, = client.get('/api/records/materials').json()
    url = f'/api/materials/{material["id"]}/transcript'
    assert client.get(url).json()['status'] == 'queued'
    assert material['transcript_status'] == 'queued'
    assert client.post(url + '?background=true', json={}).status_code == 202
    assert not calls
    with ThreadPoolExecutor(max_workers=1) as executor:
        work = executor.submit(run_once, app)
        try:
            assert asr_started.wait(5)
            progress = client.get(url).json()
            assert progress['status'] == 'running'
            assert 40 <= progress['progress'] < 100
        finally:
            release_asr.set()
        assert work.result(timeout=5)
    result = client.get(url).json()
    assert result['progress'] == 100 and result['status'] == 'completed'
    assert result['text'] == '搜索完成后后台识别并保存。'
    assert result['feishu']['status'] == 'synced'
    assert calls == ['detail', ('feishu', material['id'], result['text'])]
    assert client.post(url + '?background=true', json={}).json()['text'] == result['text']
    again = client.post('/api/collection/search', json={
        'ip_id': ip['id'], 'keywords': '另一关键词', 'platforms': ['douyin'], 'pages': 1,
        'max_videos': 1, 'comment_pages': 1, 'enrich_authors': False,
    })
    assert again.is_success
    assert run_once(app)
    assert not run_once(app)
    assert calls == ['detail', ('feishu', material['id'], result['text'])]


def test_feishu_retry_uses_saved_text_and_does_not_repeat_provider_calls(setup, monkeypatch):
    from backend.app.integrations import feishu, transcript
    app, client, _, ip = setup
    material = add_material(client, ip)
    url = f'/api/materials/{material["id"]}/transcript'
    results = iter(('failed', 'failed', 'failed', 'failed', 'synced'))
    submitted = []

    def sync(app_, material_, text, *, before=None):
        submitted.append((material_.id, text))
        return {'status': next(results), 'message': '同步状态'}

    monkeypatch.setattr(feishu, 'sync_work_transcript', sync)
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        return httpx.Response(200, json={'text': '已经保存的原文。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    clock = fake_retry_clock(transcript, monkeypatch)
    assert client.post(url, json={}).json()['feishu']['status'] == 'pending'
    assert not transcript.run_next_transcript(app)
    assert client.post(url + '/feishu', json={}).json()['status'] == 'pending'
    for delay in (5, 7.5, 10):
        clock[0] += delay - 0.25
        assert not transcript.run_next_transcript(app)
        clock[0] += 0.25
        assert transcript.run_next_transcript(app)
    assert client.get(url).json()['feishu']['status'] == 'failed'
    assert client.get(url).json()['text'] == '已经保存的原文。'
    clock[0] += 30
    assert not transcript.run_next_transcript(app)
    assert client.post(url + '/feishu', json={}).json()['status'] == 'synced'
    assert client.get(url).json()['feishu']['status'] == 'synced'
    assert calls == ['api.tikhub.dev', 'v26-web.douyinvod.com', 'asr.example']
    assert submitted == [(material['id'], '已经保存的原文。')] * 5


def fake_retry_clock(transcript, monkeypatch):
    from types import SimpleNamespace

    clock = [1000.0]
    delays = iter((5, 7.5, 10))

    def uniform(lower, upper):
        assert (lower, upper) == (5, 10)
        return next(delays)

    monkeypatch.setattr(transcript, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=transcript.time.monotonic))
    monkeypatch.setattr(transcript, 'uniform', uniform, raising=False)
    return clock


@pytest.mark.parametrize('success_on,attempts', [(3, 3), (None, 4)])
def test_transcript_retries_on_schedule_and_stops_at_success_or_limit(setup, monkeypatch, success_on, attempts):
    from backend.app.integrations import transcript

    app, client, _, ip = setup
    assert client.put('/api/settings', json={'collection': {'daily_budget': 1}}).is_success
    material = add_material(client, ip)
    url = f'/api/materials/{material["id"]}/transcript'
    clock = fake_retry_clock(transcript, monkeypatch)
    tikhub_calls = []
    asr_calls = []

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            tikhub_calls.append(clock[0])
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        asr_calls.append(clock[0])
        if len(asr_calls) == success_on:
            return httpx.Response(200, json={'text': '重试后识别成功。'})
        return httpx.Response(503)

    app.state.integration_transport = httpx.MockTransport(handler)
    assert client.post(url + '?background=true', json={}).status_code == 202
    assert transcript.run_next_transcript(app)
    assert client.get(url).json()['status'] == 'queued'
    assert client.post(url + '?background=true', json={}).status_code == 202
    restarted = create_app(app.state.data_dir)
    restarted.state.integration_transport = app.state.integration_transport
    for delay in (5, 7.5, 10)[:attempts - 1]:
        clock[0] += delay - 0.25
        assert not transcript.run_next_transcript(restarted)
        clock[0] += 0.25
        assert transcript.run_next_transcript(restarted)
    clock[0] += 30
    assert not transcript.run_next_transcript(restarted)
    result = client.get(url).json()
    assert result['status'] == ('completed' if success_on else 'failed')
    # Saved media_urls means TikHub detail is only called ONCE on the first attempt; retries reuse cached media URL!
    assert tikhub_calls == [1000]
    assert asr_calls == [1000, 1005, 1012.5, 1022.5][:attempts]
    # Collection search quota (daily_budget=1) stays completely untouched (0/1)
    assert client.get('/api/collection/status').json()['today_calls'] == 0


def test_worker_resumes_interrupted_feishu_write_from_saved_transcript(setup, monkeypatch):
    from backend.app.integrations import feishu, transcript
    from backend.app.worker import run_once

    app, client, _, ip = setup
    material = add_material(client, ip)
    with app.state.Session() as db:
        row = db.get(Record, material['id'])
        job = transcript.enqueue_transcript(db, row, row.owner_id)
        job.payload = {**job.payload, 'status': 'completed', 'progress': 100, 'text': '已识别的口播。',
                       'feishu': {'status': 'pending'}, 'sync_token': 'interrupted', 'sync_until': 0}
        db.commit()

    def sync(app_, material_, text, *, before=None):
        before()
        assert material_.id == material['id'] and text == '已识别的口播。'
        return {'status': 'synced'}

    monkeypatch.setattr(feishu, 'sync_work_transcript', sync)
    app.state.integration_transport = httpx.MockTransport(lambda _: pytest.fail('已识别文字只需继续回写'))
    assert run_once(app)
    assert client.get(f'/api/materials/{material["id"]}/transcript').json()['feishu']['status'] == 'synced'
    assert not run_once(app)


def test_stale_running_transcript_waits_and_retries_instead_of_immediate_failure(setup, monkeypatch):
    from backend.app.integrations import transcript

    app, client, _, ip = setup
    assert client.put('/api/settings', json={'collection': {'daily_budget': 10}}).is_success
    material = add_material(client, ip)
    clock = fake_retry_clock(transcript, monkeypatch)
    with app.state.Session() as db:
        row = db.get(Record, material['id'])
        job = transcript.enqueue_transcript(db, row, row.owner_id)
        job.payload = {
            **job.payload,
            'status': 'running',
            'progress': 35,
            'stage': '下载视频',
            'token': 'interrupted-token',
            'lease_until': clock[0] - 1,
            'retries': 0,
        }
        db.commit()

    # Before retry exhaustion, UI and status API must show queued waiting (not failed).
    listed = next(m for m in client.get('/api/records/materials').json() if m['id'] == material['id'])
    assert listed['transcript_status'] == 'queued'
    assert '等待自动重试' in listed['transcript_stage']
    assert 'transcript_error' not in listed

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        return httpx.Response(200, json={'text': '中断恢复后转写成功。'})

    app.state.integration_transport = httpx.MockTransport(handler)
    # First tick detects stale running job and re-queues it with retry_at delay (5s).
    assert not transcript.run_next_transcript(app)
    clock[0] += 5
    assert transcript.run_next_transcript(app)
    result = client.get(f'/api/materials/{material["id"]}/transcript').json()
    assert result['status'] == 'completed'
    assert result['text'] == '中断恢复后转写成功。'


def test_local_asr_busy_lock_retries_automatically_without_immediate_failure(setup, monkeypatch):
    from backend.app.integrations import transcript

    app, client, _, ip = setup
    assert client.put('/api/settings', json={'collection': {'daily_budget': 10}}).is_success
    material = add_material(client, ip)
    clock = fake_retry_clock(transcript, monkeypatch)
    monkeypatch.setattr(transcript, 'local_whisper', lambda: ('whisper', 'base.pt'))
    calls = 0

    def fake_local(spec, audio, folder, progress):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise transcript.RetryableTranscriptError('本机正在转写另一条视频，等待自动重试')
        return '等待后本机转写成功。'

    monkeypatch.setattr(transcript, 'transcribe_locally', fake_local)

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        pytest.fail('忙锁重试不应直接回退云端')

    app.state.integration_transport = httpx.MockTransport(handler)
    url = f'/api/materials/{material["id"]}/transcript'
    assert client.post(url + '?background=true', json={}).status_code == 202
    assert transcript.run_next_transcript(app)
    status = client.get(url).json()
    assert status['status'] == 'queued' and status['retries'] == 1 and 'error' not in status
    clock[0] += 5
    assert transcript.run_next_transcript(app)
    done = client.get(url).json()
    assert done['status'] == 'completed' and done['text'] == '等待后本机转写成功。'


def test_transcript_visible_to_all_roles_and_ai_proofreading_fixes_spoken_typos(setup, monkeypatch):
    from backend.app.integrations import transcript

    app, admin, team, ip = setup
    raw_asr = '找到最适合自己的货客方式然后持续的生根分享客户的头发案例分享客户的米培分享你的职业官和日常去世'
    corrected = '找到最适合自己的获客方式，然后持续地深耕，分享客户的投保案例、分享客户的理赔、分享你的职业观和日常趣事。'

    # 1. When LLM model is disabled/unconfigured, returns raw text unchanged
    assert transcript.polish_asr_transcript(app, raw_asr, title='保险获客七条路') == raw_asr

    # 2. Enable LLM model and verify spoken homophone typo proofreading works cleanly
    assert admin.put('/api/settings', json={
        'model': {'base_url': 'https://llm.example/v1', 'model': 'test-llm', 'api_key': 'secret-key', 'enabled': True},
    }).status_code == 200

    monkeypatch.setattr(
        'backend.app.credits.post_chat_completions',
        lambda *args, **kwargs: httpx.Response(200, json={'choices': [{'message': {'content': corrected}}]}),
    )
    assert transcript.polish_asr_transcript(app, raw_asr, title='保险获客七条路') == corrected

    # 3. Safety guard: if LLM tries to over-summarize (< 72% length), preserves original raw text
    monkeypatch.setattr(
        'backend.app.credits.post_chat_completions',
        lambda *args, **kwargs: httpx.Response(200, json={'choices': [{'message': {'content': '分享理赔获客。'}}]}),
    )
    assert transcript.polish_asr_transcript(app, raw_asr, title='保险获客七条路') == raw_asr

    # 4. Fault tolerance: if LLM fails with HTTP 500 during automatic transcription, falls back to raw text
    monkeypatch.setattr(
        'backend.app.credits.post_chat_completions',
        lambda *args, **kwargs: httpx.Response(500, text='server error'),
    )
    assert transcript.polish_asr_transcript(app, raw_asr, title='保险获客七条路') == raw_asr

    # 5. Restore working LLM proofreading and verify non-admin users receive full proofread transcript
    monkeypatch.setattr(
        'backend.app.credits.post_chat_completions',
        lambda *args, **kwargs: httpx.Response(200, json={'choices': [{'message': {'content': corrected}}]}),
    )

    assert admin.post('/api/users', json={
        'username': 'tl-view',
        'name': '查看逐字稿团队长',
        'role': 'leader',
        'team_id': team['id'],
        'ip_ids': [ip['id']],
        'password': 'Leader-123456!',
    }).status_code == 200
    leader = TestClient(app)
    assert leader.post('/api/auth/login', json={'username': 'tl-view', 'password': 'Leader-123456!'}).is_success

    material = add_material(leader, ip, title='保险获客七条路')

    def handler(request):
        if request.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return detail()
        if request.url.host.endswith('.douyinvod.com'):
            return httpx.Response(200, headers={'Content-Type': 'audio/wav'}, content=wav_body())
        if request.url.host == 'asr.example':
            return httpx.Response(200, json={'text': raw_asr})
        raise AssertionError(request.url)

    app.state.integration_transport = httpx.MockTransport(handler)
    t_url = f'/api/materials/{material["id"]}/transcript'

    # Synchronous POST by non-admin runs AI typo proofreading and returns full corrected text
    res = leader.post(t_url, json={})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body['status'] == 'completed'
    assert body['has_text'] is True
    assert body['proofread'] is True
    assert body['proofread_changed'] is True
    assert body['text'] == corrected
    assert 'feishu' in body

    # GET by non-admin also returns full text & proofread status
    st_leader = leader.get(t_url).json()
    assert st_leader['status'] == 'completed'
    assert st_leader['text'] == corrected
    assert st_leader['proofread'] is True
    assert st_leader['model_proofread_available'] is True

    # Non-admin previewing context & latest-job sees full reference transcript
    preview_res = leader.post(f'/api/materials/{material["id"]}/writing/context', json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': '',
    })
    assert preview_res.status_code == 200, preview_res.text
    assert corrected in preview_res.json().get('prompt', '')

    submit_res = leader.post(f'/api/materials/{material["id"]}/writing', json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': '',
        'request_id': 'req-non-admin-open-transcript',
    })
    assert submit_res.status_code == 200, submit_res.text
    latest = leader.get(f'/api/materials/{material["id"]}/writing/latest-job').json()
    assert latest['active_job']['reference_preview'] == corrected

    # 6. On-demand proofreading endpoints fix manually pasted spoken copy & upgrade legacy cached transcripts
    manual_fix = leader.post('/api/transcripts/proofread', json={
        'text': raw_asr,
        'title': '保险获客七条路',
    })
    assert manual_fix.status_code == 200, manual_fix.text
    assert manual_fix.json()['ok'] is True
    assert manual_fix.json()['changed'] is True
    assert manual_fix.json()['text'] == corrected

    mat_fix = leader.post(f'{t_url}/proofread', json={'text': raw_asr, 'manual': True, 'persist': True})
    assert mat_fix.status_code == 200, mat_fix.text
    assert mat_fix.json()['text'] == corrected


def test_discovery_marks_author_is_own_and_reports_allow_manual_and_own_materials(setup):
    _app, admin, _team, ip = setup

    own_author = admin.post('/api/records/authors', json={
        'title': '我的保险账号', 'ip_id': ip['id'], 'platform': '抖音', 'is_own': True,
    }).json()
    other_author = admin.post('/api/records/authors', json={
        'title': '外部对标博主', 'ip_id': ip['id'], 'platform': '抖音', 'is_own': False,
    }).json()

    own_mat = add_material(admin, ip, title='自有账号作品', author_id=own_author['id'], platform_id='own-work-1')
    other_mat = add_material(admin, ip, title='外部博主作品', author_id=other_author['id'], platform_id='other-work-1')
    manual_mat = admin.post('/api/records/materials', json={
        'title': '手工添加素材', 'body': '手工正文内容', 'ip_id': ip['id'], 'platform': '抖音', 'source_type': 'manual',
    }).json()

    rows = {r['id']: r for r in admin.get('/api/records/materials').json()}
    assert rows[own_mat['id']]['author_is_own'] is True
    assert rows[other_mat['id']]['author_is_own'] is False
    assert rows[manual_mat['id']]['is_manual'] is True

    # Manual material and own-account material can open reports without voice transcription
    rep_manual = admin.get(f'/api/reports?material_id={manual_mat["id"]}')
    assert rep_manual.status_code == 200, rep_manual.text
    assert rep_manual.json()['material']['transcript'] == '手工正文内容'

    rep_own = admin.get(f'/api/reports?material_id={own_mat["id"]}')
    assert rep_own.status_code == 200, rep_own.text

    # Third-party untranscribed material still requires transcript
    rep_other = admin.get(f'/api/reports?material_id={other_mat["id"]}')
    assert rep_other.status_code == 409


def test_sensitive_words_excludes_child_term_and_dashboard_onboarding(setup):
    from backend.app.integrations.feishu_sensitive_words import matches_in

    _app, client, _, _ip = setup
    words = [
        {'word': '孩子', 'replacement': '学生', 'note': '同上'},
        {'word': '100%理赔', 'replacement': '按条款理赔', 'note': '违规承诺'},
    ]
    hits = matches_in({'title': '给孩子买保险指南', 'body': '孩子保障方案不承诺100%理赔。'}, words)
    assert [m['word'] for m in hits] == ['100%理赔']

    dash = client.get('/api/dashboard')
    assert dash.status_code == 200
    ob = dash.json().get('onboarding')
    assert isinstance(ob, dict)
    assert set(ob.keys()) >= {'has_boss_manual', 'materials_count', 'drafts_count', 'approved_drafts', 'media_or_publish_count'}
