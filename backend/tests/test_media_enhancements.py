"""Tests for teleprompter/progress, non-admin system media sharing, WeChat AI images, and 图文贴 web image search."""
from __future__ import annotations

import base64
from io import BytesIO
import json

from fastapi.testclient import TestClient
import httpx
from PIL import Image

from backend.app import pixel_media
from backend.app.db import Record
from backend.app.integrations import chanjing, web_images
from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str):
    res = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert res.status_code == 200, res.text
    return res.json()


def _png_bytes(width: int = 1536, height: int = 1024, color=(40, 120, 210)) -> bytes:
    buf = BytesIO()
    Image.new('RGB', (width, height), color).save(buf, format='PNG')
    return buf.getvalue()


def test_non_admin_inherits_admin_system_audio_and_digital_human(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'transition_runtime_ready', lambda: True)
    monkeypatch.setattr(chanjing.ChanjingClient, '_call', lambda self, method, path, **kw: (
        {'id': 'C-sys-admin', 'name': '管理员系统形象', 'status': 2, 'is_open': 1, 'width': 1080, 'height': 1920}, {}
    ))

    with TestClient(app) as admin, TestClient(app) as leader:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '音视频组'}).json()
        ip = admin.post('/api/ips', json={'name': '音视频IP', 'team_id': team['id']}).json()
        admin.post('/api/users', json={
            'username': 'av_leader', 'name': '张伟', 'password': 'LeaderPassword123!',
            'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        })
        _login(leader, 'av_leader', 'LeaderPassword123!')

        # Admin configures system-level audio + digital human + personal avatar
        assert admin.put('/api/settings', json={
            'pixel_media': {'enabled': True},
            'framevideo': {'enabled': True, 'app_id': 'sys-app', 'secret_key': 'sys-secret'},
            'minimax_tts': {'enabled': True, 'api_key': 'sk-sys-audio', 'voice_id': 'sys_voice_1', 'voice_name': '系统克隆音色'},
        }).is_success
        bind = admin.put('/api/settings/framevideo/person', json={'person_id': 'C-sys-admin', 'confirmed': True})
        assert bind.status_code == 200, bind.text

        # Non-admin (leader) CANNOT modify admin bindings and does NOT inherit admin's personal cloned voice
        # (cloned voices are strictly isolated per user), while still inheriting system audio service & avatar
        assert leader.get('/api/settings/framevideo/person').status_code == 403
        cfg = leader.get('/api/assets/pixel/config').json()
        assert cfg['enabled'] is True
        assert cfg['using_system_media'] is True
        assert cfg['minimax_available'] is True
        assert cfg['minimax_voice_configured'] is False
        assert cfg['minimax_voice_name'] == ''
        assert cfg['personal_avatar'] == {'id': 'C-sys-admin', 'name': '管理员系统形象'}

        # Leader creates, approves, and enqueues digital human video using system default voice & bound avatar
        draft = leader.post('/api/drafts', json={
            'ip_id': ip['id'], 'skill': 'original-video-writer',
            'title': '非管理员用系统音视频', 'body': '这是一条测试短视频文案，验证非管理员使用系统级音视频。',
        }).json()
        approved = leader.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']}).json()
        # Using saved cloned voice before configuring own voice is blocked (no sharing of admin's voice)
        blocked = leader.post('/api/assets/pixel', data={
            'draft_id': approved['id'], 'version': str(approved['version']),
            'scheme': 'framevideo', 'variant': 'presenter', 'voice': 'minimax',
            'use_saved_reference': 'true', 'framevideo_self': 'true',
        })
        assert blocked.status_code == 409
        queued = leader.post('/api/assets/pixel', data={
            'draft_id': approved['id'], 'version': str(approved['version']),
            'scheme': 'framevideo', 'variant': 'presenter', 'voice': 'male',
            'framevideo_self': 'true',
        })
        assert queued.status_code == 202, queued.text
        assert queued.json()['framevideo_self'] is True


def test_wechat_ai_images_generate_exact_ratios_and_attach(tmp_path):
    app = create_app(tmp_path)
    app.state.wechat_image_sync = True
    png_b64 = base64.b64encode(_png_bytes(1536, 1024)).decode('ascii')

    def mock_image_api(request: httpx.Request):
        assert request.url.path.endswith('/images/generations')
        return httpx.Response(200, json={'data': [{'b64_json': png_b64}]})

    app.state.wechat_image_transport = httpx.MockTransport(mock_image_api)

    with TestClient(app) as admin, TestClient(app) as leader:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '公众号组'}).json()
        ip = admin.post('/api/ips', json={'name': '公众号IP', 'team_id': team['id']}).json()
        admin.post('/api/users', json={
            'username': 'wx_leader', 'name': '张伟', 'password': 'LeaderPassword123!',
            'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        })
        assert admin.put('/api/settings', json={
            'image_generation': {
                'enabled': True, 'base_url': 'https://images.example.com/v1',
                'model': 'gpt-image-1', 'api_key': 'sk-img-test',
            },
        }).is_success
        _login(leader, 'wx_leader', 'LeaderPassword123!')

        # Leader creates a gzh-writer derivative draft
        parent = leader.post('/api/drafts', json={
            'ip_id': ip['id'], 'skill': 'original-video-writer',
            'title': '为什么发视频没咨询', 'body': '第一段讲获客痛点。\n\n第二段讲信任建立。\n\n第三段讲行动理由。',
        }).json()
        leader.post(f"/api/drafts/{parent['id']}/approve", json={'version': parent['version']})
        with app.state.Session() as db:
            gzh_draft = Record(
                id='gzh-child-1', kind='drafts', ip_id=ip['id'], owner_id=leader.get('/api/auth/me').json()['id'],
                payload={
                    'title': '视频没人咨询，缺的是让人找你的理由',
                    'body': '第一部分：为什么只做科普没人私信。\n\n第二部分：如何用真实案例建立信任。\n\n第三部分：给出清晰的咨询入口。',
                    'skill': 'gzh-writer', 'version': 1, 'approved_version': 1, 'status': 'approved',
                    'parent_draft_id': parent['id'], 'parent_version': 1, 'publish_derivative': True,
                },
            )
            db.add(gzh_draft)
            db.commit()

        cfg = leader.get('/api/assets/media-ai/config').json()
        assert cfg['image_generation_enabled'] is True
        assert cfg['wechat_cover_spec']['ratio'] == '2.35:1'
        assert cfg['wechat_cover_spec']['dimensions'] == [900, 383]

        gen = leader.post('/api/assets/wechat-images/gzh-child-1/generate', json={
            'version': 1, 'include_cover': True, 'body_count': 2, 'body_ratio': '16:9',
        })
        assert gen.status_code == 202, gen.text
        job = gen.json()['job']
        assert job['status'] == 'completed' and job['progress'] == 100
        assert len(job['assets']) == 3
        assert job['assets'][0]['type'] == 'cover'
        assert job['assets'][0]['ratio'] == '2.35:1'
        assert job['assets'][0]['dimensions'] == [900, 383]
        assert job['assets'][1]['type'] == 'image' and job['assets'][1]['dimensions'] == [1280, 720]

        # Verify actual saved PNG dimensions via preview endpoint
        cover_resp = leader.get(job['assets'][0]['preview_url'])
        assert cover_resp.status_code == 200
        with Image.open(BytesIO(cover_resp.content)) as im:
            assert im.size == (900, 383)
        body_resp = leader.get(job['assets'][1]['preview_url'])
        assert body_resp.status_code == 200
        with Image.open(BytesIO(body_resp.content)) as im:
            assert im.size == (1280, 720)

        # Pending content now sees gzh child media as complete
        pending = leader.get('/api/assets/pending-content').json()
        child = next(c for p in pending for c in p['children'] if c['id'] == 'gzh-child-1')
        assert child['media_status'] == 'complete'


def test_tietu_web_image_search_and_attach_with_derivative_progress(tmp_path):
    app = create_app(tmp_path)
    sample_jpg = BytesIO()
    Image.new('RGB', (800, 600), (220, 140, 80)).save(sample_jpg, format='JPEG')
    jpg_bytes = sample_jpg.getvalue()

    def mock_web(request: httpx.Request):
        if request.url.host == 'api.openverse.org':
            return httpx.Response(200, json={
                'results': [
                    {
                        'id': 'ov1', 'title': 'Insurance Consultation Desk',
                        'url': 'https://cdn.example.org/photo1.jpg',
                        'thumbnail': 'https://cdn.example.org/thumb1.jpg',
                        'foreign_landing_url': 'https://example.org/photo1',
                        'width': 1200, 'height': 800, 'license': 'cc0', 'creator': 'Studio',
                    },
                ],
            })
        if request.url.host == 'cn.bing.com':
            html_doc = (
                '<a m="{&quot;murl&quot;:&quot;https://cdn.example.org/photo2.jpg&quot;,'
                '&quot;turl&quot;:&quot;https://cdn.example.org/thumb2.jpg&quot;,'
                '&quot;purl&quot;:&quot;https://example.org/page2&quot;,'
                '&quot;t&quot;:&quot;家庭保障咨询场景&quot;,&quot;w&quot;:1080,&quot;h&quot;:720}"></a>'
                '<a m="{&quot;murl&quot;:&quot;https://img.vcg.com/watermarked.jpg&quot;,'
                '&quot;t&quot;:&quot;水印图应过滤&quot;}"></a>'
            )
            return httpx.Response(200, text=html_doc)
        if request.url.host == 'cdn.example.org':
            return httpx.Response(200, content=jpg_bytes, headers={'content-type': 'image/jpeg'})
        return httpx.Response(404)

    app.state.web_image_transport = httpx.MockTransport(mock_web)

    with TestClient(app) as admin:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '图文组'}).json()
        ip = admin.post('/api/ips', json={'name': '图文IP', 'team_id': team['id']}).json()
        parent = admin.post('/api/drafts', json={
            'ip_id': ip['id'], 'skill': 'original-video-writer',
            'title': '图文贴主稿', 'body': '家庭保险规划怎么避坑，先看责任再看免责。',
        }).json()
        admin.post(f"/api/drafts/{parent['id']}/approve", json={'version': parent['version']})

        with app.state.Session() as db:
            uid_admin = admin.get('/api/auth/me').json()['id']
            db.add(Record(
                id='tietu-child-1', kind='drafts', ip_id=ip['id'], owner_id=uid_admin,
                payload={
                    'title': '家庭保险避坑图文清单',
                    'body': '第一张：家庭保障别买错。\n\n第二张：顾问一对一咨询沟通。',
                    'extras': '搜图词：家庭保障 温暖',
                    'skill': 'tietu-writer', 'version': 1, 'approved_version': 1, 'status': 'approved',
                    'parent_draft_id': parent['id'], 'parent_version': 1, 'publish_derivative': True,
                },
            ))
            db.add(Record(
                id='job-progress-1', kind='jobs', ip_id=ip['id'], owner_id=uid_admin,
                payload={
                    'context': {
                        'skill': 'moments-writer', 'parent_draft_id': parent['id'],
                        'parent_version': 1, 'publish_derivative': True,
                    },
                    'status': 'running', 'progress': 42, 'stage': '正在组织上下文并调用模型',
                },
            ))
            db.commit()

        # Derivative job exposes progress & stage
        pending = admin.get('/api/assets/pending-content').json()
        p_row = next(p for p in pending if p['id'] == parent['id'])
        assert p_row['jobs'][0]['progress'] == 42
        assert '调用模型' in p_row['jobs'][0]['stage']

        # Match web images & ensure watermark domain (vcg.com) is filtered out
        matched = admin.post('/api/assets/web-images/tietu-child-1/match', json={'auto': True}).json()
        assert matched['queries']
        urls = [c['image_url'] for c in matched['candidates']]
        assert 'https://cdn.example.org/photo1.jpg' in urls
        assert 'https://cdn.example.org/photo2.jpg' in urls
        assert not any('vcg.com' in u for u in urls)

        # Attach selected web image to tietu draft
        attached = admin.post('/api/assets/web-images/tietu-child-1/attach', json={
            'version': 1,
            'items': [{
                'image_url': 'https://cdn.example.org/photo2.jpg',
                'title': '家庭保障咨询场景',
                'source_name': '联网搜图',
            }],
        })
        assert attached.status_code == 200, attached.text
        assert len(attached.json()['assets']) == 1
        assert attached.json()['assets'][0]['dimensions'] == [800, 600]

        # Moments draft also supports web image match & attach and marks media_status complete
        with app.state.Session() as db:
            db.add(Record(
                id='moments-child-1', kind='drafts', ip_id=ip['id'], owner_id=uid_admin,
                payload={
                    'title': '为什么客户愿意找你聊保险',
                    'body': '今天和一对年轻夫妻聊完家庭保单整理，把保障顺序理顺后对方安心很多。',
                    'skill': 'moments-writer', 'version': 1, 'approved_version': 1, 'status': 'approved',
                    'parent_draft_id': parent['id'], 'parent_version': 1, 'publish_derivative': True,
                },
            ))
            db.commit()
        m_match = admin.post('/api/assets/web-images/moments-child-1/match', json={'auto': True})
        assert m_match.status_code == 200 and m_match.json()['candidates']
        m_attach = admin.post('/api/assets/web-images/moments-child-1/attach', json={
            'version': 1,
            'items': [{
                'image_url': 'https://cdn.example.org/photo1.jpg',
                'title': '朋友圈家庭沟通配图',
                'source_name': '联网搜图',
            }],
        })
        assert m_attach.status_code == 200, m_attach.text
        pending_after = admin.get('/api/assets/pending-content').json()
        p_after = next(p for p in pending_after if p['id'] == parent['id'])
        m_row = next(c for c in p_after['children'] if c['id'] == 'moments-child-1')
        assert m_row['media_status'] == 'complete'

        # SSRF protection rejects private IP
        bad = admin.post('/api/assets/web-images/tietu-child-1/attach', json={
            'version': 1,
            'items': [{'image_url': 'http://127.0.0.1/secret.png', 'title': 'bad'}],
        })
        assert bad.status_code == 422


def test_headless_server_pyav_and_builtin_framevideo_for_non_admin(tmp_path, monkeypatch):
    """Simulate headless Linux server: no ffmpeg/ffprobe, no FrameVideo CLI, stale env paths."""
    import wave
    import numpy as np
    from scripts import chanjing_transition, framevideo_compositor, pixel_video, pyav_media
    from backend.app.integrations import minimax_tts, transcript

    # Block external ffmpeg, ffprobe, and FrameVideo CLI + inject stale env vars
    monkeypatch.setattr(pyav_media, 'ffmpeg_bin', lambda: None)
    monkeypatch.setattr(pyav_media, 'ffprobe_bin', lambda: None)
    monkeypatch.setattr(transcript, 'ffmpeg_executable', lambda: None)
    monkeypatch.setattr(pixel_media, 'ffmpeg_executable', lambda: None)
    monkeypatch.setattr(minimax_tts, 'ffmpeg_executable', lambda: None)
    monkeypatch.setenv('FRAMEVIDEO_RUNTIME_DIR', str(tmp_path / 'no-framevideo-cli'))
    monkeypatch.setenv('ACQUISITION_PIXEL_SKILL', str(tmp_path / 'missing-skill-dir'))
    monkeypatch.setenv('ACQUISITION_PIXEL_PYTHON', str(tmp_path / 'missing-python-bin'))

    # 1. Readiness checks must fall back cleanly to bundled pixkit + sys.executable + PyAV + builtin compositor
    assert pixel_media.audio_ready() is True
    assert pixel_media.render_ready() is True
    assert pixel_media.transition_runtime_ready() is True
    assert pixel_media.framevideo_runtime_ready() is True
    assert framevideo_compositor.compositor_status()['mode'] == 'builtin'

    # 2. Non-admin config & enqueue succeed without ffmpeg or FrameVideo CLI
    app = create_app(data_dir=tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '无FFmpeg组'}).json()
        ip = admin.post('/api/ips', json={'name': '测试IP', 'team_id': team['id']}).json()
        admin.post('/api/users', json={
            'username': 'headless_leader', 'password': 'Password123!',
            'name': '张伟测试', 'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        })
        assert admin.put('/api/settings', json={
            'pixel_media': {'enabled': True},
            'framevideo': {'enabled': True, 'app_id': 'cj-app-1', 'secret_key': 'cj-sec-1'},
            'minimax_tts': {'enabled': True, 'api_key': 'sk-api-headless-key', 'voice_id': 'SystemVoice01', 'voice_name': '系统音色'},
        }).status_code == 200
        with app.state.Session() as db:
            uid_admin = admin.get('/api/auth/me').json()['id']
            db.add(Record(
                id=f'chanjing-person:{uid_admin}', kind='chanjing_person', owner_id=uid_admin,
                payload={'id': 'person-sys', 'name': '系统数字人', 'app_id': 'cj-app-1'},
            ))
            db.commit()

    with TestClient(app) as leader:
        _login(leader, 'headless_leader', 'Password123!')
        cfg = leader.get('/api/assets/pixel/config').json()
        assert cfg['enabled'] is True
        assert cfg['unavailable_reasons'] == []
        assert cfg['using_system_media'] is True
        assert cfg['framevideo_runtime_ready'] is True
        assert cfg['diagnostics']['frame_runtime_mode'] == 'builtin'
        assert cfg['personal_avatar'] == {'id': 'person-sys', 'name': '系统数字人'}
        pixel_scheme = next(s for s in cfg['schemes'] if s['id'] == 'pixel')
        fv_scheme = next(s for s in cfg['schemes'] if s['id'] == 'framevideo')
        assert all(v['available'] for v in pixel_scheme['variants'])
        assert fv_scheme['variants'][0]['available'] is True

        draft = leader.post('/api/drafts', json={
            'ip_id': ip['id'], 'skill': 'original-video-writer',
            'title': '无FFmpeg环境验证', 'body': '这是一条验证无系统FFmpeg时非管理员依然可提交视频生成的口播稿件。',
        }).json()
        leader.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']})
        sub_pixel = leader.post('/api/assets/pixel', data={
            'draft_id': draft['id'], 'version': str(draft['version']),
            'scheme': 'pixel', 'variant': 'arcade', 'voice': 'male',
        })
        assert sub_pixel.status_code == 202, sub_pixel.text

    # 3. Real PyAV-only audio decode & WAV conversion (no ffmpeg)
    sr = 24000
    t = np.linspace(0, 1.2, int(sr * 1.2), endpoint=False)
    pcm_in = (np.sin(2 * np.pi * 440 * t) * 12000).astype(np.int16)
    wav_24k = tmp_path / 'sample24k.wav'
    with wave.open(str(wav_24k), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm_in.tobytes())
    decoded_pcm = minimax_tts._decode_audio_to_pcm(wav_24k.read_bytes(), input_format='wav')
    assert len(decoded_pcm) > 10000
    wav_16k = tmp_path / 'sample16k.wav'
    transcript.audio_file(wav_24k, wav_16k)
    with wave.open(str(wav_16k), 'rb') as wf:
        assert wf.getframerate() == 16000 and wf.getnchannels() == 1 and wf.getnframes() > 16000

    # 4. Real PyAV-only pixel video render + verify_render (no ffmpeg/ffprobe)
    pix_dir = tmp_path / 'pix_job'
    pix_dir.mkdir()
    (pix_dir / 'narration.wav').write_bytes(wav_24k.read_bytes())
    (pix_dir / 'captions.json').write_text(
        json.dumps([[0.0, 0.6, '无FFmpeg纯PyAV像素渲染'], [0.6, 1.2, '三种风格清晰呈现']], ensure_ascii=False),
        encoding='utf-8',
    )
    manifest = pix_dir / 'job.json'
    manifest.write_text(json.dumps({
        'title': '无FFmpeg像素验证',
        'body': '无FFmpeg纯PyAV像素渲染。三种风格清晰呈现。',
        'scheme': 'pixel', 'variant': 'arcade', 'external_covers': False,
    }, ensure_ascii=False), encoding='utf-8')
    import scripts.pixkit as pixkit_mod
    monkeypatch.setattr(pixkit_mod, 'find_ffmpeg', lambda: None)
    # Also force pixel_video's dynamically loaded pixkit to see no ffmpeg via env/which
    monkeypatch.setattr('shutil.which', lambda _name: None)
    import imageio_ffmpeg
    monkeypatch.setattr(imageio_ffmpeg, 'get_ffmpeg_exe', lambda: (_ for _ in ()).throw(RuntimeError('disabled')))
    pixel_video.render(manifest, pixel_media.skill_dir())
    assert (pix_dir / 'video.mp4').stat().st_size > 10000
    assert (pix_dir / 'cover-portrait.png').is_file()
    assert (pix_dir / 'cover-landscape.png').is_file()

    # 5. Real builtin digital human compositor render (no FrameVideo CLI / Chrome / ffmpeg / ffprobe)
    fv_dir = tmp_path / 'fv_job'
    fv_dir.mkdir()
    (fv_dir / 'narration.wav').write_bytes(wav_16k.read_bytes())
    (fv_dir / 'captions.json').write_text(
        json.dumps([[0.0, 0.6, '数字人内置合成测试'], [0.6, 1.2, '无需浏览器与外部工具']], ensure_ascii=False),
        encoding='utf-8',
    )
    (fv_dir / 'job.json').write_text(json.dumps({
        'title': '数字人内置合成验证', 'body': '数字人内置合成测试。', 'aspect_ratio': '9:16',
        'prompt': '', 'external_covers': False,
    }, ensure_ascii=False), encoding='utf-8')
    # Build synthetic presenter-source.mp4 using PyAV
    presenter_frames = [
        np.full((320, 180, 3), (40 + i * 5, 100, 180), dtype=np.uint8)
        for i in range(30)
    ]
    pyav_media.encode_video_pyav(presenter_frames, 180, 320, 24, fv_dir / 'presenter-source.mp4')
    res = framevideo_compositor.render(fv_dir)
    assert res['mode'] == 'builtin'
    assert (fv_dir / 'video.mp4').stat().st_size > 10000
    assert (fv_dir / 'cover-portrait.png').is_file()
    assert (fv_dir / 'cover-landscape.png').is_file()

    # 6. Real PyAV-only digital human transition compose (no ffmpeg/ffprobe)
    tr_dir = tmp_path / 'tr_job'
    tr_dir.mkdir()
    (tr_dir / 'explainer-source.mp4').write_bytes((pix_dir / 'video.mp4').read_bytes())
    (tr_dir / 'presenter-source.mp4').write_bytes((fv_dir / 'presenter-source.mp4').read_bytes())
    (tr_dir / 'narration.wav').write_bytes(wav_16k.read_bytes())
    chanjing_transition.compose(tr_dir, 0.4, '#151e2a')
    assert (tr_dir / 'video.mp4').stat().st_size > 10000


def test_manual_upload_ai_cover_generate_preview_and_selective_attach(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.ai_cover_sync = True

    def mock_img(request):
        body = json.loads(request.content)
        w, h = map(int, body['size'].split('x'))
        raw = BytesIO()
        Image.new('RGB', (w, h), '#1e3a8a').save(raw, format='PNG')
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(raw.getvalue()).decode()}]})

    app.state.ai_cover_transport = httpx.MockTransport(mock_img)

    with TestClient(app) as admin, TestClient(app) as leader:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '封面组'}).json()
        ip = admin.post('/api/ips', json={'name': '封面IP', 'team_id': team['id']}).json()
        admin.post('/api/users', json={
            'username': 'cover_leader', 'password': 'Password123!',
            'name': '张伟封面', 'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        })
        assert admin.put('/api/settings', json={
            'image_generation': {
                'enabled': True, 'base_url': 'https://images.example/v1',
                'model': 'gpt-image-1', 'api_key': 'sk-cover-key',
            },
        }).status_code == 200

        _login(leader, 'cover_leader', 'Password123!')
        draft = leader.post('/api/drafts', json={
            'ip_id': ip['id'], 'skill': 'original-video-writer',
            'title': '视频没人咨询，缺的是理由',
            'body': '不少做保险的朋友发了几十条视频没人咨询，真正缺的是让客户找你的理由。',
        }).json()
        leader.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']})

        # 1. Generate both 3:4 & 4:3 previews with custom title
        gen = leader.post(f"/api/assets/ai-covers/{draft['id']}/generate", json={
            'version': draft['version'],
            'ratios': ['portrait', 'landscape'],
            'cover_title': '为什么发视频没人咨询',
        })
        assert gen.status_code == 202, gen.text
        job = gen.json()['job']
        assert job['status'] == 'ready'
        assert job['progress'] == 100
        assert len(job['previews']) == 2
        assert [p['dimensions'] for p in job['previews']] == [[900, 1200], [1200, 900]]

        # 2. Preview images are accessible & exact dimensions
        p_resp = leader.get(job['previews'][0]['preview_url'])
        assert p_resp.status_code == 200
        with Image.open(BytesIO(p_resp.content)) as im:
            assert im.size == (900, 1200)
        l_resp = leader.get(job['previews'][1]['preview_url'])
        assert l_resp.status_code == 200
        with Image.open(BytesIO(l_resp.content)) as im:
            assert im.size == (1200, 900)

        # 3. User selectively attaches only landscape as cover2
        att1 = leader.post(f"/api/assets/ai-covers/{job['id']}/attach", json={
            'ratios': ['landscape'], 'target_role': 'cover2',
        })
        assert att1.status_code == 200, att1.text
        assert len(att1.json()['assets']) == 1
        assert att1.json()['assets'][0]['type'] == 'cover2'
        assert att1.json()['assets'][0]['ratio'] == '4:3'

        # 4. User attaches both as cover + cover2
        att2 = leader.post(f"/api/assets/ai-covers/{job['id']}/attach", json={
            'ratios': ['portrait', 'landscape'], 'target_role': 'auto',
        })
        assert att2.status_code == 200, att2.text
        assert [(a['type'], a['ratio']) for a in att2.json()['assets']] == [('cover', '3:4'), ('cover2', '4:3')]


def test_builtin_lanshu_auto_demos_and_metaphor_query_fix(tmp_path, monkeypatch):
    """Verify headless Lanshu 12-style rendering, on-demand Demo streaming, and web image metaphor mapping."""
    import wave
    import numpy as np
    from scripts import lanshu_runtime, lanshu_video, pyav_media
    from backend.app.integrations import web_images

    # 1. Metaphor query fix: "工具人" in an insurance post should map to business/insurance visuals, not literal hardware
    queries = web_images.extract_queries(
        '保险视频没人咨询，缺的是理由',
        '不少做保险的朋友一直在当工具人，只讲产品参数没人找你咨询。',
        extras='搜图词：工具人 螺丝钉',
    )
    assert queries and not any('螺丝' in q['query'] for q in queries)

    # 2. Simulate headless Linux (no HyperFrames, no ffmpeg/ffprobe, auto demos ON)
    monkeypatch.setattr(lanshu_runtime, 'runtime_ready', lambda: False)
    monkeypatch.delenv('ACQUISITION_LANSHU_RUNTIME', raising=False)
    monkeypatch.setattr(pyav_media, 'ffmpeg_bin', lambda: None)
    monkeypatch.setattr(pyav_media, 'ffprobe_bin', lambda: None)
    monkeypatch.setenv('ACQUISITION_AUTO_DEMOS', '1')

    assert pixel_media.lanshu_runtime_ready() is True

    # Real 1920x1080 built-in Lanshu render + cover + verify_render
    lwork = tmp_path / 'lanshu_job'
    lwork.mkdir()
    sr = 24000
    t = np.linspace(0, 1.2, int(sr * 1.2), endpoint=False)
    pcm = (np.sin(2 * np.pi * 440 * t) * 10000).astype(np.int16)
    with wave.open(str(lwork / 'narration.wav'), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    (lwork / 'captions.json').write_text(
        json.dumps([[0.0, 0.6, '蓝书内置渲染测试'], [0.6, 1.2, '十二种风格全部可用']], ensure_ascii=False),
        encoding='utf-8',
    )
    manifest = lwork / 'job.json'
    manifest.write_text(json.dumps({
        'title': '蓝书风格服务端测试',
        'body': '蓝书内置渲染测试。十二种风格全部可用。',
        'scheme': 'lanshu', 'variant': 'chalkboard', 'external_covers': False, 'prompt': '',
    }, ensure_ascii=False), encoding='utf-8')
    from scripts.video_story import prepare_storyboard
    from scripts.video_validation import verify_render
    sb = prepare_storyboard(lwork, json.loads(manifest.read_text(encoding='utf-8')))
    lanshu_video.render_builtin_lanshu(lwork, json.loads(manifest.read_text(encoding='utf-8')), sb)
    lanshu_video.render_covers(lwork, '蓝书风格服务端测试', sb)
    info = verify_render(lwork, 'lanshu', sb['duration'] + lanshu_runtime.OUTRO_TAIL_SECONDS, covers=True)
    assert (info['width'], info['height'], info['fps']) == (1920, 1080, 30)

    # 3. Auto-demo URL exposure and on-demand streaming for both pixel and lanshu
    app = create_app(data_dir=tmp_path / 'demo_data')
    with TestClient(app) as admin:
        _login(admin, 'admin', 'admin')
        assert admin.put('/api/settings', json={
            'pixel_media': {'enabled': True},
            'minimax_tts': {'enabled': True, 'api_key': 'sk-demo-key'},
        }).status_code == 200
        cfg = admin.get('/api/assets/pixel/config').json()
        schemes = {s['id']: s['variants'] for s in cfg['schemes']}
        assert len(schemes['lanshu']) == 10
        assert all(v['available'] and v.get('demo_url') for v in schemes['lanshu'])
        assert all(v['available'] and v.get('demo_url') for v in schemes['pixel'])

        demo_resp = admin.get('/api/assets/pixel/demos/lanshu/editorial', headers={'Range': 'bytes=0-1023'})
        assert demo_resp.status_code in (200, 206)
        assert demo_resp.headers['content-type'] == 'video/mp4'
        assert len(demo_resp.content) > 512


def test_social_cards_for_wechat_tietu_and_moments_with_non_admin_and_security(tmp_path):
    """Verify clean-room pure-Python social card & WeChat cover-pair generation, security, and attach."""
    app = create_app(tmp_path)
    app.state.social_card_sync = True

    with TestClient(app) as admin, TestClient(app) as leader:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '卡片排版组'}).json()
        ip = admin.post('/api/ips', json={'name': '卡片IP', 'team_id': team['id']}).json()
        admin.post('/api/users', json={
            'username': 'card_leader', 'name': '李顾问', 'password': 'LeaderPassword123!',
            'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        })
        _login(leader, 'card_leader', 'LeaderPassword123!')

        # 1. Presets accessible by non-admin
        presets = leader.get('/api/assets/cards/presets')
        assert presets.status_code == 200
        pdata = presets.json()
        assert {s['id'] for s in pdata['styles']} == {'editorial', 'grid'}
        assert len(pdata['palettes']) == 6

        # Create approved parent + 3 derivative drafts (gzh, tietu, moments)
        parent = leader.post('/api/drafts', json={
            'ip_id': ip['id'], 'skill': 'original-video-writer',
            'title': '为什么发视频没咨询',
            'body': '第一段讲顾问发科普视频没人私信的痛点。\n\n第二段讲怎么用真实场景建立信任。\n\n第三段讲结尾给客户留一个自然沟通的理由。',
        }).json()
        approve_res = leader.post(f"/api/drafts/{parent['id']}/approve", json={'version': parent['version']})
        assert approve_res.status_code == 200, approve_res.text
        uid_leader = leader.get('/api/auth/me').json()['id']
        rich_body = (
            '很多顾问天天发科普视频，点赞不少，但几乎没人私信。问题不是你拍得不够多，而是你一直在当工具人。\n\n'
            '误区对比：不要只讲产品条款和晦涩参数，而是要把客户真实纠结的场景说透。\n\n'
            '核心数据：连续坚持 30 天做真实案例拆解，精准咨询率提升 3 倍。\n\n'
            '实操步骤：\n1、先讲客户顾虑；\n2、再用清单对比；\n3、最后给低门槛沟通理由。'
        )
        with app.state.Session() as db:
            for cid, skill in [
                ('sc-gzh-1', 'gzh-writer'),
                ('sc-tietu-1', 'tietu-writer'),
                ('sc-moments-1', 'moments-writer'),
            ]:
                db.add(Record(
                    id=cid, kind='drafts', ip_id=ip['id'], owner_id=uid_leader,
                    payload={
                        'title': '视频没人咨询，缺的是让人找你的理由',
                        'body': rich_body,
                        'skill': skill, 'version': 1, 'approved_version': 1, 'status': 'approved',
                        'parent_draft_id': parent['id'], 'parent_version': 1, 'publish_derivative': True,
                    },
                ))
            db.commit()

        # 2. WeChat full: 2.35:1 main + 1:1 square short title + 2x 16:9 info cards
        st_gzh = leader.get('/api/assets/cards/sc-gzh-1/status', params={'version': 1}).json()
        assert st_gzh['default_short_title'] == '视频没人咨询'
        gen_wx = leader.post('/api/assets/cards/sc-gzh-1/generate', json={
            'version': 1, 'mode': 'wechat_full', 'style': 'grid', 'palette': 'cobalt_clean',
            'info_count': 2, 'info_ratio': '16:9', 'short_title': '没人咨询？',
        })
        assert gen_wx.status_code == 202, gen_wx.text
        wx_job = gen_wx.json()['job']
        assert wx_job['status'] == 'ready' and wx_job['progress'] == 100
        assert len(wx_job['previews']) == 4
        assert [(p['role'], p['ratio'], p['dimensions']) for p in wx_job['previews'][:2]] == [
            ('cover', '2.35:1', [1800, 766]),
            ('cover2', '1:1', [1080, 1080]),
        ]
        assert wx_job['previews'][2]['dimensions'] == [1600, 900]

        # Preview PNG verification & path traversal block
        for pv, exp_size in [(wx_job['previews'][0], (1800, 766)), (wx_job['previews'][1], (1080, 1080))]:
            resp = leader.get(pv['preview_url'])
            assert resp.status_code == 200
            with Image.open(BytesIO(resp.content)) as im:
                assert im.size == exp_size
        assert leader.get(f"/api/assets/cards/{wx_job['id']}/preview/unknown.png").status_code == 404
        assert leader.get(f"/api/assets/cards/{wx_job['id']}/preview/..%2Fsecret.png").status_code == 404

        # Attach cover pair only -> gzh-writer media_status becomes complete with source_type='social_card'
        att_wx = leader.post(f"/api/assets/cards/{wx_job['id']}/attach", json={
            'filenames': ['wechat-cover-2.35x1.png', 'wechat-cover-1x1.png'],
        })
        assert att_wx.status_code == 200, att_wx.text
        assert [a['type'] for a in att_wx.json()['assets']] == ['cover', 'cover2']
        pending_after_wx = leader.get('/api/assets/pending-content').json()
        gzh_child = next(c for p in pending_after_wx for c in p['children'] if c['id'] == 'sc-gzh-1')
        assert gzh_child['media_status'] == 'complete'

        # 3. 图文贴 carousel with embedded existing photo (1080x1440 x 5)
        up = leader.post(
            '/api/assets',
            data={'draft_id': 'sc-tietu-1', 'draft_version': '1', 'media_role': 'image'},
            files={'file': ('real-photo.png', _png_bytes(800, 600, (120, 160, 200)), 'image/png')},
        )
        assert up.status_code in (200, 201), up.text
        st_tt = leader.get('/api/assets/cards/sc-tietu-1/status', params={'version': 1}).json()
        assert st_tt['has_existing_photo'] is True

        gen_tt = leader.post('/api/assets/cards/sc-tietu-1/generate', json={
            'version': 1, 'mode': 'carousel', 'style': 'editorial', 'palette': 'bone_vermilion',
            'page_count': 5, 'use_existing_photo': True,
        })
        assert gen_tt.status_code == 202, gen_tt.text
        tt_job = gen_tt.json()['job']
        assert len(tt_job['previews']) == 5
        assert all(p['dimensions'] == [1080, 1440] and p['role'] == 'image' for p in tt_job['previews'])
        chosen = [p['filename'] for p in tt_job['previews'][:3]]
        att_tt = leader.post(f"/api/assets/cards/{tt_job['id']}/attach", json={'filenames': chosen})
        assert att_tt.status_code == 200, att_tt.text
        assert len(att_tt.json()['assets']) == 3

        # 4. 朋友圈 single dark card
        gen_mm = leader.post('/api/assets/cards/sc-moments-1/generate', json={
            'version': 1, 'mode': 'moments_card', 'style': 'grid', 'palette': 'midnight_gold',
        })
        assert gen_mm.status_code == 202, gen_mm.text
        mm_job = gen_mm.json()['job']
        assert len(mm_job['previews']) == 1 and mm_job['previews'][0]['dimensions'] == [1080, 1440]
        att_mm = leader.post(f"/api/assets/cards/{mm_job['id']}/attach", json={
            'filenames': [mm_job['previews'][0]['filename']],
        })
        assert att_mm.status_code == 200, att_mm.text
        all_assets = leader.get('/api/assets').json()
        card_assets = [a for a in all_assets if a.get('source_type') == 'social_card']
        assert len(card_assets) == 6




