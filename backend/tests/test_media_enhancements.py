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

        # Non-admin (leader) CANNOT modify admin bindings, but DOES inherit them in pixel/config and enqueue
        assert leader.get('/api/settings/framevideo/person').status_code == 403
        cfg = leader.get('/api/assets/pixel/config').json()
        assert cfg['enabled'] is True
        assert cfg['using_system_media'] is True
        assert cfg['minimax_available'] is True
        assert cfg['minimax_voice_name'] == '系统克隆音色'
        assert cfg['personal_avatar'] == {'id': 'C-sys-admin', 'name': '管理员系统形象'}

        # Leader creates, approves, and enqueues digital human video using admin's bound avatar & audio
        draft = leader.post('/api/drafts', json={
            'ip_id': ip['id'], 'skill': 'original-video-writer',
            'title': '非管理员用系统音视频', 'body': '这是一条测试短视频文案，验证非管理员使用系统级音视频。',
        }).json()
        approved = leader.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']}).json()
        queued = leader.post('/api/assets/pixel', data={
            'draft_id': approved['id'], 'version': str(approved['version']),
            'scheme': 'framevideo', 'variant': 'presenter', 'voice': 'minimax',
            'use_saved_reference': 'true', 'framevideo_self': 'true',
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

        # SSRF protection rejects private IP
        bad = admin.post('/api/assets/web-images/tietu-child-1/attach', json={
            'version': 1,
            'items': [{'image_url': 'http://127.0.0.1/secret.png', 'title': 'bad'}],
        })
        assert bad.status_code == 422
