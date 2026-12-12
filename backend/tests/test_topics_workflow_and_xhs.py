import time
import httpx
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.integrations.collection import run_collection_job
from backend.app.integrations.platforms import filter_relevant_items, normalize, raw_published_at
from backend.tests.test_collection import setup


def test_xhs_parses_timestamp_shared_count_and_filters_zero_engagement_notes(setup):
    app, client, ip, _ = setup
    now_ts = int(time.time())
    recent_ts = now_ts - 5 * 86400
    old_ts = now_ts - 60 * 86400

    xhs_items = [
        {
            'id': 'xhs-dead',
            'model_type': 'note',
            'note': {
                'id': 'xhs-dead',
                'title': '有好心人年底要存个人养老金吗',
                'desc': '个人养老金年底怎么存',
                'timestamp': recent_ts,
                'liked_count': 0,
                'comments_count': 0,
                'collected_count': 0,
                'shared_count': 0,
                'user': {'userid': 'u0', 'nickname': '路人甲', 'images': 'https://img.example/u0.jpg'},
            },
        },
        {
            'id': 'xhs-old',
            'model_type': 'note',
            'note': {
                'id': 'xhs-old',
                'title': '个人养老金60天前老帖',
                'desc': '个人养老金抵税',
                'timestamp': old_ts,
                'liked_count': 88,
                'comments_count': 25,
                'collected_count': 40,
                'shared_count': 12,
                'user': {'userid': 'u1', 'nickname': '老博主', 'images': 'https://img.example/u1.jpg'},
            },
        },
        {
            'id': 'xhs-hot',
            'model_type': 'note',
            'note': {
                'id': 'xhs-hot',
                'title': '个人养老金开户实测，评论区炸了',
                'desc': '个人养老金抵税怎么算',
                'timestamp': recent_ts,
                'liked_count': 50,
                'comments_count': 51,
                'collected_count': 30,
                'shared_count': 26,
                'user': {'userid': 'u2', 'nickname': '理财实测君', 'images': 'https://img.example/u2.jpg'},
            },
        },
    ]

    assert raw_published_at('xiaohongshu', xhs_items[2]) == recent_ts
    filtered = filter_relevant_items('xiaohongshu', '个人养老金', xhs_items)
    ids = [item['id'] for item in filtered]
    assert 'xhs-dead' not in ids
    assert ids[0] == 'xhs-hot'

    mat_norm, author_norm = normalize(None, 'xiaohongshu', xhs_items[2])
    assert mat_norm['published_at'] == recent_ts
    assert mat_norm['shares'] == 26
    assert author_norm['avatar'] == 'https://img.example/u2.jpg'

    def handler(request):
        path = request.url.path
        if path.endswith('search_notes'):
            return httpx.Response(200, json={'code': 200, 'data': {'items': xhs_items, 'has_more': False, 'search_id': 's1'}})
        if path.endswith('get_note_comments'):
            return httpx.Response(200, json={'code': 200, 'data': {'comments': [], 'has_more': False}})
        raise AssertionError(str(request.url))

    app.state.integration_transport = httpx.MockTransport(handler)
    job = client.post('/api/collection/search', json={
        'ip_id': ip['id'],
        'platforms': ['xiaohongshu'],
        'keywords': '个人养老金',
        'publish_time': '30',
        'pages': 1,
        'max_videos': 10,
        'comment_pages': 1,
    }).raise_for_status().json()
    run_collection_job(app, job['id'])

    mats = client.get('/api/records/materials').raise_for_status().json()
    assert len(mats) == 1
    hot = mats[0]
    assert hot['platform_id'] == 'xhs-hot'
    assert hot['published_at'] == recent_ts
    assert hot['shares'] == 26
    assert hot['discovery']['freshness'] == 'fresh'
    assert hot['discovery']['excluded_reason'] == ''
    assert hot['discovery']['recommended'] is True
    assert '高评赞比' in hot['discovery']['reasons']


def test_pending_excluded_materials_and_two_way_topic_conversion_plus_title_diversity(setup):
    app, client, ip, _ = setup
    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '保险人自媒体获客很重要的一点 #保险获客 #线上引流',
        'body': '很多保险人拍了半年视频还是没人来咨询，其实关键在于内容里有没有交代清楚为什么值得联系你。',
        'platform': '抖音',
        'author': '李越保险侠',
        'keywords': ['商业保险获客'],
    }).raise_for_status().json()

    # 1. Pending rewrite + excluded + delete lifecycle & notification badge count
    assert client.patch(f"/api/records/materials/{mat['id']}", json={'status': 'pending_rewrite'}).status_code == 200
    notif = client.get('/api/notifications').raise_for_status().json()
    assert notif['pending_materials']['count'] == 1

    assert client.patch(f"/api/records/materials/{mat['id']}", json={'status': 'excluded'}).status_code == 200
    notif2 = client.get('/api/notifications').raise_for_status().json()
    assert notif2['pending_materials']['count'] == 0

    assert client.patch(f"/api/records/materials/{mat['id']}", json={'status': 'new'}).status_code == 200

    # 2. Long ordinary (non-effective) reply comment + material leads API (no truncation!)
    long_comment = '个人感觉你讲得很有启发，但作为单一公司代理人，不像保险经纪人可以对比一百家产品，平时发短视频也很容易被客户质疑只推自己家产品，我们在网上到底应该怎么讲专业度才能让客户真正信任并来找我们咨询呢？' * 2
    assert len(long_comment) > 180
    with app.state.Session.begin() as db:
        mat_owner = db.get(Record, mat['id']).owner_id
        ordinary = Record(kind='leads', ip_id=ip['id'], owner_id=mat_owner, payload={
            'title': '热心观众A',
            'body': long_comment,
            'material_id': mat['id'],
            'platform': '抖音',
            'source_type': 'platform_comment',
            'contactable': False,
            'likes': 12,
        })
        plain_comment = Record(kind='leads', ip_id=ip['id'], owner_id=mat_owner, payload={
            'title': '普通回复B',
            'body': '说得太对了，我每天拍短视频确实没人找我。',
            'material_id': mat['id'],
            'platform': '抖音',
            'source_type': 'platform_comment',
            'contactable': False,
            'likes': 3,
        })
        db.add_all([ordinary, plain_comment])
        db.flush()
        ordinary_id = ordinary.id
        plain_id = plain_comment.id

    mat_leads = client.get(f"/api/materials/{mat['id']}/leads").raise_for_status().json()
    assert len(mat_leads) == 2
    fetched_long = next(x for x in mat_leads if x['id'] == ordinary_id)
    assert fetched_long['body'] == long_comment

    # 3. Direction 1: generate search keywords from ANY reply comment (even plain non-effective comment)
    kw_res = client.post(f"/api/leads/{plain_id}/topic-keywords", json={
        'material_id': mat['id'],
        'custom_topic': '每天拍保险短视频为什么没人咨询',
    }).raise_for_status().json()
    assert 1 <= len(kw_res['keywords']) <= 5
    assert kw_res['source'] in ('rule', 'ai')

    # 4. Existing draft title triggers title diversity instruction + Direction 2 allows ANY reply comment with allow_any_lead=True
    client.post('/api/drafts', json={
        'ip_id': ip['id'],
        'material_id': mat['id'],
        'title': '视频没人咨询，缺的是理由',
        'body': '旧稿正文内容。',
        'skill': 'viral-rewrite-writer',
    }).raise_for_status()

    ref_text = '很多保险人做短视频半年都没有客户咨询，问题往往不是你讲得不够专业，而是你的内容只讲了公开知识，没有告诉观众你到底能帮他解决什么具体问题。'
    defaults = client.get('/api/default-writers').raise_for_status().json()
    init_w = next(w for w in defaults if w['id'] == 'default:ip-writer-skill-builder')

    # Strict mode (allow_any_lead=False) still rejects plain non-effective comment
    strict_resp = client.post(f"/api/materials/{mat['id']}/writing/context", json={
        'writer_id': init_w['id'],
        'writer_version': init_w['version'],
        'reference': ref_text,
        'need_id': plain_id,
        'request_id': 'req-strict-1',
    })
    assert strict_resp.status_code == 409

    # Direction 2 mode (allow_any_lead=True) allows ANY comment and injects full body + topic_title + avoid titles!
    dir2_resp = client.post(f"/api/materials/{mat['id']}/writing/context", json={
        'writer_id': init_w['id'],
        'writer_version': init_w['version'],
        'reference': ref_text,
        'need_id': plain_id,
        'allow_any_lead': True,
        'topic_title': '单一保险代理人拍短视频没人咨询怎么破局',
        'request_id': 'req-dir2-1',
    }).raise_for_status().json()
    assert '说得太对了，我每天拍短视频确实没人找我。' in dir2_resp['prompt']
    assert '单一保险代理人拍短视频没人咨询怎么破局' in dir2_resp['prompt']
    assert '【标题与表达差异化要求】' in dir2_resp['prompt']
    assert '视频没人咨询，缺的是理由' in dir2_resp['prompt']

    # 5. Soft delete from excluded bucket removes material from visible list
    assert client.delete(f"/api/records/materials/{mat['id']}").status_code == 200
    assert all(m['id'] != mat['id'] for m in client.get('/api/records/materials').raise_for_status().json())


def test_douyin_drops_zero_comment_or_zero_like_and_never_saves_zero_search_followers(setup):
    app, client, ip, _ = setup
    now_ts = int(time.time()) - 3 * 86400
    dy_cards = [
        {
            'aweme_info': {
                'aweme_id': 'dy-zero-cmt',
                'desc': '个人养老金年底缴费倒计时',
                'create_time': now_ts,
                'author': {'uid': 'u-zero', 'nickname': '零评博主', 'follower_count': 0},
                'statistics': {'digg_count': 10, 'comment_count': 0, 'collect_count': 2},
                'video': {'duration': 90000},
            }
        },
        {
            'aweme_info': {
                'aweme_id': 'dy-zero-like',
                'desc': '个人养老金怎么缴最划算',
                'create_time': now_ts,
                'author': {'uid': 'u-zerolike', 'nickname': '零赞博主', 'follower_count': 0},
                'statistics': {'digg_count': 0, 'comment_count': 5, 'collect_count': 1},
                'video': {'duration': 90000},
            }
        },
        {
            'aweme_info': {
                'aweme_id': 'dy-good',
                'desc': '个人养老金退税一文讲清',
                'create_time': now_ts,
                'author': {'uid': 'u-good', 'nickname': '财商博主', 'follower_count': 0},
                'statistics': {'digg_count': 460, 'comment_count': 31, 'collect_count': 120},
                'video': {'duration': 120000},
            }
        },
    ]

    profile_calls = []

    def handler(request):
        path = request.url.path
        if path.endswith('fetch_general_search_v1'):
            return httpx.Response(200, json={'code': 200, 'data': {'data': dy_cards, 'has_more': 0}})
        if path.endswith('fetch_user_profile_by_uid'):
            profile_calls.append(request.url.params.get('uid'))
            return httpx.Response(200, json={'code': 200, 'data': {'data': {
                'id': 'u-good',
                'nickname': '财商博主',
                'follow_info': {'follower_count': 82450},
                'sec_uid': 'sec-u-good',
            }}})
        if path.endswith('fetch_video_comments'):
            return httpx.Response(200, json={'code': 200, 'data': {'comments': [], 'has_more': 0}})
        raise AssertionError(str(request.url))

    app.state.integration_transport = httpx.MockTransport(handler)
    job = client.post('/api/collection/search', json={
        'ip_id': ip['id'],
        'platforms': ['douyin'],
        'keywords': '个人养老金',
        'publish_time': '30',
        'pages': 1,
        'max_videos': 10,
        'comment_pages': 1,
        'enrich_authors': True,
    }).raise_for_status().json()
    run_collection_job(app, job['id'])

    mats = client.get('/api/records/materials').raise_for_status().json()
    assert [m['platform_id'] for m in mats] == ['dy-good']
    authors = client.get('/api/records/authors').raise_for_status().json()
    assert len(authors) == 1 and authors[0]['followers'] == 82450
    assert profile_calls == ['u-good']

    # Re-searching the same author with enrich_authors=False and search placeholder follower_count=0 must NOT overwrite 82450!
    job2 = client.post('/api/collection/search', json={
        'ip_id': ip['id'],
        'platforms': ['douyin'],
        'keywords': '个人养老金',
        'publish_time': '30',
        'pages': 1,
        'max_videos': 10,
        'comment_pages': 1,
        'enrich_authors': False,
    }).raise_for_status().json()
    run_collection_job(app, job2['id'])
    authors2 = client.get('/api/records/authors').raise_for_status().json()
    assert authors2[0]['followers'] == 82450
    assert profile_calls == ['u-good']

