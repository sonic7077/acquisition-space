from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.integrations import platforms
from backend.app.integrations.author_profile import (
    fetch_author_profile,
    parse_xhs_profile,
    sanitize_masked_xhs_authors,
)
from backend.app.main import create_app


def _boot_app(tmp_path):
    app = create_app(tmp_path / 'data')
    admin = TestClient(app)
    assert admin.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
    team = admin.post('/api/teams', json={'name': '保险获客组'}).json()
    ip = admin.post('/api/ips', json={'name': '家庭保障IP', 'team_id': team['id']}).json()
    assert admin.post(
        '/api/users',
        json={
            'username': 'leader1',
            'name': '李团队长',
            'role': 'leader',
            'team_id': team['id'],
            'ip_ids': [ip['id']],
            'password': 'Leader-123456!',
        },
    ).is_success
    leader = TestClient(app)
    assert leader.post('/api/auth/login', json={'username': 'leader1', 'password': 'Leader-123456!'}).is_success
    return app, admin, leader, team, ip


def test_xhs_masked_followers_10_plus_and_cover_duration_extraction(tmp_path):
    # 1. Xiaohongshu web_v3 masked '10+' / '100+' must NOT become exact followers=10
    masked = parse_xhs_profile(
        {
            'code': 200,
            'data': {
                'basic_info': {'nickname': '你算哪个大西瓜', 'desc': '理赔分享'},
                'interactions': [
                    {'type': 'follows', 'name': '关注', 'count': '10+'},
                    {'type': 'fans', 'name': '粉丝', 'count': '10+'},
                ],
            },
        },
        fallback_user_id='5a0801544eacab71b904659e',
    )
    assert masked is not None
    assert masked['followers'] is None
    assert '10+' in (masked.get('followers_unavailable_reason') or '')

    # '1万+' still parses as valid >= 10,000 floor
    ten_k = parse_xhs_profile(
        {
            'code': 200,
            'data': {
                'basic_info': {'nickname': '大V博主'},
                'interactions': [{'type': 'fans', 'name': '粉丝', 'count': '1.5万+'}],
            },
        },
        fallback_user_id='5a0801544eacab71b904659f',
    )
    assert ten_k is not None
    assert ten_k['followers'] == 15000

    # 2. fetch_author_profile falls back from web_v3 ('10+') to app_v2 (exact '2360')
    called_endpoints = []

    def fake_request(endpoint: str, **params):
        called_endpoints.append(endpoint)
        if endpoint.endswith('web_v3/fetch_user_info'):
            return {
                'code': 200,
                'data': {
                    'basic_info': {'nickname': '路遥'},
                    'interactions': [{'type': 'fans', 'count': '10+'}],
                },
            }
        if endpoint.endswith('app_v2/get_user_info'):
            return {
                'code': 200,
                'data': {'user_id': params['user_id'], 'nickname': '路遥', 'fans': '2360'},
            }
        raise AssertionError(endpoint)

    enriched = fetch_author_profile(
        fake_request,
        {'platform': '小红书', 'platform_id': '5a0801544eacab71b904659e'},
        allow_fallback=True,
    )
    assert enriched['followers'] == 2360
    assert len(called_endpoints) == 2

    # 3. Cover extraction prioritizes HTTPS webp/jpg over signed format/heif & reads image_list
    note = {
        'note_id': '67500112233445566778899a',
        'display_title': '重疾涨的太厉害了！！！',
        'type': 'video',
        'cover': {
            'url_default': 'https://sns-note-i2.xhscdn.com/notes_pre_post/abc?imageView2/2/w/576/format/heif/q/58&sign=xyz',
            'info_list': [
                {'image_scene': 'WB_DFT', 'url': 'http://sns-webpic-qc.xhscdn.com/20261226/abc!nd_dft_wlteh_webp_3'},
            ],
        },
        'video_info_v2': {
            'media': {
                'video': {
                    'capa': {'duration': 78},
                },
            },
        },
        'user': {'user_id': '5a0801544eacab71b904659e', 'nickname': '路遥', 'fans': '10+'},
        'interact_info': {'liked_count': 492, 'comment_count': 430},
    }
    mat, auth = platforms.normalize(lambda *a, **k: {}, 'xiaohongshu', note)
    assert mat is not None and auth is not None
    assert auth['followers'] is None
    assert mat['duration'] == 78
    assert mat['content_type'] == 'video'
    assert mat['cover'] == 'https://sns-webpic-qc.xhscdn.com/20261226/abc!nd_dft_wlteh_webp_3'

    # 4. Startup sanitizer cleans poisoned XHS followers=10 records & cover proxy serves SVG fallback
    app, admin, _leader, _team, ip = _boot_app(tmp_path)
    with app.state.Session() as db:
        poisoned = Record(
            kind='authors',
            ip_id=ip['id'],
            owner_id='admin',
            payload={
                'platform': '小红书',
                'platform_id': '5a0801544eacab71b904659e',
                'title': '赐予人',
                'followers': 10,
                'source_type': 'tikhub',
            },
        )
        db.add(poisoned)
        db.flush()
        pid = poisoned.id
        touched = sanitize_masked_xhs_authors(db)
        db.commit()
        assert ip['id'] in touched

    authors_list = admin.get('/api/records/authors').raise_for_status().json()
    cleaned_author = next(a for a in authors_list if a['id'] == pid)
    assert cleaned_author['followers'] is None

    mat_rec = admin.post(
        '/api/records/materials',
        json={
            'title': '过了35岁就不要随便买重疾险了',
            'body': '条款避坑解析',
            'platform': '小红书',
            'ip_id': ip['id'],
        },
    ).raise_for_status().json()
    cov_resp = admin.get(f"/api/materials/{mat_rec['id']}/cover")
    assert cov_resp.status_code == 200
    assert 'image/svg+xml' in cov_resp.headers.get('content-type', '')
    assert '小红书' in cov_resp.text


def test_customer_corrections_tracking_and_admin_notifications(tmp_path):
    app, admin, leader, _team, ip = _boot_app(tmp_path)

    # 1. Onboarding first-time flag defaults to False, becomes True after marking seen
    me_before = leader.get('/api/auth/me').raise_for_status().json()
    assert me_before['onboarding_seen'] is False
    assert leader.post('/api/auth/onboarding-seen', json={}).raise_for_status().json()['onboarding_seen'] is True
    assert leader.get('/api/auth/me').raise_for_status().json()['onboarding_seen'] is True

    # 2. Full 12-question Boss Manual reference is always returned by default with industry `?` guides
    ref = leader.get('/api/writers/reference').raise_for_status().json()
    assert len(ref['questions']) == 12
    assert ref['visible_indices'] == list(range(12))
    guides = leader.post('/api/writers/question-guides', json={'industry': '保险经纪人'}).raise_for_status().json()
    assert len(guides['guides']) == 12
    assert all(g.get('example') for g in guides['guides'][:10])

    # 3. Leader modifies a default-skill-generated draft -> triggers customer correction + admin notification
    draft = leader.post(
        '/api/drafts',
        json={
            'ip_id': ip['id'],
            'skill': 'viral-rewrite-writer',
            'title': '爸妈有糖尿病只能买防癌险吗',
            'cover': '糖尿病投保指南',
            'body': '第一版默认写手生成的口播正文内容。',
            'publish_copy': '默认发布简述',
        },
    ).raise_for_status().json()

    edited = leader.patch(
        f"/api/drafts/{draft['id']}",
        json={
            'version': draft['version'],
            'skill': 'viral-rewrite-writer',
            'title': '爸妈有糖尿病，能买也要看清保什么',
            'cover': '糖尿病买医疗险3步自查',
            'body': '客户结合实战案例深度改写后的口播正文内容，增加了核保三步自查清单。',
            'publish_copy': '默认发布简述',
        },
    ).raise_for_status().json()
    assert edited['version'] == draft['version'] + 1

    # Non-admin cannot access /api/ops/customer-corrections and does NOT see admin correction notifications
    assert leader.get('/api/ops/customer-corrections').status_code == 403
    leader_notifs = leader.get('/api/notifications').raise_for_status().json()
    assert not any(it.get('category') == 'customer_correction' for it in leader_notifs['items'])

    # Admin sees the customer correction in both /api/ops/customer-corrections and /api/notifications
    corr_res = admin.get('/api/ops/customer-corrections').raise_for_status().json()
    assert corr_res['unread_count'] >= 1
    assert corr_res['total'] >= 1
    entry = corr_res['items'][0]
    assert entry['user_name'] == '李团队长'
    assert entry['module'] == 'draft_edit'
    assert entry['skill_name'] == '复刻口播写手'
    assert entry['read'] is False
    changed_fields = {c['field'] for c in entry['changes']}
    assert {'稿件标题', '封面文案', '稿件正文'}.issubset(changed_fields)

    admin_notifs = admin.get('/api/notifications').raise_for_status().json()
    assert admin_notifs['unread_corrections']['count'] >= 1
    corr_notif = next((it for it in admin_notifs['items'] if it.get('category') == 'customer_correction'), None)
    assert corr_notif is not None
    assert corr_notif['page'] == 'ops-corrections'
    assert corr_notif['read'] is False
    assert '李团队长' in corr_notif['title']

    # Marking read clears unread badge in both endpoints
    admin.post('/api/ops/customer-corrections/read', json={'ids': [entry['id']]}).raise_for_status()
    after_corr = admin.get('/api/ops/customer-corrections').raise_for_status().json()
    assert after_corr['unread_count'] == 0
    after_notifs = admin.get('/api/notifications').raise_for_status().json()
    assert after_notifs['unread_corrections']['count'] == 0


def test_xhs_image_note_xsec_token_images_and_source_preview(tmp_path):
    """Verify XHS normalization preserves xsec_token & full carousel images, and `/source-preview`
    returns full text, proxied image gallery URLs, and safe search fallback URL without 404."""
    from backend.app.db import Record
    from backend.app.integrations import platforms

    raw_note = {
        'id': '6aa12223000000002a0079db',
        'xsec_token': 'ABcDeFg12345_token',
        'note_card': {
            'note_id': '6aa12223000000002a0079db',
            'display_title': '好医保少儿长期医疗',
            'desc': '孩子一岁多住院花了4500，医保报了1800多，剩余百万医疗全部报销。',
            'type': 'normal',
            'images_list': [
                {'url_size_large': 'https://sns-na-i2.xhscdn.com/notes_pre_post/img1.webp'},
                {'url_default': 'http://sns-webpic-qc.xhscdn.com/20261229/img2!nd_dft_wlteh_webp_3'},
            ],
            'user': {'user_id': 'u123', 'nickname': 'yy', 'fans': '16'},
            'interact_info': {'liked_count': 182, 'comment_count': 242},
        },
    }
    mat, _ = platforms.normalize(lambda *a, **k: {}, 'xiaohongshu', raw_note)
    assert mat is not None
    assert mat['xsec_token'] == 'ABcDeFg12345_token'
    assert 'xsec_token=ABcDeFg12345_token' in mat['source']
    assert len(mat['images']) == 2
    assert mat['images'][1].startswith('https://')

    # Verify `/api/materials/{id}/source-preview` returns in-app full text + proxied images + search URL
    app = create_app(tmp_path / 'xhs_preview_data')
    with app.state.Session.begin() as db:
        db.add(Record(id='ip-xhs-1', kind='ips', owner_id='admin', payload={'name': 'IP', 'status': 'active'}))
        db.add(Record(
            id='mat-xhs-img-1',
            kind='materials',
            ip_id='ip-xhs-1',
            owner_id='admin',
            payload={
                **mat,
                'status': 'pending_rewrite',
                '_xhs_detail_fetched': True,
            },
        ))
    with TestClient(app) as admin:
        assert admin.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
        res = admin.get('/api/materials/mat-xhs-img-1/source-preview')
        assert res.status_code == 200, res.text
        body = res.json()
        assert body['title'] == '好医保少儿长期医疗'
        assert '住院花了4500' in body['body']
        assert body['has_xsec_token'] is True
        assert body['images'] == [
            '/api/materials/mat-xhs-img-1/cover?idx=0',
            '/api/materials/mat-xhs-img-1/cover?idx=1',
        ]
        assert body['xhs_search_url'].startswith('https://www.xiaohongshu.com/search_result?keyword=')
