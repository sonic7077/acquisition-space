"""Tests for multi-media AI cover generation (公众号 / 图文贴 / 朋友圈) and ratio-specific outputs."""
from __future__ import annotations

import base64
from io import BytesIO

import httpx
from PIL import Image
import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app


def _make_b64_png(size: tuple[int, int], color: tuple[int, int, int]) -> str:
    buf = BytesIO()
    Image.new('RGB', size, color).save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


@pytest.fixture()
def env(tmp_path):
    app = create_app(tmp_path)
    app.state.ai_cover_sync = True
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    team = c.post('/api/teams', json={'name': '多平台封面测试组'}).json()
    ip = c.post('/api/ips', json={'name': '多平台IP', 'team_id': team['id']}).json()
    assert c.put('/api/settings', json={
        'image_generation': {
            'base_url': 'https://images.example.com/v1',
            'model': 'mock-cover-v1',
            'api_key': 'mock-image-key',
            'enabled': True,
        },
    }).status_code == 200

    png_wide = _make_b64_png((1536, 1024), (24, 62, 118))
    png_square = _make_b64_png((1024, 1024), (36, 98, 72))
    png_tall = _make_b64_png((1024, 1536), (118, 42, 34))

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode('utf-8')
        if '"1024x1536"' in body:
            b64 = png_tall
        elif '"1024x1024"' in body:
            b64 = png_square
        else:
            b64 = png_wide
        return httpx.Response(200, json={'data': [{'b64_json': b64}]})

    app.state.ai_cover_transport = httpx.MockTransport(handler)
    return app, c, ip


def _create_approved_draft(c: TestClient, ip_id: str, skill: str, title: str):
    d = c.post('/api/drafts', json={
        'ip_id': ip_id,
        'title': title,
        'body': f'{title}：这是用于验证不同媒体比例封面的已审正文内容。',
        'skill': skill,
        'fact_status': 'none',
    }).json()
    return d


def test_wechat_ai_cover_generates_235_1_and_1_1_and_16_9_and_attaches_roles(env):
    _app, c, ip = env
    draft = _create_approved_draft(c, ip['id'], 'gzh-writer', '0到6岁宝宝保险满月1岁3岁查什么')
    gen = c.post(f"/api/assets/ai-covers/{draft['id']}/generate", json={
        'version': draft['version'],
        'media_type': 'wechat',
        'ratios': ['wechat_banner', 'square', 'wide'],
        'cover_title': '0到6岁宝宝保险指南',
    })
    assert gen.status_code == 202, gen.text
    job = gen.json()['job']
    assert job['status'] == 'ready'
    assert [(p['ratio'], p['ratio_text'], p['dimensions']) for p in job['previews']] == [
        ('wechat_banner', '2.35:1', [900, 383]),
        ('square', '1:1', [900, 900]),
        ('wide', '16:9', [1280, 720]),
    ]

    # Verify each preview PNG matches exact dimensions
    for ratio, expected in [('wechat_banner', (900, 383)), ('square', (900, 900)), ('wide', (1280, 720))]:
        resp = c.get(f"/api/assets/ai-covers/{job['id']}/preview/{ratio}")
        assert resp.status_code == 200
        with Image.open(BytesIO(resp.content)) as im:
            assert im.size == expected

    # Attach all 3 -> wechat_banner becomes cover, square becomes cover2, wide becomes image
    att = c.post(f"/api/assets/ai-covers/{job['id']}/attach", json={
        'ratios': ['square', 'wechat_banner', 'wide'],
        'target_role': 'auto',
    })
    assert att.status_code == 200, att.text
    assert [(a['type'], a['ratio']) for a in att.json()['assets']] == [
        ('cover', '2.35:1'),
        ('cover2', '1:1'),
        ('image', '16:9'),
    ]


def test_tietu_and_moments_ai_covers_attach_as_cover_and_gallery_images(env):
    _app, c, ip = env
    # 图文贴: 3:4 portrait + 1:1 square -> 1st is cover, 2nd is image
    tietu = _create_approved_draft(c, ip['id'], 'tietu-writer', '宝宝医疗险避坑要点')
    gen_tt = c.post(f"/api/assets/ai-covers/{tietu['id']}/generate", json={
        'version': tietu['version'],
        'media_type': 'tietu',
        'ratios': ['portrait', 'square'],
    })
    assert gen_tt.status_code == 202, gen_tt.text
    job_tt = gen_tt.json()['job']
    att_tt = c.post(f"/api/assets/ai-covers/{job_tt['id']}/attach", json={
        'ratios': ['portrait', 'square'],
        'target_role': 'auto',
    })
    assert att_tt.status_code == 200, att_tt.text
    assert [(a['type'], a['ratio']) for a in att_tt.json()['assets']] == [
        ('cover', '3:4'),
        ('image', '1:1'),
    ]

    # 朋友圈: 1:1 square single attached explicitly as image
    moments = _create_approved_draft(c, ip['id'], 'moments-writer', '宝宝保险几岁换重点')
    gen_mm = c.post(f"/api/assets/ai-covers/{moments['id']}/generate", json={
        'version': moments['version'],
        'media_type': 'moments',
        'ratios': ['square'],
    })
    assert gen_mm.status_code == 202, gen_mm.text
    job_mm = gen_mm.json()['job']
    att_mm = c.post(f"/api/assets/ai-covers/{job_mm['id']}/attach", json={
        'ratios': ['square'],
        'target_role': 'image',
    })
    assert att_mm.status_code == 200, att_mm.text
    assert [(a['type'], a['ratio']) for a in att_mm.json()['assets']] == [('image', '1:1')]
