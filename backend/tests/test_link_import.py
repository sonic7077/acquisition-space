import json
import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app


@pytest.fixture()
def env(tmp_path):
    app = create_app(tmp_path)
    client = TestClient(app)
    client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    client.put('/api/settings', json={'collection': {'api_key': 'test-tikhub-key', 'enabled': True, 'daily_budget': 50}})
    return app, client


def test_import_douyin_author_and_material_by_link(env):
    app, client = env
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, dict(req.url.params)))
        if req.url.path.endswith('/douyin/web/handler_user_profile'):
            assert req.url.params['sec_user_id'] == 'MS4wLjABAAAA_PET_EXPERT_01'
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'user': {
                        'uid': '9988776655',
                        'sec_uid': 'MS4wLjABAAAA_PET_EXPERT_01',
                        'nickname': '养宠张大夫',
                        'signature': '6年宠物营养护理科普',
                        'follower_count': 48500,
                        'avatar_thumb': {'url_list': ['https://example.org/pet-avatar.jpg']},
                    },
                },
            })
        if req.url.path.endswith('/douyin/web/fetch_one_video'):
            assert req.url.params['aweme_id'] == '7412345678901234567'
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'aweme_detail': {
                        'aweme_id': '7412345678901234567',
                        'desc': '猫咪挑食软便怎么换粮？3步过渡不拉稀',
                        'create_time': 1770001111,
                        'author': {
                            'uid': '9988776655',
                            'sec_uid': 'MS4wLjABAAAA_PET_EXPERT_01',
                            'nickname': '养宠张大夫',
                            'follower_count': 48500,
                            'signature': '6年宠物营养护理科普',
                        },
                        'video': {'duration': 52000, 'cover': {'url_list': ['https://example.org/pet-cover.jpg']}},
                        'statistics': {'digg_count': 3680, 'comment_count': 240, 'collect_count': 910, 'share_count': 415},
                    },
                },
            })
        raise AssertionError(f'Unexpected TikHub call: {req.url}')

    app.state.integration_transport = httpx.MockTransport(handler)

    # 1. Import author by Douyin profile URL
    r_auth = client.post('/api/authors/import-link', json={
        'source': 'https://www.douyin.com/user/MS4wLjABAAAA_PET_EXPERT_01?from_tab_name=main',
        'tier': '头部同行',
        'note': '宠物护理高转粉对标',
        'enabled': True,
        'is_own': False,
    })
    assert r_auth.status_code == 200, r_auth.text
    a_data = r_auth.json()
    assert a_data['platform'] == '抖音'
    assert a_data['author']['title'] == '养宠张大夫'
    assert a_data['author']['followers'] == 48500
    assert a_data['author']['tier'] == '头部同行'
    assert a_data['author']['note'] == '宠物护理高转粉对标'

    # 2. Import material by Douyin share text + video URL -> links author & queues transcript
    r_mat = client.post('/api/materials/import-link', json={
        'source': '3.51 复制打开抖音，看看【养宠张大夫的作品】猫咪挑食软便 https://www.douyin.com/video/7412345678901234567',
    })
    assert r_mat.status_code == 200, r_mat.text
    m_data = r_mat.json()
    assert m_data['platform'] == '抖音'
    assert m_data['material']['title'] == '猫咪挑食软便怎么换粮？3步过渡不拉稀'
    assert m_data['material']['likes'] == 3680
    assert m_data['material']['author'] == '养宠张大夫'
    assert m_data['material']['author_id'] == a_data['author']['id']
    assert m_data['transcript_queued'] is True

    # Verify records persisted & budget accounted
    authors = client.get('/api/records/authors').json()
    materials = client.get('/api/records/materials').json()
    assert any(a['title'] == '养宠张大夫' for a in authors)
    assert any(m['title'] == '猫咪挑食软便怎么换粮？3步过渡不拉稀' for m in materials)
    status = client.get('/api/collection/status').json()
    assert status['today_calls'] == 2


def test_import_xhs_note_author_and_wechat_channels_and_search_fallback(env):
    app, client = env

    def handler(req: httpx.Request):
        if req.url.path.endswith('/xiaohongshu/app_v2/get_image_note_detail'):
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'note': {
                        'note_id': '67a1b2c30000000012345678',
                        'display_title': '幼猫疫苗和驱虫全周期避坑表',
                        'desc': '新手养猫必存：8周首针猫三联，满12周打第二针。',
                        'type': 'normal',
                        'user': {'user_id': '5e1325c500000000010035e9', 'nickname': '小刺猬宠物课', 'fans': '1.2万'},
                        'interact_info': {'liked_count': '2300', 'comment_count': '185', 'collected_count': '1900', 'share_count': '420'},
                        'time': 1770002222000,
                    },
                },
            })
        if req.url.path.endswith('/xiaohongshu/app_v2/get_user_info'):
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'user_info': {
                        'user_id': '5e1325c500000000010035e9',
                        'nickname': '小刺猬宠物课',
                        'desc': '专注新手科学养猫避坑',
                        'fans': '1.2万',
                    },
                },
            })
        if req.url.path.endswith('/wechat_channels/v2/fetch_video_detail'):
            body = json.loads(req.content)
            assert body['share_url'] == 'https://weixin.qq.com/sph/AbCdEf123'
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'id': '14941130915890399732',
                    'username': 'v2_pet_finder@finder',
                    'nickname': '视频号宠医老李',
                    'title': '狗狗泪痕反复别乱买滴眼液',
                    'duration': 64,
                    'like_count': 1520,
                    'comment_count': 96,
                    'fav_count': 630,
                    'forward_count': 280,
                    'read_count': 42000,
                    'create_time': 1770003333,
                },
            })
        if req.url.path.endswith('/douyin/web/fetch_one_video_by_share_url'):
            # Simulate direct share fetch failure -> triggers search fallback using bracketed title hint
            return httpx.Response(500, json={'code': 500, 'message': 'temp err'})
        if req.url.path.endswith('/douyin/search/fetch_general_search_v1'):
            body = json.loads(req.content)
            assert '宠物洗护避坑' in body['keyword']
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'data': [{
                        'aweme_info': {
                            'aweme_id': '7499999999999999999',
                            'desc': '宠物洗护避坑：这3种沐浴露千万别用',
                            'create_time': 1770004444,
                            'author': {'uid': '887766', 'sec_uid': 'sec-wash', 'nickname': '宠护阿杰', 'follower_count': 15600},
                            'video': {'duration': 38000},
                            'statistics': {'digg_count': 920, 'comment_count': 41, 'collect_count': 300, 'share_count': 80},
                        },
                    }],
                    'cursor': 10,
                    'has_more': 0,
                },
            })
        raise AssertionError(f'Unexpected TikHub call: {req.url}')

    app.state.integration_transport = httpx.MockTransport(handler)

    # 1. XHS note link imported into materials (image note -> transcript not queued)
    xhs_mat = client.post('/api/materials/import-link', json={
        'source': 'https://www.xiaohongshu.com/explore/67a1b2c30000000012345678?xsec_token=abc',
    })
    assert xhs_mat.status_code == 200, xhs_mat.text
    assert xhs_mat.json()['material']['title'] == '幼猫疫苗和驱虫全周期避坑表'
    assert xhs_mat.json()['material']['likes'] == 2300
    assert xhs_mat.json()['author']['followers'] == 12000

    # 2. Pasting an XHS note link into "新增博主" automatically extracts & enriches the author
    xhs_auth = client.post('/api/authors/import-link', json={
        'source': 'https://www.xiaohongshu.com/explore/67a1b2c30000000012345678',
    })
    assert xhs_auth.status_code == 200, xhs_auth.text
    assert xhs_auth.json()['author']['title'] == '小刺猬宠物课'
    assert xhs_auth.json()['author']['followers'] == 12000

    # 3. WeChat Channels share link imported into materials
    wx_mat = client.post('/api/materials/import-link', json={
        'source': 'https://weixin.qq.com/sph/AbCdEf123',
    })
    assert wx_mat.status_code == 200, wx_mat.text
    assert wx_mat.json()['platform'] == '视频号'
    assert wx_mat.json()['material']['author'] == '视频号宠医老李'
    assert wx_mat.json()['material']['plays'] == 42000

    # 4. Douyin short share text falls back to TikHub search match when direct detail fails
    fb_mat = client.post('/api/materials/import-link', json={
        'source': '8.20 复制打开抖音，看看【宠物洗护避坑】https://v.douyin.com/iFallback123/',
    })
    assert fb_mat.status_code == 200, fb_mat.text
    assert fb_mat.json()['resolve_mode'] == 'tikhub_search_match'
    assert fb_mat.json()['material']['title'] == '宠物洗护避坑：这3种沐浴露千万别用'
    assert fb_mat.json()['author']['title'] == '宠护阿杰'


def test_import_link_ssrf_and_invalid_input_guards(env):
    _, client = env
    # Missing URL
    assert client.post('/api/authors/import-link', json={'source': '只有纯文本没有链接'}).status_code == 422
    assert client.post('/api/materials/import-link', json={'source': '只有纯文本没有链接'}).status_code == 422
    # SSRF private/loopback targets blocked
    for bad_url in (
        'http://127.0.0.1:8787/api/health',
        'http://localhost/admin',
        'http://169.254.169.254/latest/meta-data/',
        'http://10.0.0.1/internal',
        'http://192.168.1.1/',
    ):
        assert client.post('/api/authors/import-link', json={'source': bad_url}).status_code == 422
        assert client.post('/api/materials/import-link', json={'source': bad_url}).status_code == 422
