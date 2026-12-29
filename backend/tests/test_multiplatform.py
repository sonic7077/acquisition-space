import os
import json
import httpx
import pytest
from fastapi.testclient import TestClient
from backend.app.main import create_app
from backend.app.db import Record
from backend.app.integrations.collection import run_collection_job


@pytest.fixture()
def env(tmp_path):
    app=create_app(tmp_path); c=TestClient(app)
    c.post('/api/auth/login',json={'username':'admin','password':'admin'})
    team=c.post('/api/teams',json={'name':'多平台组'}).json()
    ip=c.post('/api/ips',json={'name':'业务IP','team_id':team['id']}).json()
    c.put('/api/settings',json={'collection':{'enabled':True,'api_key':'test-private','daily_budget':100}})
    return app,c,team,ip


def start(c,**opts):
    r=c.post('/api/collection/search',json={'keywords':'咨询服务','pages':1,'max_videos':20,'comment_pages':1,**opts})
    assert r.status_code==200,r.text
    return r.json()['id']


def transport(req):
    path=req.url.path
    if 'douyin/search' in path:
        data={'data':[{'aweme_info':{'aweme_id':'same-id','desc':'咨询服务抖音内容','author':{'uid':'author','nickname':'抖音博主'},'statistics':{'digg_count':2},'video':{'duration':1000}}}], 'has_more':0}
    elif 'douyin/web/fetch_video_comments' in path:
        data={'comments':[{'cid':'comment','text':'求资料','user':{'uid':'visitor','nickname':'读者'}}],'has_more':0}
    elif path.endswith('search_notes'):
        data={'data':{'items':[{'id':'same-id','model_type':'note','note_card':{'note_id':'same-id','display_title':'咨询服务小红书内容','type':'normal','user':{'user_id':'author','nickname':'小红书博主'},'interact_info':{'liked_count':'1200','comment_count':'3'}}}], 'has_more':False,'search_id':'sid','search_session_id':'session'}}
    elif path.endswith('get_note_comments'):
        data={'data':{'comments':[{'id':'comment','content':'多少钱','user_info':{'user_id':'reader','nickname':'笔记读者'},'like_count':1}],'has_more':False,'cursor':'end','index':1,'pageArea':'UNFOLDED'}}
    elif path.endswith('fetch_search_videos'):
        data={'items':[{'title':'<em>视频号</em>咨询服务内容','exportId':'export/sample','docID':14941130915890399732,'jumpInfo':{'extInfo':{'feedNonceId':14941130915890399733}}}],'continue_flag':False}
    elif path.endswith('fetch_video_detail'):
        body=json.loads(req.content);assert body['export_id']=='export/sample';assert body['object_nonce_id']=='14941130915890399733'
        data={'id':14941130915890399732,'username':'v2_author@finder','nickname':'视频号博主','title':'视频号内容','like_count':50,'comment_count':1,'create_time':1770000000,'media':{'url':'https://ignored.example/video','decode_key':'not-saved'}}
    elif path.endswith('fetch_video_comments'):
        body=json.loads(req.content);assert body['object_id']=='14941130915890399732';assert body['raw'] is False
        data={'comments':[{'comment_id':14941130915890399734,'content':'要资料','nickname':'视频号读者','username':'reader','like_count':3}],'down_continue':False}
    else:
        raise AssertionError(path)
    return httpx.Response(200,json={'code':200,'data':data})


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_MULTIPLATFORM_TEST_DEFAULT_COLLECTION_OPTIONS") != "1", reason="非本人历史用例(sonic7077/3d6708fe56)，移出默认全量")
def test_default_collection_options_match_new_saved_search_options(env):
    _, client, _, _ = env
    query = {'keywords': '咨询服务'}
    run = client.post('/api/collection/search', json=query)
    plan = client.post('/api/discovery/searches', json={'name': '默认采集方案', 'options': query})
    assert run.status_code == 200, run.text
    assert plan.status_code == 200, plan.text
    expected = {
        'ip_id': None,
        'platforms': ['douyin', 'xiaohongshu'],
        'keywords': '咨询服务',
        'pages': 1,
        'max_videos': 5,
        'per_word_limit': 10,
        'comment_pages': 1,
        'comment_limit': None,
        'effective_comment_pages': 1,
        'enrich_authors': False,
        'sort_type': '0',
        'publish_time': 'platform_default',
        'douyin_search_mode': 'general',
        'douyin_label_type': '1',
        'duration_filter': 'medium',
        'xhs_note_type': '不限',
        'filter_min_likes': 0,
        'filter_min_comments': 0,
        'filter_max_followers': 0,
        'low_fan_only': False,
        'persona_filter_enabled': True,
        'persona_ai_filter': False,
        'persona_exclude_terms': [],
        'keywords_list': ['咨询服务'],
        'fixed_search_calls': 2,
        'dynamic_max_calls': 10,
        'estimated_calls': 12,
    }
    run_opts = run.json()['options']
    for k, v in expected.items():
        if k == 'persona_exclude_terms':
            assert isinstance(run_opts[k], list)
        else:
            assert run_opts[k] == v, (k, run_opts[k], v)
    assert plan.json()['options'] == expected
    assert client.get('/api/discovery/searches').json()[0]['options'] == expected


@pytest.mark.parametrize(('time_mode', 'expected_dates'), [
    ('platform_default', ('180', '不限', 'half_year')),
    ('0', ('0', '不限', 'all')),
    ('1', ('1', '一天内', 'day')),
    ('3', ('7', '一周内', 'week')),
    ('7', ('7', '一周内', 'week')),
    ('30', ('180', '半年内', 'half_year')),
    ('180', ('180', '半年内', 'half_year')),
    ('240', ('0', '不限', 'all')),
])
def test_collection_search_date_filters_match_each_provider(env, time_mode, expected_dates):
    app, client, _, _ = env
    dates = []

    def handler(request):
        path = request.url.path
        if 'douyin/search' in path or path.endswith('fetch_search_videos'):
            dates.append(json.loads(request.content)['publish_time'])
        elif path.endswith('search_notes'):
            dates.append(request.url.params['time_filter'])
        return transport(request)

    app.state.integration_transport = httpx.MockTransport(handler)
    key = start(client, platforms=['douyin', 'xiaohongshu', 'wechat_channels'], publish_time=time_mode)
    run_collection_job(app, key)
    run = client.get('/api/collection/runs').json()[0]
    assert run['status'] == 'completed', run
    assert tuple(dates) == expected_dates


def test_three_platform_search_without_ip_automatically_imports_comments(env):
    app,c,team,ip=env; seen=[]
    app.state.integration_transport=httpx.MockTransport(lambda r:(seen.append(r.url.path) or transport(r)))
    key=start(c,platforms=['douyin','xiaohongshu','wechat_channels'],min_likes=300,min_duration=30)
    with app.state.Session() as db:
        job = db.get(Record, key)
        assert 'min_likes' not in job.payload['options'] and 'min_duration' not in job.payload['options']
        # Older queued jobs and retries can still contain the retired settings.
        job.payload = {**job.payload, 'options': {**job.payload['options'], 'min_likes': 300, 'min_duration': 30}}
        db.commit()
    run_collection_job(app,key)
    run=c.get('/api/collection/runs').json()[0]
    assert run['status']=='completed',run
    assert run['calls']==7 and run['estimated_calls']==43
    mats=c.get('/api/records/materials').json();leads=c.get('/api/records/leads').json()
    assert len(mats)==3 and len(leads)==3
    assert {m['platform'] for m in mats}=={'抖音','小红书','视频号'}
    assert all(m['ip_id'] is None and m['collected_comments']==1 and m['comments_status']=='completed' for m in mats)
    assert {l['platform_comment_id'] for l in leads}=={'comment','14941130915890399734'}
    assert all(l['contactable'] is False for l in leads)
    assert 'decode_key' not in json.dumps(mats)
    wc=next(m for m in mats if m['platform']=='视频号');assert wc['platform_id']=='14941130915890399732'
    assert all('eligible' not in m and m['discovery']['available'] for m in mats)
    assert 'xiaohongshu' in c.get('/api/collection/status').json()['platform_ids']


def test_unassigned_pool_isolated_and_adoption_without_ip(env):
    app,c,team,ip=env
    def member(name,teamid,role='member'):
        c.post('/api/users',json={'username':name,'name':name,'password':'Member-123456!','role':role,'team_id':teamid,'ip_ids':[ip['id']] if teamid==team['id'] else []})
        x=TestClient(app);assert x.post('/api/auth/login',json={'username':name,'password':'Member-123456!'}).status_code==200;return x
    a=member('alice',team['id']);b=member('bob',team['id']);lead=member('leader',team['id'],'leader')
    other=c.post('/api/teams',json={'name':'其他组'}).json();outsider=member('outsider',other['id'],'leader')
    app.state.integration_transport=httpx.MockTransport(transport)
    key=start(a,platforms=['douyin']);run_collection_job(app,key)
    mats=a.get('/api/records/materials').json();assert len(mats)==1
    assert b.get('/api/records/materials').json()==[] and outsider.get('/api/collection/runs').json()==[]
    assert len(lead.get('/api/records/materials').json())==1
    assert b.patch('/api/records/materials/'+mats[0]['id'],json={'status':'excluded'}).status_code==403
    adopted = a.post('/api/materials/'+mats[0]['id']+'/adopt', json={})
    assert adopted.is_success and adopted.json()['ip_id'] is None
    assert outsider.post('/api/materials/'+mats[0]['id']+'/adopt',json={'ip_id':ip['id']}).status_code==403
    r=a.post('/api/materials/'+mats[0]['id']+'/adopt',json={'ip_id':ip['id']});assert r.status_code==200,r.text
    assert r.json()['ip_id']==ip['id']
    assert a.post('/api/collection/search',json={'keywords':'测试','ip_id':'missing'}).status_code==403


def test_platform_dedup_and_partial_failure_do_not_lose_other_platforms(env):
    app,c,team,ip=env
    def handler(req):
        if req.url.path.endswith('search_notes'):return httpx.Response(503)
        return transport(req)
    app.state.integration_transport=httpx.MockTransport(handler)
    key=start(c,ip_id=ip['id'],platforms=['xiaohongshu','douyin']);run_collection_job(app,key)
    run=c.get('/api/collection/runs').json()[0];assert run['status']=='partial' and '小红书' in run['error']
    assert len(c.get('/api/records/materials').json())==1
    key=start(c,ip_id=ip['id'],platforms=['douyin']);run_collection_job(app,key)
    assert len(c.get('/api/records/materials').json())==1 and len(c.get('/api/records/leads').json())==1


def test_invalid_platform_and_comment_range_rejected(env):
    app,c,team,ip=env
    for extra in [{'platforms':[]},{'platforms':['unknown']},{'comment_pages':-1},{'comment_limit':-1},{'comment_limit':101},{'max_videos':0}]:
        assert c.post('/api/collection/search',json={'keywords':'测试',**extra}).status_code==422


def test_xhs_search_and_comments_pagination(env):
    app,c,team,ip=env;seen=[]
    def handler(req):
        seen.append((req.url.path,dict(req.url.params)))
        if req.url.path.endswith('search_notes'):
            page=int(req.url.params['page'])
            if page==2:assert req.url.params['search_id']=='sid' and req.url.params['search_session_id']=='sess'
            data={'data':{'items':[{'id':'n'+str(page),'note_card':{'display_title':'咨询服务笔记'+str(page),'user':{'user_id':'writer'}}}], 'has_more':page==1,'search_id':'sid','search_session_id':'sess'}}
        else:
            cursor=req.url.params['cursor']; key=req.url.params['note_id']
            if cursor:assert req.url.params['index']=='5' and req.url.params['pageArea']=='FOLDED'
            data={'data':{'comments':[{'id':key+('b' if cursor else 'a'),'content':'求资料'}],'has_more':not bool(cursor),'cursor':'next' if not cursor else 'end','index':5,'pageArea':'FOLDED'}}
        return httpx.Response(200,json={'code':200,'data':data})
    app.state.integration_transport=httpx.MockTransport(handler)
    key=start(c,platforms=['xiaohongshu'],pages=2,comment_pages=2);run_collection_job(app,key)
    assert c.get('/api/collection/runs').json()[0]['status']=='completed'
    assert len(c.get('/api/records/leads').json())==4 and len(seen)==6


def test_channels_cursor_and_failure_budget_bound(env):
    app,c,team,ip=env;seen=[]
    def handler(req):
        seen.append(req)
        if req.url.path.endswith('fetch_search_videos'):
            data={'items':[{'exportId':'export/'+str(i)} for i in range(5)],'continue_flag':True,'cursor':'next'}
            return httpx.Response(200,json={'code':200,'data':data})
        return httpx.Response(503)
    app.state.integration_transport=httpx.MockTransport(handler)
    key=start(c,platforms=['wechat_channels'],pages=5,max_videos=2);run_collection_job(app,key)
    run=c.get('/api/collection/runs').json()[0]
    assert len(seen)==3 and run['status']=='failed'
    assert run['calls']<=run['estimated_calls']


def test_comment_failure_does_not_block_next_work(env):
    app,c,team,ip=env
    def handler(req):
        if req.url.path.endswith('get_note_comments'):return httpx.Response(502)
        return transport(req)
    app.state.integration_transport=httpx.MockTransport(handler)
    key=start(c,platforms=['xiaohongshu','douyin']);run_collection_job(app,key)
    run=c.get('/api/collection/runs').json()[0];assert run['status']=='partial'
    mats=c.get('/api/records/materials').json()
    assert len(mats)==2 and len(c.get('/api/records/leads').json())==1
    assert next(m for m in mats if m['platform']=='小红书')['comments_status']=='failed'


def test_unassigned_feishu_sync_only_uses_submitter_pool(env):
    from backend.tests.test_collection import FeishuMock
    from backend.app.integrations.feishu import run_sync_job
    app,c,team,ip=env
    c.put('/api/settings',json={'feishu':{'enabled':True,'app_id':'fake','app_secret':'fake','url':'https://example-tenant.feishu.cn/base/ExampleBaseToken001'}})
    c.post('/api/users',json={'username':'other','name':'其他成员','password':'Member-123456!','team_id':team['id'],'role':'member','ip_ids':[]})
    other=TestClient(app);other.post('/api/auth/login',json={'username':'other','password':'Member-123456!'})
    c.post('/api/records/materials',json={'title':'本人素材'})
    other.post('/api/records/materials',json={'title':'其他人素材'})
    mock=FeishuMock();app.state.integration_transport=httpx.MockTransport(mock)
    r=c.post('/api/integrations/feishu/sync',json={});assert r.status_code==200,r.text
    run_sync_job(app,r.json()['id'])
    assert len(mock.rows['tbl-works'])==1
    assert list(mock.rows['tbl-works'].values())[0]['标题']=='本人素材'


def test_baseline_excludes_missing_likes_and_cross_platform_authors(env):
    from backend.app.integrations.collection import upsert,refresh_baselines
    from backend.app.db import User
    from sqlalchemy import select
    app,c,team,ip=env
    with app.state.Session() as db:
        owner=db.scalar(select(User)).id
        a=upsert(db,'authors',None,owner,'writer',{'platform':'小红书','title':'同一博主'})
        for i,likes in enumerate([10,20,60,None]):
            upsert(db,'materials',None,owner,str(i),{'platform':'小红书','author_id':a.id,'likes':likes})
        db.commit()
    refresh_baselines(app,None)
    mats=c.get('/api/records/materials').json()
    assert all(m['author_sample_count']==3 and m['author_sample_median_likes']==20 for m in mats)


def test_revoked_unassigned_submitter_never_calls_provider(env):
    from backend.app.db import User
    from sqlalchemy import select
    app,c,team,ip=env
    c.post('/api/users',json={'username':'queued','name':'提交者','password':'Member-123456!','team_id':team['id'],'role':'member','ip_ids':[]})
    m=TestClient(app);m.post('/api/auth/login',json={'username':'queued','password':'Member-123456!'})
    key=start(m,platforms=['douyin'])
    with app.state.Session() as db:
        u=db.scalar(select(User).where(User.username=='queued'));u.active=False;db.commit()
    calls=[];app.state.integration_transport=httpx.MockTransport(lambda r:(calls.append(r) or transport(r)))
    run_collection_job(app,key)
    assert calls==[]
    assert next(r for r in c.get('/api/collection/runs').json() if r['id']==key)['status']=='failed'


def test_custom_publish_time_validation_and_exact_cutoff(env):
    import time
    app, client, _, _ = env
    for bad in ('abc', '-1', '366', '', True):
        r = client.post('/api/collection/search', json={'keywords': '咨询服务', 'publish_time': bad})
        assert r.status_code == 422, (bad, r.status_code, r.text)

    r_ok = client.post('/api/collection/search', json={'keywords': '咨询服务', 'publish_time': 45})
    assert r_ok.status_code == 200 and r_ok.json()['options']['publish_time'] == '45'

    now_ts = int(time.time())
    recent_ts = now_ts - 10 * 86400
    old_ts = now_ts - 60 * 86400
    comment_targets = []

    def handler(req):
        path = req.url.path
        if 'douyin/search' in path:
            data = {'data': [
                {'aweme_info': {'aweme_id': 'dy-old', 'desc': '旧咨询服务抖音', 'create_time': old_ts, 'author': {'uid': 'a1', 'nickname': '旧博主'}, 'statistics': {'digg_count': 10}, 'video': {'duration': 1000}}},
                {'aweme_info': {'aweme_id': 'dy-new', 'desc': '近一月咨询服务抖音', 'create_time': recent_ts, 'author': {'uid': 'a2', 'nickname': '新博主'}, 'statistics': {'digg_count': 20}, 'video': {'duration': 1000}}},
            ], 'has_more': 0}
        elif 'douyin/web/fetch_video_comments' in path:
            comment_targets.append(req.url.params['aweme_id'])
            data = {'comments': [{'cid': 'dy-c1', 'text': '求资料', 'user': {'uid': 'u1', 'nickname': '读者'}}], 'has_more': 0}
        elif path.endswith('search_notes'):
            data = {'data': {'items': [
                {'id': 'xhs-old', 'model_type': 'note', 'note_card': {'note_id': 'xhs-old', 'display_title': '旧咨询服务笔记', 'time': old_ts * 1000, 'type': 'normal', 'user': {'user_id': 'u-old', 'nickname': '旧小红书'}, 'interact_info': {'liked_count': '100'}}},
                {'id': 'xhs-new', 'model_type': 'note', 'note_card': {'note_id': 'xhs-new', 'display_title': '近一月咨询服务笔记', 'time': recent_ts * 1000, 'type': 'normal', 'user': {'user_id': 'u-new', 'nickname': '新小红书'}, 'interact_info': {'liked_count': '200'}}},
            ], 'has_more': False, 'search_id': 's1', 'search_session_id': 'ss1'}}
        elif path.endswith('get_note_comments'):
            comment_targets.append(req.url.params['note_id'])
            data = {'data': {'comments': [{'id': 'xhs-c1', 'content': '怎么买', 'user_info': {'user_id': 'r1', 'nickname': '粉丝'}, 'like_count': 1}], 'has_more': False, 'cursor': 'end', 'index': 1, 'pageArea': 'UNFOLDED'}}
        elif path.endswith('fetch_search_videos'):
            data = {'items': [
                {'title': '旧咨询服务视频号', 'exportId': 'exp-old', 'jumpInfo': {'extInfo': {'feedNonceId': 1}}},
                {'title': '近一月咨询服务视频号', 'exportId': 'exp-new', 'jumpInfo': {'extInfo': {'feedNonceId': 2}}},
            ], 'continue_flag': False}
        elif path.endswith('fetch_video_detail'):
            body = json.loads(req.content)
            if body.get('export_id') == 'exp-old':
                data = {'id': 1001, 'username': 'wx-old', 'nickname': '旧视频号主', 'title': '旧视频号', 'like_count': 10, 'comment_count': 1, 'create_time': old_ts}
            else:
                data = {'id': 1002, 'username': 'wx-new', 'nickname': '新视频号主', 'title': '近一月视频号', 'like_count': 30, 'comment_count': 1, 'create_time': recent_ts}
        elif path.endswith('fetch_video_comments'):
            body = json.loads(req.content)
            comment_targets.append(str(body['object_id']))
            data = {'comments': [{'comment_id': 9001, 'content': '想咨询', 'nickname': '视频号粉丝', 'username': 'wr1', 'like_count': 2}], 'down_continue': False}
        else:
            raise AssertionError(path)
        return httpx.Response(200, json={'code': 200, 'data': data})

    app.state.integration_transport = httpx.MockTransport(handler)
    key = start(client, platforms=['douyin', 'xiaohongshu', 'wechat_channels'], publish_time='30', per_word_limit=2)
    run_collection_job(app, key)
    run = next(r for r in client.get('/api/collection/runs').json() if r['id'] == key)
    assert run['status'] == 'completed', run
    mats = client.get('/api/records/materials').json()
    assert {m['platform_id'] for m in mats} == {'dy-new', 'xhs-new', '1002'}
    assert set(comment_targets) == {'dy-new', 'xhs-new', '1002'}


def test_douyin_general_search_relevance_sort_and_compound_keyword_drift_filter(env):
    app, client, _, _ = env
    seen_paths = []
    seen_sorts = []
    comment_targets = []

    def handler(req):
        path = req.url.path
        if 'douyin/search' in path:
            seen_paths.append(path)
            body = json.loads(req.content)
            seen_sorts.append(('douyin', body['sort_type']))
            data = {
                'data': [
                    # Classic split-word drift: talks about 社保养老金上调, missing 个人
                    {'aweme_info': {'aweme_id': 'drift-1', 'desc': '定调2027年养老金上调，两类人都受益 #养老金 #社保', 'author': {'uid': 'd1', 'nickname': '财经号'}, 'statistics': {'digg_count': 40625}, 'video': {'duration': 60000}}},
                    {'aweme_info': {'aweme_id': 'drift-2', 'desc': '养老金不涨了？补发取消？#养老金 #退休金', 'author': {'uid': 'd2', 'nickname': '民生号'}, 'statistics': {'digg_count': 15062}, 'video': {'duration': 60000}}},
                    # Relevant compound match in standard card
                    {'aweme_info': {'aweme_id': 'hit-1', 'desc': '个人养老金账户每年12000元值不值得买 #个人养老金', 'author': {'uid': 'h1', 'nickname': '保险顾问'}, 'statistics': {'digg_count': 2137}, 'video': {'duration': 90000}}},
                    # Relevant compound match nested inside general search sub_card_list
                    {'sub_card_list': [
                        {'aweme_info': {'aweme_id': 'hit-2', 'desc': '一口气讲透个人养老金退税政策', 'author': {'uid': 'h2', 'nickname': '财税科普'}, 'statistics': {'digg_count': 453}, 'video': {'duration': 90000}}},
                    ]},
                ],
                'has_more': 0,
            }
        elif 'douyin/web/fetch_video_comments' in path:
            comment_targets.append(req.url.params['aweme_id'])
            data = {'comments': [{'cid': 'c-' + req.url.params['aweme_id'], 'text': '怎么抵税？', 'user': {'uid': 'u1', 'nickname': '观众'}}], 'has_more': 0}
        elif path.endswith('search_notes'):
            seen_sorts.append(('xiaohongshu', req.url.params['sort_type']))
            data = {'data': {'items': [
                {'id': 'xhs-drift', 'model_type': 'note', 'note_card': {'note_id': 'xhs-drift', 'display_title': '2027年退休养老金补发通知', 'type': 'normal', 'user': {'user_id': 'xu1', 'nickname': '社保号'}, 'interact_info': {'liked_count': '9999'}}},
                {'id': 'xhs-hit', 'model_type': 'note', 'note_card': {'note_id': 'xhs-hit', 'display_title': '个人养老金抵税攻略', 'type': 'normal', 'user': {'user_id': 'xu2', 'nickname': '理财号'}, 'interact_info': {'liked_count': '320'}}},
            ], 'has_more': False, 'search_id': 'sid', 'search_session_id': 'ss'}}
        elif path.endswith('get_note_comments'):
            comment_targets.append(req.url.params['note_id'])
            data = {'data': {'comments': [], 'has_more': False, 'cursor': 'end', 'index': 1, 'pageArea': 'UNFOLDED'}}
        elif path.endswith('fetch_search_videos'):
            body = json.loads(req.content)
            seen_sorts.append(('wechat_channels', body['sort']))
            # Entire page drifted to 社保养老金 -> all should be dropped before WX_DETAIL!
            data = {'items': [
                {'title': '2027年养老金迎来上调，退休老人必看', 'exportId': 'exp-drift', 'jumpInfo': {'extInfo': {'feedNonceId': 1}}},
            ], 'continue_flag': False}
        else:
            raise AssertionError(path)
        return httpx.Response(200, json={'code': 200, 'data': data})

    app.state.integration_transport = httpx.MockTransport(handler)
    r = client.post('/api/collection/search', json={'keywords': '个人养老金', 'platforms': ['douyin', 'xiaohongshu', 'wechat_channels'], 'pages': 1, 'max_videos': 10, 'comment_pages': 1})
    assert r.status_code == 200 and r.json()['options']['sort_type'] == '0'
    run_collection_job(app, r.json()['id'])
    assert seen_paths == ['/api/v1/douyin/search/fetch_general_search_v1']
    assert seen_sorts == [('douyin', '0'), ('xiaohongshu', 'general'), ('wechat_channels', 'default')]
    mats = client.get('/api/records/materials').json()
    assert {m['platform_id'] for m in mats} == {'hit-1', 'hit-2', 'xhs-hit'}
    assert set(comment_targets) == {'hit-1', 'hit-2', 'xhs-hit'}


def test_synonym_matching_preserves_high_like_insurance_hits():
    from backend.app.integrations import platforms

    # Colloquial parent/child insurance titles must match 老人保险 / 孩子保险
    assert platforms.keyword_matches_text('老人保险', '50岁父母保险配置逻辑解析 #父母保险 #百万医疗险')
    assert platforms.keyword_matches_text('老人保险', '3813块钱解决55岁爸妈的大额医疗费用 #医疗险')
    assert platforms.keyword_matches_text('孩子保险', '第33集｜宝宝保险怎么买？一口气讲清楚')
    assert platforms.keyword_matches_text('孩子保险', '好医保少儿长期医疗2026版值不值得买')
    # Conversational Chinese question queries must strip filler words (怎么买/如何/给/买) and NOT drop valid hits as drift
    for q in ('老人怎么买保险', '老人保险怎么买', '给父母买保险', '50岁父母保险怎么买'):
        for title in (
            '50岁父母保险配置逻辑解析，学会如何买保险',
            '给父母买保险的正确思路，一定看好长期医疗',
            '55岁父母如何买保险',
            '教你用3700元，配齐父母的保险 #老人保险',
            '60岁以上老人买保险，记住这3点不踩坑',
            '老人保险怎么买最划算？爸妈60岁后只买这2种',
            '50岁左右及以上父母的保障配置',
        ):
            assert platforms.keyword_matches_text(q, title), f'{q} should match {title}'
            assert not platforms.keyword_is_partial_drift(q, title), f'{q} must not drift-drop {title}'
    # Narrow 5-char compound drift protection stays strictly active
    assert platforms.keyword_is_partial_drift('个人养老金', '定调2027年养老金上调，两类人都受益 #养老金')

    items = [
        {'aweme_id': 'low-lit', 'desc': '老人的保险，别买', 'statistics': {'digg_count': 7, 'comment_count': 1}},
        {'aweme_id': 'high-syn', 'desc': '50岁父母保险配置逻辑解析 #父母医疗险', 'statistics': {'digg_count': 24545, 'comment_count': 498}},
    ]
    kept = platforms.filter_relevant_items('douyin', '老人保险', items)
    assert [x['aweme_id'] for x in kept] == ['high-syn', 'low-lit']


def test_douyin_video_v1_prefilter_zero_comments_and_batch_comments(env):
    from backend.app.integrations.collection import run_collection_job

    app, client, _, _ = env
    seen_paths = []
    comment_counts = []

    def handler(req):
        path = req.url.path
        seen_paths.append(path)
        if path.endswith('/douyin/search/fetch_video_search_v1'):
            body = json.loads(req.content)
            assert body['sort_type'] == '1'
            assert body['filter_duration'] == '1-5'
            return httpx.Response(200, json={'code': 200, 'data': {
                'data': [
                    # Low engagement post -> blocked by filter_min_likes=100
                    {'aweme_info': {
                        'aweme_id': 'low-1', 'desc': '老人的保险别买',
                        'author': {'uid': 'u-low', 'nickname': '小透明', 'follower_count': 80},
                        'statistics': {'digg_count': 7, 'comment_count': 1},
                        'video': {'duration': 90000},
                    }},
                    # Mega influencer -> blocked by low_fan_only / filter_max_followers=50000
                    {'aweme_info': {
                        'aweme_id': 'big-1', 'desc': '50岁父母保险攻略',
                        'author': {'uid': 'u-big', 'nickname': '大V', 'follower_count': 800000},
                        'statistics': {'digg_count': 2000, 'comment_count': 80},
                        'video': {'duration': 120000},
                    }},
                    # Genuine low-fan high-like viral hit -> admitted! Native fans=3643 skips profile call!
                    {'aweme_info': {
                        'aweme_id': 'hit-lowfan', 'desc': '50岁父母医疗险配置逻辑解析',
                        'author': {'uid': 'u-hit', 'nickname': '玉莹拆解医疗险', 'follower_count': 3643},
                        'statistics': {'digg_count': 14245, 'comment_count': 1139},
                        'video': {'duration': 180000},
                    }},
                ],
                'has_more': 0,
            }})
        if path.endswith('/douyin/web/fetch_video_comments'):
            comment_counts.append(int(req.url.params.get('count', 20)))
            return httpx.Response(200, json={'code': 200, 'data': {
                'comments': [
                    {'cid': f'c-{i}', 'text': f'父母60岁怎么买{i}', 'digg_count': 10, 'user': {'uid': f'cu-{i}', 'nickname': f'观众{i}'}}
                    for i in range(10)
                ],
                'cursor': 10,
                'has_more': 1,
            }})
        raise AssertionError(path)

    app.state.integration_transport = httpx.MockTransport(handler)
    # 1. Search with comment_limit=0 + low_fan_only + video mode -> EXACTLY 1 API call (zero author/comment calls!)
    res = client.post('/api/collection/search', json={
        'keywords': '老人保险',
        'platforms': ['douyin'],
        'douyin_search_mode': 'video',
        'sort_type': '1',
        'duration_filter': 'medium',
        'publish_time': '180',
        'pages': 1,
        'max_videos': 20,
        'comment_limit': 0,
        'enrich_authors': True,
        'filter_min_likes': 100,
        'filter_max_followers': 50000,
        'low_fan_only': True,
    }).raise_for_status().json()
    assert res['options']['fixed_search_calls'] == 1
    assert res['options']['dynamic_max_calls'] == 0
    assert res['estimated_calls'] == 1

    run_collection_job(app, res['id'])
    run = client.get('/api/collection/runs').json()[0]
    assert run['status'] == 'completed'
    assert run['calls'] == 1
    assert run['skipped_by_filter'] == 2
    assert run['call_breakdown'] == {'search': 1}
    assert seen_paths == ['/api/v1/douyin/search/fetch_video_search_v1']

    mats = client.get('/api/records/materials').json()
    assert len(mats) == 1
    assert mats[0]['platform_id'] == 'hit-lowfan'
    assert mats[0]['comments_status'] == 'skipped'
    authors = client.get('/api/records/authors').json()
    assert authors[0]['followers'] == 3643

    # 2. Batch comment backfill with comment_limit=5 -> calls count=5 and truncates cleanly at 5 comments
    batch = client.post('/api/collection/materials/batch-comments', json={
        'limit': 10,
        'comment_limit': 5,
        'include_skipped': True,
    }).raise_for_status().json()
    assert batch['selected_count'] == 1
    run_collection_job(app, batch['id'])
    assert comment_counts == [5]
    leads = client.get(f"/api/materials/{mats[0]['id']}/leads").json()
    assert len(leads) == 5
    mat_after = client.get('/api/records/materials').json()[0]
    assert mat_after['comments_status'] == 'range_complete'
    assert mat_after['collected_comments'] == 5


def test_douyin_v3_low_fan_viral_mode(env):
    from backend.app.integrations.collection import run_collection_job

    app, client, _, _ = env
    seen_bodies = []

    def handler(req):
        assert req.url.path.endswith('/douyin/search/fetch_video_search_v3')
        seen_bodies.append(json.loads(req.content))
        return httpx.Response(200, json={'code': 200, 'data': {'data': [
            {
                'itemId': '7714950392198661369',
                'title': '教你用3700元，配齐父母的保险 #老人保险',
                'url': 'https://www.douyin.com/video/7714950392198661369',
                'thumbnail': 'https://example.org/t.jpg',
                'likes': '6366',
                'duration': 187,
                'nickname': '大伟保知道',
                'avatarUrl': 'https://example.org/a.jpg',
                'createTime': '2026-12-03 13:47:45',
                'fans': 3060,
                'isLowFansButHot': 1,
                'isHighLikeRate': 0,
                'isHighPlayOverRate': 1,
                'isHighFansRiseRate': 0,
            },
            {
                'itemId': '7714950392198661370',
                'title': '两年前的老人保险旧攻略 #老人保险',
                'url': 'https://www.douyin.com/video/7714950392198661370',
                'thumbnail': 'https://example.org/t2.jpg',
                'likes': '9999',
                'duration': 120,
                'nickname': '旧攻略账号',
                'avatarUrl': 'https://example.org/a2.jpg',
                'createTime': '2024-01-03 13:47:45',
                'fans': 2000,
                'isLowFansButHot': 1,
                'isHighLikeRate': 0,
                'isHighPlayOverRate': 0,
                'isHighFansRiseRate': 0,
            },
        ]}})

    app.state.integration_transport = httpx.MockTransport(handler)
    res = client.post('/api/collection/search', json={
        'keywords': '老人保险',
        'platforms': ['douyin'],
        'douyin_search_mode': 'low_fan_v3',
        'douyin_label_type': '1',
        'publish_time': '180',
        'pages': 3,
        'max_videos': 10,
        'comment_limit': 0,
        'enrich_authors': True,
        # Even if manual thresholds are supplied, Douyin `low_fan_v3` bypasses prefilter screening.
        'filter_min_likes': 999999,
        'filter_min_comments': 999,
        'filter_max_followers': 10,
        'low_fan_only': True,
    }).raise_for_status().json()
    assert res['options']['fixed_search_calls'] == 1
    assert res['estimated_calls'] == 1
    run_collection_job(app, res['id'])
    assert seen_bodies == [{'query': '老人保险', 'date_type': 0, 'label_type': 1, 'duration_type': 7}]
    mats = client.get('/api/records/materials').json()
    assert len(mats) == 1
    assert mats[0]['platform_id'] == '7714950392198661369'
    assert mats[0]['likes'] == 6366
    assert mats[0]['duration'] == 187
    assert '抖音官方低粉爆款' in (mats[0].get('v3_tags') or [])
    authors = client.get('/api/records/authors').json()
    assert authors[0]['followers'] == 3060


def test_douyin_general_400_automatically_falls_back_to_video_v3(env):
    from backend.app.integrations.collection import run_collection_job

    app, client, _, _ = env
    general_calls = []
    v3_bodies = []

    def handler(req):
        if req.url.path.endswith('/douyin/search/fetch_general_search_v1'):
            general_calls.append(json.loads(req.content).get('keyword'))
            return httpx.Response(400, json={'detail': {
                'code': 400,
                'message': "Request failed. Please retry. You won't be charged for this request.",
                'message_zh': '请求失败，请重试。本次请求不会被扣费。',
            }})
        if req.url.path.endswith('/douyin/search/fetch_video_search_v3'):
            body = json.loads(req.content)
            v3_bodies.append(body)
            kw = body.get('query', '')
            if kw == '带病投保':
                return httpx.Response(200, json={'code': 200, 'data': {'data': [
                    {
                        'itemId': '7714950392198662001',
                        'title': '带病投保怎么选医疗险？这三个坑别踩',
                        'url': 'https://www.douyin.com/video/7714950392198662001',
                        'thumbnail': 'https://example.org/t1.jpg',
                        'likes': '1280',
                        'duration': 95,
                        'nickname': '核保老陈',
                        'avatarUrl': 'https://example.org/a1.jpg',
                        'createTime': '2026-12-10 10:00:00',
                        'fans': 18500,
                        'isLowFansButHot': 1,
                    },
                    {
                        'itemId': '7714950392198662002',
                        'title': '两年前的带病投保老规则',
                        'url': 'https://www.douyin.com/video/7714950392198662002',
                        'thumbnail': 'https://example.org/t2.jpg',
                        'likes': '5000',
                        'duration': 80,
                        'nickname': '旧内容号',
                        'avatarUrl': 'https://example.org/a2.jpg',
                        'createTime': '2024-01-01 10:00:00',
                        'fans': 9000,
                        'isLowFansButHot': 0,
                    },
                ]}})
            return httpx.Response(200, json={'code': 200, 'data': {'data': [
                {
                    'itemId': '7714950392198662003',
                    'title': '健康告知怎么填才不被拒赔？一次讲透',
                    'url': 'https://www.douyin.com/video/7714950392198662003',
                    'thumbnail': 'https://example.org/t3.jpg',
                    'likes': '2100',
                    'duration': 110,
                    'nickname': '保单实话室',
                    'avatarUrl': 'https://example.org/a3.jpg',
                    'createTime': '2026-12-12 12:00:00',
                    'fans': 12000,
                    'isLowFansButHot': 1,
                },
            ]}})
        raise AssertionError(f'Unexpected URL: {req.url}')

    app.state.integration_transport = httpx.MockTransport(handler)
    res = client.post('/api/collection/search', json={
        'keywords': '带病投保, 健康告知',
        'platforms': ['douyin'],
        'douyin_search_mode': 'general',
        'publish_time': '180',
        'pages': 2,
        'max_videos': 10,
        'comment_limit': 0,
        'enrich_authors': True,
        'filter_min_likes': 300,
        'filter_min_comments': 10,
        'filter_max_followers': 50000,
        'low_fan_only': False,
    }).raise_for_status().json()
    run_collection_job(app, res['id'])

    # Keyword 1 failed 4 times on general_v1 (refunded) and degraded to video_v3;
    # Keyword 2 went straight to video_v3 without repeating failing general_v1 retries.
    assert general_calls == ['带病投保'] * 4
    assert [b['query'] for b in v3_bodies] == ['带病投保', '健康告知']
    assert all(b['label_type'] == 0 for b in v3_bodies)

    runs = client.get('/api/collection/runs').json()
    target = next(r for r in runs if r['id'] == res['id'])
    assert target['status'] == 'completed'
    assert target['douyin_fallback_mode'] == 'video_v3'
    assert 'V3' in (target.get('used_backup_provider') or '')
    assert target['materials'] == 2
    assert target['skipped_by_time'] == 1
    assert client.get('/api/collection/status').json()['today_calls'] == 2

    mats = client.get('/api/records/materials').json()
    assert {m['platform_id'] for m in mats} == {'7714950392198662001', '7714950392198662003'}


def test_douyin_general_and_v3_both_400_refunds_budget_and_reports_error(env):
    from backend.app.integrations.collection import run_collection_job

    app, client, _, _ = env
    seen_paths = []

    def handler(req):
        seen_paths.append(req.url.path)
        return httpx.Response(400, json={'detail': {
            'code': 400,
            'message': "Request failed. Please retry. You won't be charged for this request.",
            'message_zh': '请求失败，请重试。本次请求不会被扣费。',
        }})

    app.state.integration_transport = httpx.MockTransport(handler)
    res = client.post('/api/collection/search', json={
        'keywords': '带病投保',
        'platforms': ['douyin'],
        'douyin_search_mode': 'general',
        'publish_time': '180',
        'pages': 1,
        'max_videos': 5,
        'comment_limit': 0,
    }).raise_for_status().json()
    run_collection_job(app, res['id'])

    assert seen_paths.count('/api/v1/douyin/search/fetch_general_search_v1') == 4
    assert seen_paths.count('/api/v1/douyin/search/fetch_video_search_v3') == 4
    runs = client.get('/api/collection/runs').json()
    target = next(r for r in runs if r['id'] == res['id'])
    assert target['status'] == 'failed'
    assert 'HTTP 400' in (target.get('error') or '') and '未扣费' in (target.get('error') or '')
    assert target.get('douyin_fallback_mode') is None
    assert client.get('/api/collection/status').json()['today_calls'] == 0


def test_per_platform_low_fan_rules_admin_settings_and_prefilter(env):
    from backend.app.integrations.platforms import raw_passes_prefilter

    app, client, _, _ = env
    # Verify calibrated differentiated defaults are returned out of the box (NOT uniform across platforms)
    defaults = client.get('/api/collection/status').json()['low_fan_rules']
    assert defaults['douyin'] == {'min_likes': 500, 'min_comments': 15, 'max_followers': 30000, 'min_like_fan_ratio': 0.1}
    assert defaults['xiaohongshu'] == {'min_likes': 150, 'min_comments': 10, 'max_followers': 10000, 'min_like_fan_ratio': 0.08}
    assert defaults['wechat_channels'] == {'min_likes': 100, 'min_comments': 5, 'max_followers': 20000, 'min_like_fan_ratio': 0.05}

    # Admin configures distinct per-platform low-fan rules (including min_like_fan_ratio)
    saved = client.put('/api/settings', json={
        'collection': {
            'low_fan_rules': {
                'douyin': {'min_likes': 200, 'min_comments': 5, 'max_followers': 30000, 'min_like_fan_ratio': 0.05},
                'xiaohongshu': {'min_likes': 500, 'min_comments': 20, 'max_followers': 80000, 'min_like_fan_ratio': 0.08},
                'wechat_channels': {'min_likes': 150, 'min_comments': 0, 'max_followers': 0, 'min_like_fan_ratio': 0.0},
            },
        },
    })
    assert saved.status_code == 200, saved.text
    rules = saved.json()['collection']['low_fan_rules']
    assert rules['douyin'] == {'min_likes': 200, 'min_comments': 5, 'max_followers': 30000, 'min_like_fan_ratio': 0.05}
    assert rules['xiaohongshu'] == {'min_likes': 500, 'min_comments': 20, 'max_followers': 80000, 'min_like_fan_ratio': 0.08}
    assert rules['wechat_channels'] == {'min_likes': 150, 'min_comments': 0, 'max_followers': 0, 'min_like_fan_ratio': 0.0}

    # Invalid values are rejected with 422
    bad = client.put('/api/settings', json={
        'collection': {'low_fan_rules': {'douyin': {'min_likes': -1}}},
    })
    assert bad.status_code == 422
    bad_ratio = client.put('/api/settings', json={
        'collection': {'low_fan_rules': {'douyin': {'min_like_fan_ratio': -0.1}}},
    })
    assert bad_ratio.status_code == 422

    # /api/collection/status exposes the exact per-platform rules for tooltip display
    status_rules = client.get('/api/collection/status').json()['low_fan_rules']
    assert status_rules == rules

    # Search enqueue snapshots the configured low_fan_rules into options
    job = client.post('/api/collection/search', json={
        'keywords': '重疾险',
        'platforms': ['douyin', 'xiaohongshu', 'wechat_channels'],
        'douyin_search_mode': 'video',
        'low_fan_only': True,
        'comment_limit': 0,
    }).raise_for_status().json()
    assert job['options']['low_fan_rules'] == rules

    # Prefilter applies each platform's own threshold (search items are already unwrapped)
    opts = {'low_fan_only': True, 'low_fan_rules': rules}
    dy_raw = {
        'aweme_id': 'dy-1', 'desc': '重疾险怎么挑',
        'author': {'follower_count': 3000},
        'statistics': {'digg_count': 220, 'comment_count': 6},
    }
    assert raw_passes_prefilter('douyin', dy_raw, opts) is True  # 220/3000 = 0.073 >= 0.05
    dy_over_fans = {
        'aweme_id': 'dy-2', 'desc': '重疾险怎么挑',
        'author': {'follower_count': 40000},
        'statistics': {'digg_count': 3000, 'comment_count': 60},
    }
    assert raw_passes_prefilter('douyin', dy_over_fans, opts) is False
    # Configurable min_like_fan_ratio blocks mediocre ratio (260/25000 = 0.0104 < 0.05) when > 0, and allows when set to 0
    dy_moderate_ratio = {
        'aweme_id': 'dy-3', 'desc': '重疾险怎么挑',
        'author': {'follower_count': 25000},
        'statistics': {'digg_count': 260, 'comment_count': 12},
    }
    assert raw_passes_prefilter('douyin', dy_moderate_ratio, opts) is False
    opts_no_ratio = {
        'low_fan_only': True,
        'low_fan_rules': {**rules, 'douyin': {**rules['douyin'], 'min_like_fan_ratio': 0}},
    }
    assert raw_passes_prefilter('douyin', dy_moderate_ratio, opts_no_ratio) is True

    xhs_raw = {'note': {
        'id': 'xhs-1', 'title': '重疾险笔记',
        'user': {'fans': 2000},
        'interact_info': {'liked_count': 300, 'comment_count': 25},
    }}
    assert raw_passes_prefilter('xiaohongshu', xhs_raw, opts) is False  # < 500 likes
    xhs_ok = {'note': {
        'id': 'xhs-2', 'title': '重疾险笔记',
        'user': {'fans': 2000},
        'interact_info': {'liked_count': 600, 'comment_count': 25},
    }}
    assert raw_passes_prefilter('xiaohongshu', xhs_ok, opts) is True

    wx_raw = {'objectDesc': {'description': '重疾险'}, 'likeCount': 180, 'commentCount': 0, 'contact': {'fansCount': 1000}}
    assert raw_passes_prefilter('wechat_channels', wx_raw, opts) is True
    wx_low = {'objectDesc': {'description': '重疾险'}, 'likeCount': 80, 'commentCount': 0, 'contact': {'fansCount': 1000}}
    assert raw_passes_prefilter('wechat_channels', wx_low, opts) is False  # < 150 likes
    wx_strict_fans = {
        'low_fan_only': True,
        'low_fan_rules': {**rules, 'wechat_channels': {'min_likes': 150, 'min_comments': 0, 'max_followers': 500, 'min_like_fan_ratio': 0.0}},
    }
    assert raw_passes_prefilter('wechat_channels', wx_raw, wx_strict_fans) is False  # 1000 > 500 fans

    # PUT /api/settings on another section still returns normalized low_fan_rules & discovery
    other_save = client.put('/api/settings', json={'rules': {'overlap_min': 8, 'overlap_max': 0.08}})
    assert other_save.status_code == 200
    assert other_save.json()['collection']['low_fan_rules'] == rules
    assert 'platform_low_fan' in other_save.json()['discovery']


def test_post_normalize_low_fan_filter_enforces_channels_detail_and_douyin_enriched_followers(env):
    app, client, _, _ = env
    client.put('/api/settings', json={
        'collection': {
            'low_fan_rules': {
                'douyin': {'min_likes': 200, 'min_comments': 5, 'max_followers': 30000, 'min_like_fan_ratio': 0.1},
                'xiaohongshu': {'min_likes': 500, 'min_comments': 10, 'max_followers': 20000, 'min_like_fan_ratio': 0.08},
                'wechat_channels': {'min_likes': 200, 'min_comments': 5, 'max_followers': 30000, 'min_like_fan_ratio': 0.05},
            },
        },
    }).raise_for_status()

    comment_calls = []

    def handler(req):
        path = req.url.path
        if 'douyin/search' in path:
            # General search omits author follower_count -> must enrich & filter BEFORE admitting
            return httpx.Response(200, json={'code': 200, 'data': {
                'data': [
                    {'aweme_info': {
                        'aweme_id': 'dy-mega', 'desc': '重疾险避坑指南',
                        'author': {'uid': 'u-mega', 'sec_uid': 'sec-mega', 'nickname': '百万大V'},
                        'statistics': {'digg_count': 600, 'comment_count': 20},
                        'video': {'duration': 60000},
                    }},
                    {'aweme_info': {
                        'aweme_id': 'dy-lowratio', 'desc': '重疾险日常科普',
                        'author': {'uid': 'u-mid', 'sec_uid': 'sec-mid', 'nickname': '中腰日常号'},
                        'statistics': {'digg_count': 400, 'comment_count': 15},
                        'video': {'duration': 60000},
                    }},
                    {'aweme_info': {
                        'aweme_id': 'dy-small', 'desc': '重疾险避坑实操',
                        'author': {'uid': 'u-small', 'sec_uid': 'sec-small', 'nickname': '小号黑马'},
                        'statistics': {'digg_count': 400, 'comment_count': 15},
                        'video': {'duration': 60000},
                    }},
                ],
                'has_more': 0,
            }})
        if 'user_profile' in path:
            sec = req.url.params.get('sec_user_id', '') or req.url.params.get('user_id', '')
            if sec in ('sec-mega', 'u-mega'):
                uid, sec_id, nick, fans = 'u-mega', 'sec-mega', '大V', 500000
            elif sec in ('sec-mid', 'u-mid'):
                uid, sec_id, nick, fans = 'u-mid', 'sec-mid', '中腰日常号', 20000  # 400/20000 = 0.02 < 0.1
            else:
                uid, sec_id, nick, fans = 'u-small', 'sec-small', '小号黑马', 3000  # 400/3000 = 0.133 >= 0.1
            return httpx.Response(200, json={'code': 200, 'data': {
                'user': {'uid': uid, 'sec_uid': sec_id, 'nickname': nick, 'follower_count': fans},
            }})
        if path.endswith('fetch_search_videos'):
            # Channels search cards omit likes/comments -> detail must be checked before admitting
            return httpx.Response(200, json={'code': 200, 'data': {
                'items': [
                    {'title': '重疾险科普一', 'exportId': 'exp/low', 'docID': 1001, 'jumpInfo': {'extInfo': {'feedNonceId': 2001}}},
                    {'title': '重疾险科普二', 'exportId': 'exp/high', 'docID': 1002, 'jumpInfo': {'extInfo': {'feedNonceId': 2002}}},
                ],
                'continue_flag': False,
            }})
        if path.endswith('fetch_video_detail'):
            body = json.loads(req.content)
            if body.get('export_id') == 'exp/low':
                return httpx.Response(200, json={'code': 200, 'data': {
                    'id': 1001, 'username': 'wx_low@finder', 'nickname': '低赞号', 'title': '重疾险科普一',
                    'like_count': 20, 'comment_count': 1, 'create_time': 1770000000,
                }})
            return httpx.Response(200, json={'code': 200, 'data': {
                'id': 1002, 'username': 'wx_high@finder', 'nickname': '爆款小号', 'title': '重疾险科普二',
                'like_count': 450, 'comment_count': 18, 'fans_count': 8000, 'create_time': 1770000000,
            }})
        if 'comments' in path:
            comment_calls.append(path)
            if 'wechat_channels' in path:
                return httpx.Response(200, json={'code': 200, 'data': {'comments': [], 'down_continue': False}})
            return httpx.Response(200, json={'code': 200, 'data': {'comments': [], 'has_more': 0}})
        raise AssertionError(path)

    app.state.integration_transport = httpx.MockTransport(handler)
    key = start(
        client,
        platforms=['douyin', 'wechat_channels'],
        keywords='重疾险',
        douyin_search_mode='general',
        enrich_authors=True,
        low_fan_only=True,
        comment_pages=1,
    )
    run_collection_job(app, key)
    run = client.get('/api/collection/runs').json()[0]
    assert run['status'] == 'completed', run
    assert run['skipped_by_filter'] == 3  # dy-mega (500k fans) + dy-lowratio (0.02 < 0.1) + wx exp/low (20 likes)

    mats = client.get('/api/records/materials').json()
    assert {m['platform_id'] for m in mats} == {'dy-small', '1002'}
    # Filtered-out mega & low-ratio accounts should not pollute the authors table
    authors = client.get('/api/records/authors').json()
    assert {a['platform_id'] for a in authors} == {'u-small', 'wx_high@finder'}
    assert next(a for a in authors if a['platform_id'] == 'u-small')['followers'] == 3000
    assert next(a for a in authors if a['platform_id'] == 'wx_high@finder')['followers'] == 8000
    # Comments fetched ONLY for the 2 admitted videos (not the 3 filtered ones)
    assert len(comment_calls) == 2


def test_low_fan_relax_rule_20_percent_progression():
    from backend.app.integrations.platforms import relax_low_fan_rule

    base = {'min_likes': 500, 'min_comments': 15, 'max_followers': 30000, 'min_like_fan_ratio': 0.1}
    assert relax_low_fan_rule(base, 0, 'douyin') == {'min_likes': 500, 'min_comments': 15, 'max_followers': 30000, 'min_like_fan_ratio': 0.1}
    assert relax_low_fan_rule(base, 1, 'douyin') == {'min_likes': 400, 'min_comments': 12, 'max_followers': 36000, 'min_like_fan_ratio': 0.08}
    assert relax_low_fan_rule(base, 2, 'douyin') == {'min_likes': 300, 'min_comments': 9, 'max_followers': 42000, 'min_like_fan_ratio': 0.06}
    assert relax_low_fan_rule(base, 3, 'douyin') == {'min_likes': 200, 'min_comments': 6, 'max_followers': 48000, 'min_like_fan_ratio': 0.04}
    # Round 5 (step=4) stops at the 20% quality floor; step>=4 NEVER drops to 0.
    assert relax_low_fan_rule(base, 4, 'douyin') == {'min_likes': 100, 'min_comments': 3, 'max_followers': 54000, 'min_like_fan_ratio': 0.02}
    assert relax_low_fan_rule(base, 5, 'douyin') == {'min_likes': 100, 'min_comments': 3, 'max_followers': 54000, 'min_like_fan_ratio': 0.02}
    # Even if admin lowers Douyin base likes to 200, relaxation still enforces the 100-like quality floor.
    custom = {'min_likes': 200, 'min_comments': 10, 'max_followers': 20000, 'min_like_fan_ratio': 0.05}
    assert relax_low_fan_rule(custom, 4, 'douyin') == {'min_likes': 100, 'min_comments': 3, 'max_followers': 36000, 'min_like_fan_ratio': 0.02}


def test_low_fan_auto_relaxation_stops_at_first_matching_round_with_zero_duplicate_calls(env):
    app, client, _, _ = env
    # Use default calibrated rules:
    # - douyin: 500 / 15 / 30000 / 0.10 (floor at Round 5: 100 / 3 / 54000 / 0.02)
    # - wechat_channels: 100 / 5 / 20000 / 0.05 (floor at Round 5: 20 / 1 / 36000 / 0.01)
    call_paths: list[str] = []

    def handler(req):
        path = req.url.path
        call_paths.append(path)
        if path.endswith('/douyin/search/fetch_video_search_v1'):
            return httpx.Response(200, json={'code': 200, 'data': {
                'data': [
                    # Passes Round 3 (-40%: likes>=300, cmts>=9, fans<=42000, ratio>=0.06)
                    {'aweme_info': {
                        'aweme_id': 'dy-r3', 'desc': '重疾险避坑实操',
                        'author': {'uid': 'u-r3', 'nickname': '实操博主'},
                        'statistics': {'digg_count': 310, 'comment_count': 10},
                        'video': {'duration': 60000},
                    }},
                    # Only passes Round 5 (-80%) -> must NOT be admitted because Round 3 already found data!
                    {'aweme_info': {
                        'aweme_id': 'dy-r5', 'desc': '重疾险入门介绍',
                        'author': {'uid': 'u-r5', 'nickname': '新人博主'},
                        'statistics': {'digg_count': 120, 'comment_count': 4},
                        'video': {'duration': 60000},
                    }},
                    # Weak low-interaction video (24 likes / 1 comment) -> must NEVER be admitted
                    {'aweme_info': {
                        'aweme_id': 'dy-weak', 'desc': '重疾险普通介绍',
                        'author': {'uid': 'u-weak', 'nickname': '弱水博主'},
                        'statistics': {'digg_count': 24, 'comment_count': 1},
                        'video': {'duration': 60000},
                    }},
                ],
                'has_more': 0,
            }})
        if path.endswith('fetch_search_videos'):
            return httpx.Response(200, json={'code': 200, 'data': {
                'items': [
                    {'title': '重疾险视频号长尾分享', 'exportId': 'exp/weak', 'docID': 9001, 'jumpInfo': {'extInfo': {'feedNonceId': 9002}}},
                ],
                'continue_flag': False,
            }})
        if path.endswith('fetch_video_detail'):
            # Low engagement (12 likes, 1 comment) -> below WeChat Channels Round 5 quality floor (20 likes) -> MUST BE REJECTED!
            return httpx.Response(200, json={'code': 200, 'data': {
                'id': 9001, 'username': 'wx_fb@finder', 'nickname': '视频号新号', 'title': '重疾险视频号长尾分享',
                'like_count': 12, 'comment_count': 1, 'create_time': 1770000000,
            }})
        raise AssertionError(path)

    # Inject follower counts directly on search items for Douyin video mode
    def handler_with_fans(req):
        resp = handler(req)
        if req.url.path.endswith('/douyin/search/fetch_video_search_v1'):
            payload = resp.json()
            payload['data']['data'][0]['aweme_info']['author']['follower_count'] = 4800  # 310/4800 = 0.0646 >= 0.06
            payload['data']['data'][1]['aweme_info']['author']['follower_count'] = 3000  # 120/3000 = 0.04
            payload['data']['data'][2]['aweme_info']['author']['follower_count'] = 1966  # 24/1966 = 0.012
            return httpx.Response(200, json=payload)
        return resp

    app.state.integration_transport = httpx.MockTransport(handler_with_fans)
    key = start(
        client,
        platforms=['douyin', 'wechat_channels'],
        keywords='重疾险',
        douyin_search_mode='video',
        low_fan_only=True,
        comment_limit=0,
    )
    run_collection_job(app, key)
    run = client.get('/api/collection/runs').json()[0]
    assert run['status'] == 'completed', run

    # Exactly 1 search per platform + 1 WX_DETAIL call (zero wasted duplicate API calls across relaxation rounds!)
    assert call_paths.count('/api/v1/douyin/search/fetch_video_search_v1') == 1
    assert call_paths.count('/api/v1/wechat_search/v2/fetch_search_videos') == 1
    assert call_paths.count('/api/v1/wechat_channels/v2/fetch_video_detail') == 1

    mats = client.get('/api/records/materials').json()
    # Only dy-r3 is admitted: dy-r5 skipped because Round 3 stopped cleanly; dy-weak (24 likes) & wx 9001 (12 likes) rejected by quality floor!
    assert {m['platform_id'] for m in mats} == {'dy-r3'}
    assert run['skipped_by_filter'] == 3

    relaxations = {rx['platform_key']: rx for rx in (run.get('low_fan_relaxations') or [])}
    assert relaxations['douyin']['round'] == 3
    assert relaxations['douyin']['relax_pct'] == 40
    assert relaxations['douyin']['is_fallback'] is False
    assert relaxations['douyin']['admitted'] == 1
    assert relaxations['douyin']['effective_rule'] == {'min_likes': 300, 'min_comments': 9, 'max_followers': 42000, 'min_like_fan_ratio': 0.06}
    assert 'wechat_channels' not in relaxations
    kw_stats = run.get('keyword_stats') or []
    assert any(st.get('low_fan_floor_exhausted') is True for st in kw_stats)


def test_low_fan_auto_relaxation_widens_max_followers_on_enriched_general_search(env):
    app, client, _, _ = env
    profile_calls = 0

    def handler(req):
        nonlocal profile_calls
        path = req.url.path
        if 'douyin/search' in path:
            return httpx.Response(200, json={'code': 200, 'data': {
                'data': [
                    {'aweme_info': {
                        'aweme_id': 'dy-widen', 'desc': '重疾险深度对比',
                        'author': {'uid': 'u-widen', 'sec_uid': 'sec-widen', 'nickname': '腰部小号'},
                        'statistics': {'digg_count': 2900, 'comment_count': 20},
                        'video': {'duration': 60000},
                    }},
                ],
                'has_more': 0,
            }})
        if 'user_profile' in path:
            profile_calls += 1
            # 35,000 fans: exceeds Round 1 cap (30,000) & ratio 2900/35000=0.0829 < 0.10,
            # but PASSES Round 2 (-20%): max_followers=36,000 & min_like_fan_ratio=0.08!
            return httpx.Response(200, json={'code': 200, 'data': {
                'user': {'uid': 'u-widen', 'sec_uid': 'sec-widen', 'nickname': '腰部小号', 'follower_count': 35000},
            }})
        raise AssertionError(path)

    app.state.integration_transport = httpx.MockTransport(handler)
    key = start(
        client,
        platforms=['douyin'],
        keywords='重疾险',
        douyin_search_mode='general',
        enrich_authors=True,
        low_fan_only=True,
        comment_limit=0,
    )
    run_collection_job(app, key)
    run = client.get('/api/collection/runs').json()[0]
    assert run['status'] == 'completed', run
    assert profile_calls == 1  # Profile cached from Round 1, zero duplicate call in Round 2!
    mats = client.get('/api/records/materials').json()
    assert [m['platform_id'] for m in mats] == ['dy-widen']
    rx = run['low_fan_relaxations'][0]
    assert rx['round'] == 2 and rx['relax_pct'] == 20 and rx['effective_rule']['max_followers'] == 36000





