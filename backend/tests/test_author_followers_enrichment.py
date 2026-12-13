import json
import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.integrations.collection import run_collection_job
from backend.app.main import create_app


@pytest.fixture()
def env(tmp_path):
    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
    team = client.post('/api/teams', json={'name': '博主粉丝测试组'}).json()
    ip = client.post('/api/ips', json={'name': '财商IP', 'team_id': team['id']}).json()
    client.put('/api/settings', json={'collection': {'enabled': True, 'api_key': 'test-tikhub-key', 'daily_budget': 100}})
    return app, client, team, ip


def test_douyin_profile_falls_back_to_sec_uid_when_uid_returns_zero_or_error(env):
    app, client, _, ip = env
    calls = []

    def handler(req: httpx.Request):
        path = req.url.path
        calls.append((path, dict(req.url.params)))
        if path.endswith('fetch_general_search_v1'):
            return httpx.Response(200, json={'code': 200, 'data': {
                'data': [{
                    'aweme_info': {
                        'aweme_id': 'dy-work-1',
                        'desc': '轻创业实操经验分享',
                        'create_time': 1770000000,
                        'author': {
                            'uid': '1008611',
                            'sec_uid': 'MS4wLjABAAAA_fallback_sec_uid_001',
                            'nickname': '蜗牛学长',
                            'follower_count': 0,
                        },
                        'video': {'duration': 45000},
                        'statistics': {'digg_count': 1200, 'comment_count': 45},
                    }
                }],
                'has_more': 0,
            }})
        if path.endswith('fetch_user_profile_by_uid'):
            # Simulate Douyin web UID endpoint returning masked 0 followers
            return httpx.Response(200, json={'code': 200, 'data': {
                'user': {'uid': '1008611', 'nickname': '蜗牛学长', 'follower_count': 0},
            }})
        if path.endswith('/douyin/web/handler_user_profile'):
            assert req.url.params.get('sec_user_id') == 'MS4wLjABAAAA_fallback_sec_uid_001'
            return httpx.Response(200, json={'code': 200, 'data': {
                'data': {'user': {
                    'uid': '1008611',
                    'sec_uid': 'MS4wLjABAAAA_fallback_sec_uid_001',
                    'nickname': '蜗牛学长',
                    'signature': '实体获客实战',
                    'mplatform_followers_count': 54320,
                    'follower_count': 0,
                }},
            }})
        if path.endswith('fetch_video_comments'):
            return httpx.Response(200, json={'code': 200, 'data': {'comments': [], 'has_more': 0}})
        raise AssertionError(str(req.url))

    app.state.integration_transport = httpx.MockTransport(handler)
    job = client.post('/api/collection/search', json={
        'ip_id': ip['id'], 'platforms': ['douyin'], 'keywords': '轻创业',
        'pages': 1, 'max_videos': 5, 'comment_pages': 1, 'enrich_authors': True,
    }).raise_for_status().json()
    run_collection_job(app, job['id'])

    run = client.get('/api/collection/runs').json()[0]
    assert run['status'] == 'completed', run
    authors = client.get('/api/records/authors').json()
    assert len(authors) == 1
    assert authors[0]['title'] == '蜗牛学长'
    assert authors[0]['followers'] == 54320
    assert authors[0]['body'] == '实体获客实战'
    called_paths = [p for p, _ in calls]
    assert '/api/v1/douyin/web/fetch_user_profile_by_uid' in called_paths
    assert '/api/v1/douyin/web/handler_user_profile' in called_paths


def test_xhs_search_enriches_author_followers_and_skips_repeat_within_24h(env):
    app, client, _, ip = env
    xhs_info_calls = []

    def handler(req: httpx.Request):
        path = req.url.path
        if path.endswith('search_notes'):
            return httpx.Response(200, json={'code': 200, 'data': {'data': {
                'items': [
                    {
                        'id': 'note-1',
                        'model_type': 'note',
                        'note_card': {
                            'note_id': 'note-1',
                            'display_title': '个人养老金避坑指南',
                            'type': 'normal',
                            'user': {'user_id': '62e4f0c5000000001e01c548', 'nickname': '南未'},
                            'interact_info': {'liked_count': '320', 'comment_count': '28'},
                        },
                    },
                    {
                        'id': 'note-2',
                        'model_type': 'note',
                        'note_card': {
                            'note_id': 'note-2',
                            'display_title': '个人养老金抵税攻略',
                            'type': 'normal',
                            'user': {'user_id': '557082729eb5783fb9e07238', 'nickname': '厚成保养老'},
                            'interact_info': {'liked_count': '210', 'comment_count': '19'},
                        },
                    },
                ],
                'has_more': False,
            }}})
        if path.endswith('xiaohongshu/web_v3/fetch_user_info'):
            uid = req.url.params.get('user_id')
            xhs_info_calls.append(uid)
            if uid == '62e4f0c5000000001e01c548':
                # Format 1: interact_info.fans with 万 unit
                return httpx.Response(200, json={'code': 200, 'data': {
                    'user_id': uid,
                    'nickname': '南未',
                    'desc': '养老金融科普',
                    'interact_info': {'fans': '1.8万+', 'follows': '120'},
                }})
            # Format 2: basic_info + sibling interactions list (real web_v3 payload format)
            return httpx.Response(200, json={'code': 200, 'data': {
                'basic_info': {'nickname': '厚成保养老', 'desc': '社保规划'},
                'interactions': [
                    {'type': 'follows', 'count': '45'},
                    {'type': 'fans', 'count': '6,420'},
                ],
            }})
        if path.endswith('get_note_comments'):
            return httpx.Response(200, json={'code': 200, 'data': {'data': {'comments': [], 'has_more': False}}})
        raise AssertionError(str(req.url))

    app.state.integration_transport = httpx.MockTransport(handler)
    job = client.post('/api/collection/search', json={
        'ip_id': ip['id'], 'platforms': ['xiaohongshu'], 'keywords': '个人养老金',
        'pages': 1, 'max_videos': 5, 'comment_pages': 1, 'enrich_authors': True,
    }).raise_for_status().json()
    run_collection_job(app, job['id'])

    authors = {a['title']: a for a in client.get('/api/records/authors').json()}
    assert authors['南未']['followers'] == 18000
    assert authors['厚成保养老']['followers'] == 6420
    assert len(xhs_info_calls) == 2

    # Second search within 24h must reuse recently refreshed followers without burning duplicate profile calls!
    job2 = client.post('/api/collection/search', json={
        'ip_id': ip['id'], 'platforms': ['xiaohongshu'], 'keywords': '个人养老金',
        'pages': 1, 'max_videos': 5, 'comment_pages': 1, 'enrich_authors': True,
    }).raise_for_status().json()
    run_collection_job(app, job2['id'])
    assert len(xhs_info_calls) == 2


def test_single_author_refresh_and_batch_backfill_across_platforms_and_quota(env):
    app, client, _, ip = env

    # Seed historical broken rows directly in DB: Douyin with placeholder 0, XHS with None, Channels with None
    with app.state.Session() as db:
        dy_row = Record(
            kind='authors', ip_id=ip['id'], owner_id='admin',
            payload={
                'platform': '抖音', 'platform_id': '2001001',
                'sec_uid': 'MS4wLjABAAAA_dy_hist_01',
                'title': '宝哥聊实体获客', 'followers': 0,
            },
        )
        xhs_row = Record(
            kind='authors', ip_id=ip['id'], owner_id='admin',
            payload={
                'platform': '小红书', 'platform_id': '68b1b4160000000019019d43',
                'title': '咸鱼打滚', 'followers': None,
            },
        )
        wx_hidden = Record(
            kind='authors', ip_id=ip['id'], owner_id='admin',
            payload={
                'platform': '视频号', 'platform_id': 'v2_hidden_001@finder',
                'title': '视频号官媒', 'followers': 0,
            },
        )
        wx_public = Record(
            kind='authors', ip_id=ip['id'], owner_id='admin',
            payload={
                'platform': '视频号', 'platform_id': 'v2_public_002@finder',
                'title': '视频号创作者', 'followers': None,
            },
        )
        db.add_all([dy_row, xhs_row, wx_hidden, wx_public])
        db.commit()
        dy_id, xhs_id, wx_hidden_id, wx_public_id = dy_row.id, xhs_row.id, wx_hidden.id, wx_public.id

    def handler(req: httpx.Request):
        path = req.url.path
        if path.endswith('fetch_user_profile_by_uid'):
            return httpx.Response(200, json={'code': 200, 'data': {
                'user': {'uid': '2001001', 'nickname': '宝哥聊实体获客', 'follower_count': 31800},
            }})
        if path.endswith('xiaohongshu/web_v3/fetch_user_info'):
            # Simulate web_v3 failure -> fallback to app_v2
            return httpx.Response(503, json={'code': 503})
        if path.endswith('xiaohongshu/app_v2/get_user_info'):
            return httpx.Response(200, json={'code': 200, 'data': {
                'user_id': '68b1b4160000000019019d43', 'nickname': '咸鱼打滚', 'fans': '9520',
            }})
        if path.endswith('wechat_channels/v2/fetch_user_profile'):
            body = json.loads(req.content)
            if body['username'] == 'v2_hidden_001@finder':
                return httpx.Response(200, json={'code': 200, 'data': {
                    'username': body['username'], 'nickname': '视频号官媒', 'fans_count': 0, 'signature': '官方号',
                }})
            return httpx.Response(200, json={'code': 200, 'data': {
                'username': body['username'], 'nickname': '视频号创作者', 'fans_count': 42000, 'signature': '实战分享',
            }})
        raise AssertionError(str(req.url))

    app.state.integration_transport = httpx.MockTransport(handler)

    # 1. Batch backfill defaults to Douyin + Xiaohongshu (skips WeChat Channels unless requested)
    batch = client.post('/api/authors/backfill-followers', json={'limit': 15}).raise_for_status().json()
    assert batch['attempted'] == 2
    assert batch['updated'] == 2
    assert batch['failed'] == 0
    authors_after_batch = {a['id']: a for a in client.get('/api/records/authors').json()}
    assert authors_after_batch[dy_id]['followers'] == 31800
    assert authors_after_batch[xhs_id]['followers'] == 9520
    assert authors_after_batch[wx_public_id]['followers'] is None

    # 2. Single refresh on WeChat Channels author with hidden followers (fans_count=0 -> None + reason)
    r_hidden = client.post(f'/api/authors/{wx_hidden_id}/refresh-profile', json={}).raise_for_status().json()
    assert r_hidden['updated_followers'] is False
    assert r_hidden['author']['followers'] is None
    assert '未公开' in (r_hidden['author'].get('followers_unavailable_reason') or '')

    # 3. Single refresh on WeChat Channels author with public followers
    r_pub = client.post(f'/api/authors/{wx_public_id}/refresh-profile', json={}).raise_for_status().json()
    assert r_pub['updated_followers'] is True
    assert r_pub['author']['followers'] == 42000

    # 4. Budget exhausted -> 429 upfront
    client.put('/api/settings', json={'collection': {'daily_budget': 1}})
    r_429 = client.post(f'/api/authors/{dy_id}/refresh-profile', json={})
    assert r_429.status_code == 429
    r_batch_429 = client.post('/api/authors/backfill-followers', json={'limit': 5})
    assert r_batch_429.status_code == 429


def test_platforms_num_and_xhs_plus_sign_followers():
    from backend.app.integrations import platforms
    from backend.app.integrations.author_profile import author_needs_followers, parse_xhs_profile

    assert platforms.num('1万+') == 10000
    assert platforms.num('1.8万+') == 18000
    assert platforms.num('10+') == 10
    assert platforms.num('2.5k') == 2500
    assert platforms.num('1.2亿+') == 120000000
    assert platforms.num('3.2w') == 32000

    parsed = parse_xhs_profile(
        {
            'code': 200,
            'data': {
                'code': 0,
                'data': {
                    'basic_info': {'nickname': '哦王小明', 'desc': '护肤分享'},
                    'interactions': [
                        {'type': 'follows', 'name': '关注', 'count': '10+'},
                        {'type': 'fans', 'name': '粉丝', 'count': '1万+'},
                    ],
                },
            },
        },
        fallback_user_id='5a0801544eacab71b904659e',
    )
    assert parsed is not None
    assert parsed['followers'] == 10000
    assert parsed['platform_id'] == '5a0801544eacab71b904659e'
    assert parsed['source'] == 'https://www.xiaohongshu.com/user/profile/5a0801544eacab71b904659e'
    assert author_needs_followers({'platform': '小红书', 'followers': 0}) is True
    assert author_needs_followers({'platform': '小红书', 'followers': 10000}) is False

