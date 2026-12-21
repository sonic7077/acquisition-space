import io
import zipfile
import pytest
from fastapi.testclient import TestClient
from backend.app.main import create_app


@pytest.fixture()
def env(tmp_path):
    app = create_app(tmp_path)
    admin = TestClient(app)
    from backend.app.manage import reset_password
    reset_password(app, 'admin', 'Admin-123456!')
    assert admin.post('/api/auth/login', json={'username': 'admin', 'password': 'Admin-123456!'}).status_code == 200
    team = admin.post('/api/teams', json={'name': '内容一组'}).json()
    ip = admin.post('/api/ips', json={'name': '测试IP', 'team_id': team['id']}).json()
    users = {}
    for role in ['leader', 'member']:
        r = admin.post('/api/users', json={'username': role, 'password': 'Member-123456!', 'name': role, 'role': role, 'team_id': team['id'], 'ip_ids': [ip['id']]})
        assert r.status_code == 200, r.text
        c = TestClient(app)
        assert c.post('/api/auth/login', json={'username': role, 'password': 'Member-123456!'}).status_code == 200
        users[role] = c
    return app, admin, users, ip, team


def test_settings_admin_only_and_secret_never_returned(env):
    app, admin, users, ip, team = env
    assert TestClient(app).get('/api/settings').status_code == 401
    for c in users.values():
        assert c.get('/api/settings').status_code == 403
        assert c.put('/api/settings', json={'model': {'api_key': 'stolen'}}).status_code == 403
        assert c.get('/api/users').status_code == 403
    key = 'test-private-api-key-87654321'
    r = admin.put('/api/settings', json={'model': {'base_url': 'https://example.org/v1', 'model': 'test-model', 'api_key': key}})
    assert r.status_code == 200, r.text
    assert key not in r.text
    assert r.json()['model']['api_key_configured'] is True
    assert key not in admin.get('/api/settings').text
    assert key.encode() not in (app.state.data_dir / 'system.db').read_bytes()
    assert key not in admin.get('/api/audit').text


def test_only_three_roles_and_last_admin(env):
    app, admin, users, ip, team = env
    assert admin.post('/api/users', json={'username': 'other', 'name': '其他', 'password': 'Abcd-123456!', 'role': 'viewer'}).status_code == 422
    me = admin.get('/api/auth/me').json()
    assert admin.patch(f"/api/users/{me['id']}", json={'role': 'member'}).status_code == 409
    assert admin.patch(f"/api/users/{me['id']}", json={'active': False}).status_code == 409
    assert users['leader'].post('/api/teams', json={'name': '越权'}).status_code == 403


def test_session_revoke_and_origin(env):
    app, admin, users, ip, team = env
    assert admin.put('/api/settings', json={}, headers={'Origin': 'https://evil.example'}).status_code == 403
    member = next(u for u in admin.get('/api/users').json() if u['role'] == 'member')
    assert admin.patch(f"/api/users/{member['id']}", json={'active': False}).status_code == 200
    assert users['member'].get('/api/auth/me').status_code == 401


def upload(client, ip_id, name='产品/服务.md', content=b'Our service includes weekly consulting.'):
    return client.post('/api/knowledge/preview', data={'ip_id': ip_id, 'category_id': 'product-medical-standard'}, files=[('files', (name, content, 'application/octet-stream'))])


def test_knowledge_preview_confirm_verify_and_context(env):
    app, admin, users, ip, team = env
    c = users['member']
    batch = upload(c, ip['id']).json()
    assert batch['items'][0]['path'] == '产品/服务.md'
    assert admin.get('/api/knowledge').json() == []
    r = c.post('/api/knowledge/confirm', json={'batch_id': batch['id']})
    assert r.status_code == 200, r.text
    doc = r.json()['items'][0]
    assert doc['status'] == 'pending'
    assert c.patch(f"/api/knowledge/{doc['id']}", json={'status': 'verified'}).status_code == 403
    assert c.post('/api/writing/context', json={'ip_id': ip['id'], 'topic': 'weekly consulting', 'skill': 'original-video-writer'}).json()['sources'] == []
    assert users['leader'].patch(f"/api/knowledge/{doc['id']}", json={'status': 'verified'}).status_code == 200
    ctx = c.post('/api/writing/context', json={'ip_id': ip['id'], 'topic': 'weekly consulting', 'skill': 'original-video-writer'}).json()
    assert ctx['sources'][0]['id'] == doc['id']
    assert 'weekly consulting' in ctx['prompt']
    assert c.post('/api/knowledge/confirm', json={'batch_id': batch['id']}).json()['items'][0]['id'] == doc['id']


def test_knowledge_zip_security_and_templates(env):
    app, admin, users, ip, team = env
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('../escape.md', 'bad')
    assert upload(admin, ip['id'], 'bad.zip', buf.getvalue()).status_code == 422
    r = upload(admin, ip['id'], '老板说明书.md', '姓名：【填写】\n这是模板'.encode())
    assert r.status_code == 200
    doc = admin.post('/api/knowledge/confirm', json={'batch_id': r.json()['id']}).json()['items'][0]
    assert doc['status'] == 'template'
    assert admin.patch(f"/api/knowledge/{doc['id']}", json={'status': 'verified'}).status_code == 422


def test_cross_team_scope_in_all_routes(env):
    app, admin, users, ip, team = env
    t2 = admin.post('/api/teams', json={'name': '其他团队'}).json()
    ip2 = admin.post('/api/ips', json={'name': '其他IP', 'team_id': t2['id']}).json()
    doc = admin.post('/api/knowledge/confirm', json={'batch_id': upload(admin, ip2['id']).json()['id']}).json()['items'][0]
    for c in users.values():
        assert ip2['id'] not in [x['id'] for x in c.get('/api/ips').json()]
        assert c.get(f"/api/knowledge/{doc['id']}").status_code == 403
        assert c.post('/api/writing/context', json={'ip_id': ip2['id'], 'topic': 'secret', 'skill': 'original-video-writer'}).status_code == 403
        assert c.get('/api/dashboard', params={'ip_id': ip['id']}).json()['knowledge'] == 0
        assert c.post('/api/records/materials', json={'ip_id': ip2['id'], 'title': 'bad'}).status_code == 403


def test_archived_ip_is_unavailable_but_keeps_its_records(env):
    from backend.app.db import Record, now

    app, admin, users, ip, team = env
    ip_id = ip['id']
    material = admin.post('/api/records/materials', json={'ip_id': ip_id, 'title': '停用前的素材'}).json()
    other_ip = admin.post('/api/ips', json={'name': '新IP', 'team_id': team['id']}).json()
    assert admin.put('/api/settings', json={'collection': {'enabled': True, 'api_key': 'test-key'}}).status_code == 200
    with app.state.Session.begin() as db:
        row = db.get(Record, ip_id)
        row.payload = {**row.payload, 'archived_at': now()}

    for client in (admin, users['leader'], users['member']):
        assert ip_id not in {row['id'] for row in client.get('/api/ips').json()}
        assert client.get('/api/records/materials').json() == []
        assert client.post('/api/collection/search', json={'ip_id': ip_id, 'keywords': '保险'}).status_code == 403
    assert [row['id'] for row in admin.get('/api/ips').json()] == [other_ip['id']]
    member_id = users['member'].get('/api/auth/me').json()['id']
    assert admin.patch(f'/api/users/{member_id}', json={'ip_ids': [ip_id]}).status_code == 422
    assert admin.post('/api/collection/search', json={'keywords': '保险'}).status_code == 200
    with app.state.Session() as db:
        assert db.get(Record, material['id']).ip_id == ip_id


def test_draft_approval_version_and_schedule_evidence(env):
    app, admin, users, ip, team = env
    c = users['member']
    draft = c.post('/api/drafts', json={'ip_id': ip['id'], 'title': '标题', 'body': '这是没有具体事实声明的原创口播。', 'skill': 'original-video-writer'}).json()
    did = draft['id']
    assert c.post(f'/api/drafts/{did}/approve', json={'version': 1}).status_code == 403
    assert users['leader'].post(f'/api/drafts/{did}/approve', json={'version': 1}).status_code == 200
    assert c.patch(f'/api/drafts/{did}', json={'version': 1, 'body': '修改后的原创内容。'}).status_code == 200
    assert c.get(f'/api/drafts/{did}').json()['approved_version'] is None
    assert c.patch(f'/api/drafts/{did}', json={'version': 1, 'body': '旧版覆盖'}).status_code == 409
    assert admin.post('/api/schedules', json={'draft_id': did, 'platform': '抖音', 'account': '自有账号', 'planned_at': '2026-11-20T10:00:00+08:00'}).status_code == 409
    assert users['leader'].post(f'/api/drafts/{did}/approve', json={'version': 2}).status_code == 200
    asset = c.post('/api/assets', data={'draft_id': did}, files={'file': ('T-test.mp4', b'\x00\x00\x00\x18ftypmp42' + b'0'*32, 'video/mp4')})
    assert asset.status_code == 200, asset.text
    sched = c.post('/api/schedules', json={'draft_id': did, 'platform': '抖音', 'account': '自有账号', 'planned_at': '2026-11-20T10:00:00+08:00'}).json()
    assert not sched.get('touchpoints')
    for platform in ('视频号', '公众号'):
        response = c.post('/api/schedules', json={'draft_id': did, 'platform': platform, 'account': '自有账号', 'planned_at': '2026-11-20T10:00:00+08:00'})
        assert response.status_code == 200, response.text
        assert response.json()['platform'] == platform
        assert 'touchpoints' not in response.json()
    assert c.patch(f"/api/schedules/{sched['id']}", json={'status': 'published'}).status_code == 422
    assert c.patch(f"/api/schedules/{sched['id']}", json={'status': 'published', 'evidence': 'https://example.org/post/1'}).status_code == 200


def test_source_overlap_blocks_and_adoption_idempotent(env):
    app, admin, users, ip, team = env
    body = '这是一个完全相同的连续对标逐字稿测试片段。'
    d = admin.post('/api/drafts', json={'ip_id': ip['id'], 'title': '重复测试', 'body': body, 'reference': body}).json()
    assert admin.post(f"/api/drafts/{d['id']}/approve", json={'version': 1}).status_code == 409
    mat = admin.post('/api/records/materials', json={'ip_id': ip['id'], 'title': '素材', 'body': '参考内容'}).json()
    a = admin.post(f"/api/materials/{mat['id']}/adopt", json={'skill': 'original-video-writer'})
    b = admin.post(f"/api/materials/{mat['id']}/adopt", json={'skill': 'original-video-writer'})
    assert a.status_code == 200 and b.status_code == 200
    assert a.json()['id'] == b.json()['id']


def test_metrics_import_idempotent_and_missing_model(env):
    app, admin, users, ip, team = env
    data = 'date,work_id,views,leads\n2026-11-15,v1,100,3\n'.encode()
    for _ in range(2):
        r = admin.post('/api/metrics/import', data={'ip_id': ip['id'], 'platform': '抖音'}, files={'file': ('report.csv', data, 'text/csv')})
        assert r.status_code == 200, r.text
    assert len(admin.get('/api/records/metrics').json()) == 1
    assert admin.post('/api/writing/generate', json={'ip_id': ip['id'], 'topic': '产品', 'skill': 'original-video-writer'}).status_code == 409
    assert admin.get('/api/reports').status_code == 200


def test_all_eight_skill_templates_available(env):
    app, admin, users, ip, team = env
    skills = admin.get('/api/skills').json()
    assert len(skills) == 8
    for skill in skills:
        r = admin.post('/api/writing/context', json={'ip_id': ip['id'], 'topic': '测试主题', 'skill': skill['id']})
        assert r.status_code == 200
        assert r.json()['template_available'], skill['id']


def test_rules_need_three_independent_drafts_and_human_adoption(env):
    app, admin, users, ip, team = env
    from backend.app.db import Record
    from backend.tests.test_writer_profiles import answers

    writer = users['member'].post('/api/writers', json={'name': '线索写手', 'answers': answers()}).json()
    compiled = users['member'].post(f"/api/writers/{writer['id']}/compile", json={'version': writer['version']}).json()
    writer = users['leader'].post(f"/api/writers/{writer['id']}/activate", json={'version': compiled['version']}).json()
    drafts = [users['member'].post('/api/drafts', json={'title': '独立稿', 'body': '修改后内容'}).json() for _ in range(3)]
    with app.state.Session.begin() as db:
        for draft in drafts:
            row = db.get(Record, draft['id'])
            row.payload = {**row.payload, 'history': [{'body': '原始内容'}], 'writer_snapshot': {'id': writer['id']}}
    rule = users['member'].post('/api/records/rules', json={'writer_id': writer['id'], 'title': '用客户原话开头', 'body': '开头使用真实客户问题'}).json()
    assert admin.post(f"/api/rules/{rule['id']}/adopt", json={'evidence_ids': [drafts[0]['id']]*3}).status_code == 409
    assert users['member'].post(f"/api/rules/{rule['id']}/adopt", json={'evidence_ids': [d['id'] for d in drafts]}).status_code == 403
    r = users['leader'].post(f"/api/rules/{rule['id']}/adopt", json={'evidence_ids': [d['id'] for d in drafts]})
    assert r.status_code == 200, r.text
    assert r.json()['status'] == 'adopted'
    ctx = admin.post('/api/writing/context', json={'writer_id': writer['id'], 'writer_version': writer['version'], 'topic': '服务', 'skill': 'original-video-writer'}).json()
    assert '用客户原话开头' in ctx['prompt']


def test_worker_missing_configuration_returns_safe_failure(env):
    from backend.app.worker import run_once
    from backend.app.db import Record
    app, admin, users, ip, team = env
    with app.state.Session() as db:
        row = Record(kind='jobs', ip_id=ip['id'], owner_id=admin.get('/api/auth/me').json()['id'], payload={'status': 'queued', 'context': {'topic': '服务', 'prompt': 'text', 'ip_id': ip['id'], 'skill': 'original-video-writer'}, 'attempts': 0})
        db.add(row)
        db.commit()
    assert run_once(app) is True
    jobs = admin.get('/api/jobs').json()
    assert jobs[0]['status'] == 'failed'
    assert '配置' in jobs[0]['error']


def test_member_cannot_create_verified_facts_or_exceed_limits(env):
    app, admin, users, ip, team = env
    r = users['member'].post('/api/drafts', json={'ip_id': ip['id'], 'title': '事实', 'body': '已经核实。', 'fact_status': 'verified'})
    assert r.status_code == 403
    r = admin.post('/api/drafts', json={'ip_id': ip['id'], 'title': '事实', 'body': '正文', 'fact_status': 'arbitrary'})
    assert r.status_code == 422


def test_persistence_across_app_restart(env):
    app, admin, users, ip, team = env
    admin.post('/api/records/needs', json={'ip_id': ip['id'], 'title': '客户问价格', 'body': '多少钱？'})
    restarted = TestClient(create_app(app.state.data_dir))
    assert restarted.post('/api/auth/login', json={'username': 'admin', 'password': 'Admin-123456!'}).status_code == 200
    assert restarted.get('/api/records/needs').json()[0]['title'] == '客户问价格'


def test_valid_zip_retains_nested_paths_and_deduplicates(env):
    app, admin, users, ip, team = env
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('原知识库/产品/咨询服务.md', '咨询包含每周沟通。')
        z.writestr('原知识库/案例/实例.txt', '客户经过咨询后明确了选择范围。')
    batch = upload(admin, ip['id'], '知识库.zip', buf.getvalue()).json()
    assert len(batch['items']) == 2
    assert batch['items'][0]['path'] == '原知识库/产品/咨询服务.md'
    assert admin.post('/api/knowledge/confirm', json={'batch_id': batch['id']}).status_code == 200
    second = upload(admin, ip['id'], '知识库.zip', buf.getvalue()).json()
    assert all(d['duplicate'] for d in second['items'])
    admin.post('/api/knowledge/confirm', json={'batch_id': second['id']})
    assert len(admin.get('/api/knowledge').json()) == 2


def test_knowledge_change_invalidates_unpublished_approval(env):
    app, admin, users, ip, team = env
    batch = upload(admin, ip['id']).json()
    doc = admin.post('/api/knowledge/confirm', json={'batch_id': batch['id']}).json()['items'][0]
    admin.patch('/api/knowledge/'+doc['id'], json={'status': 'verified'})
    draft = admin.post('/api/drafts', json={'ip_id': ip['id'], 'title': '参考事实', 'body': '事实已人工确认。', 'fact_status': 'verified', 'source_ids': [doc['id']]}).json()
    assert admin.post('/api/drafts/'+draft['id']+'/approve', json={'version': 1}).status_code == 200
    admin.patch('/api/knowledge/'+doc['id'], json={'text': 'Changed terms require new verification.'})
    changed = admin.get('/api/drafts/'+draft['id']).json()
    assert changed['approved_version'] is None
    assert changed['fact_status'] == 'pending'


def test_draft_rejects_malformed_knowledge_ids_before_lookup(env):
    _, admin, _, ip, _ = env
    initial = {'ip_id': ip['id'], 'title': '引用格式', 'body': '稿件正文'}
    draft = admin.post('/api/drafts', json=initial).json()
    for malformed in ('knowledge-id', None, [1], ['']):
        create = admin.post('/api/drafts', json={**initial, 'source_ids': malformed})
        edit = admin.patch(f"/api/drafts/{draft['id']}", json={'version': 1, 'source_ids': malformed})
        for response in (create, edit):
            assert response.status_code == 422
            assert '引用知识' in response.json()['detail']
    assert admin.get(f"/api/drafts/{draft['id']}").json()['version'] == 1


def test_admin_can_cite_team_knowledge_and_changes_revoke_approval(env):
    app, admin, users, ip, team = env
    second_team = admin.post('/api/teams', json={'name': '保险团队'}).json()
    second_ip = admin.post('/api/ips', json={'name': '保险IP', 'team_id': second_team['id']}).json()
    batch = users['leader'].post('/api/knowledge/preview', data={'category_id':'product-medical-standard'},
                       files=[('files', ('报销说明.md', '医保外用药报销需查病种和条款'.encode()))])
    assert batch.status_code == 200, batch.text
    doc = users['leader'].post('/api/knowledge/confirm', json={'batch_id':batch.json()['id']}).json()['items'][0]
    assert users['leader'].patch('/api/knowledge/'+doc['id'], json={'status':'verified'}).status_code == 200
    context = admin.post('/api/writing/context', json={
        'ip_id':second_ip['id'], 'skill':'original-video-writer', 'topic':'医保外用药报销',
    }).json()
    assert [source['id'] for source in context['sources']] == [doc['id']]
    draft = admin.post('/api/drafts', json={
        'ip_id':second_ip['id'], 'title':'报销解读', 'body':'查看条款中的责任范围。',
        'fact_status':'verified', 'source_ids':[doc['id']],
    })
    assert draft.status_code == 200, draft.text
    key = draft.json()['id']
    assert admin.post(f'/api/drafts/{key}/approve', json={'version':1}).status_code == 200
    assert admin.post('/api/assets', data={'draft_id':key},
                      files={'file':('guide.mp4', b'\x00\x00\x00\x18ftypmp42' + b'0'*32, 'video/mp4')}).status_code == 200
    schedule = admin.post('/api/schedules', json={'draft_id':key,'platform':'抖音','account':'保险科普','planned_at':'2026-12-12T10:00:00+08:00'})
    assert schedule.status_code == 200, schedule.text
    assert users['leader'].get(f'/api/drafts/{key}').status_code == 403
    assert users['leader'].patch('/api/knowledge/'+doc['id'], json={'text':'修改后需要复核。'}).status_code == 200
    assert admin.get(f'/api/drafts/{key}').json()['approved_version'] is None
    assert admin.get('/api/schedules').json()[0]['status'] == 'needs_review'


def test_skill_prioritizes_matching_categories_and_omits_irrelevant_knowledge():
    from backend.app.db import Record
    from backend.app.writing import build_context

    ip = Record(id='example', kind='ips', payload={'name':'保险科普'})
    documents = [
        Record(id='article', kind='knowledge', payload={'title':'院外用药','path':'A.md','category_id':'product-medical',
               'category_path':'2-产品库/带病可投的医疗险','text':'院外用药理赔以合同为准。','hash':'a','status':'verified'}),
        Record(id='case', kind='knowledge', payload={'title':'院外用药','path':'B.md','category_id':'cases-customers',
               'category_path':'4-素材案例库/客户案例','text':'院外用药理赔以合同为准。','hash':'b','status':'verified'}),
        Record(id='irrelevant', kind='knowledge', payload={'title':'摄影灯具','path':'C.md','category_id':'cases-customers',
               'category_path':'4-素材案例库/客户案例','text':'灯光的色温需要统一。','hash':'c','status':'verified'}),
    ]
    for skill, expected in [('gzh-writer',['article','case']), ('moments-writer',['case','article'])]:
        context = build_context(ip, documents, '院外用药理赔', skill)
        assert [source['id'] for source in context['sources']] == expected


def test_worker_success_against_controlled_model(env):
    import threading
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from backend.app.worker import run_once
    import json
    app, admin, users, ip, team = env
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append((self.path, self.headers.get('Authorization'), data))
            output = json.dumps({'choices': [{'message': {'content': '这是受控模型返回的口播正文。'}}]}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(output)
        def log_message(self, *_):
            pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        admin.put('/api/settings', json={'model': {'base_url': f'http://127.0.0.1:{server.server_port}/v1', 'model': 'controlled-model', 'api_key': 'local-test-key', 'enabled': True}})
        r = users['member'].post('/api/writing/generate', json={'ip_id': ip['id'], 'topic': '客户咨询', 'skill': 'original-video-writer'})
        assert r.status_code == 200
        assert run_once(app)
        job = next(j for j in users['member'].get('/api/jobs').json() if j['id'] == r.json()['id'])
        assert job['status'] == 'completed', job
        draft = admin.get('/api/drafts/'+job['draft_id']).json()
        assert '受控模型' in draft['body']
        assert draft['approved_version'] is None and draft['fact_status'] == 'pending'
        assert seen[0][0] == '/v1/chat/completions'
        assert seen[0][1] == 'Bearer local-test-key'
        assert seen[0][2]['model'] == 'controlled-model'
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(('failure', 'message'), [
    ('connect_timeout', '连接模型服务超时'),
    ('read_timeout', '等待模型响应超时'),
    ('connect_error', '无法连接模型服务'),
    ('invalid_envelope', '模型响应缺少可用正文'),
    ('tool_call_only', '返回了工具调用'),
])
def test_worker_reports_safe_model_failure(env, monkeypatch, failure, message):
    import httpx
    import backend.app.worker as worker

    app, admin, users, ip, _ = env
    calls = []

    class ControlledClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            calls.append(url)
            errors = {
                'connect_timeout': httpx.ConnectTimeout,
                'read_timeout': httpx.ReadTimeout,
                'connect_error': httpx.ConnectError,
            }
            if failure in errors:
                raise errors[failure]('upstream-private-detail')
            if failure == 'tool_call_only':
                return httpx.Response(200, json={'choices': [{
                    'finish_reason': 'tool_calls',
                    'message': {
                        'content': None, 'reasoning_content': 'upstream-private-detail',
                        'tool_calls': [{'type': 'function', 'function': {'name': 'write', 'arguments': '{}'}}],
                    },
                }]}, request=httpx.Request('POST', url))
            return httpx.Response(200, json={'error': {'message': 'upstream-private-detail'}},
                                  request=httpx.Request('POST', url))

    admin.put('/api/settings', json={'model': {
        'base_url': 'https://example.org/v1', 'model': 'controlled', 'api_key': 'local-test', 'enabled': True,
    }}).raise_for_status()
    member = users['member']
    job = member.post('/api/writing/generate', json={
        'ip_id': ip['id'], 'topic': '客户咨询', 'skill': 'original-video-writer',
    }).raise_for_status().json()
    monkeypatch.setattr(worker.httpx, 'Client', ControlledClient)
    assert worker.run_once(app)
    result = member.get('/api/jobs/' + job['id']).raise_for_status().json()
    assert result['status'] == 'failed'
    assert message in result['error']
    assert 'upstream-private-detail' not in result['error']
    assert not result.get('draft_id')
    assert len(calls) == (2 if failure == 'tool_call_only' else 1)


def test_worker_recovers_from_tool_call_arguments_and_single_retry(env, monkeypatch):
    import json
    import httpx
    import backend.app.worker as worker

    app, admin, users, ip, _ = env
    admin.put('/api/settings', json={'model': {
        'base_url': 'https://example.org/v1', 'model': 'relay-model', 'api_key': 'local-test', 'enabled': True,
    }}).raise_for_status()
    member = users['member']

    # Case 1: Model wraps valid structured JSON inside tool_calls arguments -> recovered immediately in 1 call
    calls_1 = []
    class ToolWrappedClient:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def post(self, url, **kwargs):
            calls_1.append(kwargs['json'])
            return httpx.Response(200, json={'choices': [{
                'finish_reason': 'tool_calls',
                'message': {
                    'content': None,
                    'tool_calls': [{'type': 'function', 'function': {
                        'name': 'submit_draft',
                        'arguments': json.dumps({'output': {'title': '保险获客怎么选', 'body': '先把客户常问的问题讲透，再核对条款细节。', 'fact_check': '条款待核实'}}, ensure_ascii=False),
                    }}],
                },
            }]}, request=httpx.Request('POST', url))

    job1 = member.post('/api/writing/generate', json={
        'ip_id': ip['id'], 'topic': '保险获客', 'skill': 'original-video-writer',
    }).raise_for_status().json()
    # Mark job1 structured_output=True as material writing does
    with app.state.Session.begin() as db:
        from backend.app.db import Record
        r = db.get(Record, job1['id'])
        r.payload = {**r.payload, 'context': {**r.payload['context'], 'structured_output': True}}
    monkeypatch.setattr(worker.httpx, 'Client', ToolWrappedClient)
    assert worker.run_once(app)
    res1 = member.get('/api/jobs/' + job1['id']).raise_for_status().json()
    assert res1['status'] == 'completed' and res1.get('draft_id') and len(calls_1) == 1

    # Case 2: Attempt 1 returns bogus empty tool_call -> auto-retries once with response_format=json_object and succeeds
    calls_2 = []
    class RetrySuccessClient:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def post(self, url, **kwargs):
            calls_2.append(kwargs['json'])
            if len(calls_2) == 1:
                return httpx.Response(200, json={'choices': [{
                    'finish_reason': 'tool_calls',
                    'message': {'content': None, 'tool_calls': [{'type': 'function', 'function': {'name': 'write', 'arguments': '{}'}}]},
                }]}, request=httpx.Request('POST', url))
            assert kwargs['json'].get('response_format') == {'type': 'json_object'}
            return httpx.Response(200, json={'choices': [{
                'finish_reason': 'stop',
                'message': {'content': json.dumps({'title': '单一代理也能获客', 'body': '专注把一家公司的核心条款和理赔边界讲透。', 'fact_check': '条款待核实'}, ensure_ascii=False)},
            }]}, request=httpx.Request('POST', url))

    job2 = member.post('/api/writing/generate', json={
        'ip_id': ip['id'], 'topic': '单一代理获客', 'skill': 'original-video-writer',
    }).raise_for_status().json()
    with app.state.Session.begin() as db:
        from backend.app.db import Record
        r = db.get(Record, job2['id'])
        r.payload = {**r.payload, 'context': {**r.payload['context'], 'structured_output': True}}
    monkeypatch.setattr(worker.httpx, 'Client', RetrySuccessClient)
    assert worker.run_once(app)
    res2 = member.get('/api/jobs/' + job2['id']).raise_for_status().json()
    assert res2['status'] == 'completed' and res2.get('draft_id') and len(calls_2) == 2


def test_worker_retries_transient_disconnect_and_5xx_and_succeeds(env, monkeypatch):
    import httpx
    import backend.app.worker as worker

    app, admin, users, ip, _ = env
    admin.put('/api/settings', json={'model': {
        'base_url': 'https://example.org/v1', 'model': 'relay-model', 'api_key': 'local-test', 'enabled': True,
    }}).raise_for_status()
    member = users['member']

    # Case 1: RemoteProtocolError on attempt 1 -> auto-retries with fresh client and succeeds
    calls_1 = []
    client_instances_1 = []

    class DisconnectThenSucceedClient:
        def __init__(self, **kwargs):
            client_instances_1.append(self)
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def post(self, url, **kwargs):
            calls_1.append(url)
            if len(calls_1) == 1:
                raise httpx.RemoteProtocolError('Server disconnected without sending a response.')
            return httpx.Response(200, json={'choices': [{
                'finish_reason': 'stop',
                'message': {'content': '爸妈55岁配置重疾险前，先把百万医疗险和意外险配齐。'},
            }]}, request=httpx.Request('POST', url))

    job1 = member.post('/api/writing/generate', json={
        'ip_id': ip['id'], 'topic': '55岁父母重疾险', 'skill': 'gzh-writer',
    }).raise_for_status().json()
    monkeypatch.setattr(worker.httpx, 'Client', DisconnectThenSucceedClient)
    assert worker.run_once(app)
    res1 = member.get('/api/jobs/' + job1['id']).raise_for_status().json()
    assert res1['status'] == 'completed' and res1.get('draft_id')
    assert len(calls_1) == 2 and len(client_instances_1) == 2

    # Case 2: ReadError on attempt 1, HTTP 502 on attempt 2, 200 OK on attempt 3 -> succeeds
    calls_2 = []

    class ReadErrorThen502ThenSucceedClient:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def post(self, url, **kwargs):
            calls_2.append(url)
            if len(calls_2) == 1:
                raise httpx.ReadError('Connection reset by peer')
            if len(calls_2) == 2:
                return httpx.Response(502, text='Bad Gateway', request=httpx.Request('POST', url))
            return httpx.Response(200, json={'choices': [{
                'finish_reason': 'stop',
                'message': {'content': '先核对健康告知和保费倒挂，再决定是否补充防癌险。'},
            }]}, request=httpx.Request('POST', url))

    job2 = member.post('/api/writing/generate', json={
        'ip_id': ip['id'], 'topic': '父母防癌险对比', 'skill': 'gzh-writer',
    }).raise_for_status().json()
    monkeypatch.setattr(worker.httpx, 'Client', ReadErrorThen502ThenSucceedClient)
    assert worker.run_once(app)
    res2 = member.get('/api/jobs/' + job2['id']).raise_for_status().json()
    assert res2['status'] == 'completed' and res2.get('draft_id')
    assert len(calls_2) == 3

    # Case 3: Persistent RemoteProtocolError across all 3 attempts -> safe error message mentioning auto-retry
    calls_3 = []

    class PersistentDisconnectClient:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def post(self, url, **kwargs):
            calls_3.append(url)
            raise httpx.RemoteProtocolError('upstream-secret-disconnect-detail')

    job3 = member.post('/api/writing/generate', json={
        'ip_id': ip['id'], 'topic': '持续断连测试', 'skill': 'gzh-writer',
    }).raise_for_status().json()
    monkeypatch.setattr(worker.httpx, 'Client', PersistentDisconnectClient)
    assert worker.run_once(app)
    res3 = member.get('/api/jobs/' + job3['id']).raise_for_status().json()
    assert res3['status'] == 'failed'
    assert '自动重试后仍未恢复' in res3['error']
    assert 'upstream-secret-disconnect-detail' not in res3['error']
    assert len(calls_3) == 3


def test_ai_gateway_streams_sse_and_handles_stream_options_fallback():
    import contextlib
    import json as _json
    import httpx
    from backend.app.credits.ai_gateway import post_chat_completions

    class FakeStreamResponse:
        def __init__(self, status_code, *, headers, lines=None, raw=b'', url='https://example.org/v1/chat/completions'):
            self.status_code = status_code
            self.headers = headers
            self._lines = list(lines or [])
            self._raw = raw
            self.request = httpx.Request('POST', url)

        def iter_lines(self):
            for line in self._lines:
                yield line

        def read(self):
            return self._raw

    # Case 1: Normal multi-chunk SSE response with usage and [DONE]
    seen_payloads = []

    class SSEClient:
        @contextlib.contextmanager
        def stream(self, method, url, headers=None, json=None):
            seen_payloads.append(json)
            chunks = [
                'data: {"id":"chatcmpl-1","model":"gpt-6.3-astra","choices":[{"index":0,"delta":{"role":"assistant","content":"爸妈55岁，"}}]}',
                '',
                'data: {"id":"chatcmpl-1","model":"gpt-6.3-astra","choices":[{"index":0,"delta":{"content":"重疾险先放放。"},"finish_reason":"stop"}]}',
                'data: {"id":"chatcmpl-1","model":"gpt-6.3-astra","choices":[],"usage":{"prompt_tokens":120,"completion_tokens":45,"total_tokens":165}}',
                'data: [DONE]',
            ]
            yield FakeStreamResponse(200, headers={'content-type': 'text/event-stream; charset=utf-8', 'x-request-id': 'req-sse-1'}, lines=chunks, url=url)

    resp = post_chat_completions(
        None,
        base_url='https://example.org/v1',
        api_key='sk-test',
        model='gpt-6.3-astra',
        payload={'model': 'gpt-6.3-astra', 'messages': [{'role': 'user', 'content': 'hi'}]},
        client=SSEClient(),
        stream=True,
    )
    assert resp.status_code == 200
    assert resp.headers.get('x-request-id') == 'req-sse-1'
    data = resp.json()
    assert data['choices'][0]['message']['content'] == '爸妈55岁，重疾险先放放。'
    assert data['choices'][0]['finish_reason'] == 'stop'
    assert data['usage']['total_tokens'] == 165
    assert seen_payloads[0]['stream'] is True and seen_payloads[0]['stream_options'] == {'include_usage': True}

    # Case 2: Gateway rejects stream_options with 400 -> automatically retries stream without stream_options
    fallback_payloads = []

    class FallbackSSEClient:
        @contextlib.contextmanager
        def stream(self, method, url, headers=None, json=None):
            fallback_payloads.append(json)
            if 'stream_options' in json:
                yield FakeStreamResponse(
                    400,
                    headers={'content-type': 'application/json'},
                    raw=b'{"error":{"message":"unknown parameter: stream_options"}}',
                    url=url,
                )
            else:
                yield FakeStreamResponse(
                    200,
                    headers={'content-type': 'text/event-stream'},
                    lines=[
                        'data: {"id":"chatcmpl-2","choices":[{"index":0,"delta":{"content":"降级成功"},"finish_reason":"stop"}]}',
                        'data: [DONE]',
                    ],
                    url=url,
                )

    resp2 = post_chat_completions(
        None,
        base_url='https://example.org/v1',
        api_key='sk-test',
        model='compat-model',
        payload={'model': 'compat-model', 'messages': [{'role': 'user', 'content': 'hi'}]},
        client=FallbackSSEClient(),
        stream=True,
    )
    assert resp2.status_code == 200
    assert resp2.json()['choices'][0]['message']['content'] == '降级成功'
    assert len(fallback_payloads) == 2 and 'stream_options' not in fallback_payloads[1]

    # Case 3: Mid-stream SSE error event without content raises RemoteProtocolError for worker retry
    class ErrorSSEClient:
        @contextlib.contextmanager
        def stream(self, method, url, headers=None, json=None):
            yield FakeStreamResponse(
                200,
                headers={'content-type': 'text/event-stream'},
                lines=['data: ' + _json.dumps({'error': {'message': 'upstream overloaded'}})],
                url=url,
            )

    with pytest.raises(httpx.RemoteProtocolError):
        post_chat_completions(
            None,
            base_url='https://example.org/v1',
            api_key='sk-test',
            model='gpt-6.3-astra',
            payload={'model': 'gpt-6.3-astra', 'messages': [{'role': 'user', 'content': 'hi'}]},
            client=ErrorSSEClient(),
            stream=True,
        )


def test_overlap_counts_every_occurrence_without_double_count():
    from backend.app.writing import checks
    p = {'title': '重复覆盖', 'body': 'abcdefghijk abcdefghijk', 'reference': 'abcdefghijk', 'skill': 'viral-rewrite-writer', 'fact_status': 'none'}
    report = checks(p)[-1]
    assert report['ratio'] == 1.0
    assert sum(x['length'] for x in report['snippets']) == 22


def test_overlap_reports_full_draft_sentences_ranked_by_matching_characters():
    from backend.app.writing import checks

    long_sentence = '先' * 250 + '春夏秋冬、东西南北前后。'
    body = '甲乙丙丁。戊己庚辛。' + long_sentence
    report = checks({'body': body, 'reference': '甲乙丙丁戊己庚辛。春夏秋冬东西南北前后'})[-1]
    assert report['matched'] == 18
    assert report['matched_sentences'] == [
        {'text': long_sentence, 'matched': 10, 'fragments': [{'text': '春夏秋冬东西南北前后', 'length': 10}]},
        {'text': '甲乙丙丁。', 'matched': 4, 'fragments': [{'text': '甲乙丙丁', 'length': 4}]},
        {'text': '戊己庚辛。', 'matched': 4, 'fragments': [{'text': '戊己庚辛', 'length': 4}]},
    ]


def test_oral_review_rules_preserve_configured_limit_and_flag_phrases():
    from backend.app.writing import checks
    payload = {
        'title': '这是一个刻意写到十六个字以上的口播标题',
        'body': '先看条款——然后到评 论 区打「保障」关键词，私信领取资料。',
        'skill': 'original-video-writer',
        'fact_status': 'none',
        'word_limit': 2000,
    }
    report = {rule['id']: rule for rule in checks(payload)}
    assert report['title_length']['passed'] is False
    assert report['title_length']['limit'] == 16
    assert 'body_length' not in report
    assert report['dash']['passed'] is False
    assert report['comments_phrase']['passed'] is False
    assert report['traffic']['passed'] is False and report['traffic']['blocking']
    assert report['resource_hook']['passed'] is False and not report['resource_hook']['blocking']
    valid = {rule['id']: rule for rule in checks({
        **payload,
        'body': '先比对这两项。 我把核对步骤整理成了一份《家庭保单检查清单》，里面有三个检查项。',
        'word_limit': 700,
    })}
    assert valid['resource_hook']['passed'] is True
    assert valid['traffic']['passed'] is True
    assert 'body_length' not in valid
    non_oral = {rule['id'] for rule in checks({**payload, 'skill': 'gzh-writer', 'word_limit': 2500})}
    assert 'resource_hook' not in non_oral and 'traffic' not in non_oral


def test_live_review_preview_uses_saved_rules_and_does_not_modify_draft(env):
    app, admin, users, ip, team = env
    saved = users['member'].post('/api/drafts', json={
        'ip_id': ip['id'], 'title': '逐字稿核对', 'body': '甲乙丙丁，戊己庚辛。',
        'reference': '甲乙丙丁戊己庚辛', 'skill': 'viral-rewrite-writer',
    }).json()
    endpoint = '/api/drafts/checks'
    source = {'draft_id': saved['id'], 'version': saved['version']}
    assert TestClient(app).post(endpoint, json=source).status_code == 401
    assert users['member'].post(endpoint, json={**source, 'version': 2}).status_code == 409
    editing = {**source, 'body': saved['body'] + '壬' * 92}
    preview = users['member'].post(endpoint, json=editing)
    assert preview.status_code == 200, preview.text
    overlap = preview.json()['checks'][-1]
    assert overlap['state'] == 'compared'
    assert overlap['ratio'] == overlap['threshold'] == .08
    assert overlap['passed'] and overlap['min_match'] == 8
    assert overlap['snippets'] == [{'text': '甲乙丙丁戊己庚辛', 'length': 8, 'sentence': saved['body']}]
    assert admin.get('/api/drafts/' + saved['id']).json()['body'] == saved['body']
    assert admin.post(f"/api/drafts/{saved['id']}/approve", json={'version': 1}).status_code == 409
    assert admin.put('/api/settings', json={'rules': {'overlap_min': 9, 'overlap_max': .07}}).status_code == 200
    changed = users['member'].post(endpoint, json=editing).json()['checks'][-1]
    assert changed['min_match'] == 9 and changed['threshold'] == .07
    assert changed['ratio'] == 0 and changed['snippets'] == []


def test_rewrite_rejects_copied_opening_and_title_below_overlap_threshold(env):
    app, admin, users, ip, _ = env
    material = admin.post('/api/records/materials', json={
        'ip_id': ip['id'], 'title': '原作标题', 'body': '作品描述',
    }).json()
    draft = admin.post(f"/api/materials/{material['id']}/adopt", json={'skill': 'viral-rewrite-writer'}).json()
    changes = {'version': 1, 'body': '你好吗？先把家里的旧保单找出来。记录保障期限和保费，再按家庭开支重新做一遍预算。',
               'reference': '你好吗！今天咱们聊聊另一件事。年底聚餐时你有没有遇过这种尴尬？家人突然问起，你又答不上来。', 'fact_status': 'none'}
    edited = admin.patch(f"/api/drafts/{draft['id']}", json=changes).json()
    report = {rule['id']: rule for rule in edited['checks']}
    assert report['overlap']['passed']
    for key in ('reference_title', 'reference_opening'):
        assert not report[key]['passed'] and report[key]['blocking']
    approve = f"/api/drafts/{draft['id']}/approve"
    assert admin.post(approve, json={'version': 2}).status_code == 409
    preview = admin.post('/api/drafts/checks', json={
        'draft_id': draft['id'], 'version': 2, 'title': '家庭保单怎么整理', 'body': changes['body'][4:],
    }).json()
    assert all(rule['passed'] for rule in preview['checks'] if rule['blocking'])


def test_legacy_material_description_waits_for_real_reference(env):
    app, admin, users, ip, team = env
    body = '只有作品描述不宜当作逐字稿'
    material = admin.post('/api/records/materials', json={
        'ip_id': ip['id'], 'title': '作品描述', 'body': body,
    }).json()
    saved = admin.post(f"/api/materials/{material['id']}/adopt", json={
        'skill': 'viral-rewrite-writer',
    }).json()
    endpoint = '/api/drafts/checks'
    source = {'draft_id': saved['id'], 'version': 1, 'body': body}
    report = admin.post(endpoint, json=source).json()['checks'][-1]
    assert report['state'] == 'missing_reference'
    assert report['ratio'] is None and not report['blocking'] and report['passed']
    report = admin.post(endpoint, json={**source, 'reference': '这是已核实的来源逐字稿'}).json()['checks'][-1]
    assert report['state'] == 'compared' and report['ratio'] == 0


def test_review_does_not_expose_reference_from_another_members_material(env):
    from backend.app.db import Record

    app, admin, users, ip, team = env
    private_reference = '只有有权访问作者才能看到的逐字稿'
    material = admin.post('/api/records/materials', json={'title': '私有素材'}).json()
    owner = users['member'].get('/api/auth/me').json()['id']
    with app.state.Session.begin() as db:
        row = Record(kind='drafts', ip_id=ip['id'], owner_id=owner, payload={
            'title': '团队稿', 'body': '团队稿件正文', 'material_id': material['id'],
            'reference': private_reference, 'transcript_confirmed': True,
            'fact_status': 'none', 'skill': 'viral-rewrite-writer', 'version': 1,
        })
        db.add(row)
        db.flush()
        draft_id = row.id
    endpoint = '/api/drafts/' + draft_id
    member = users['member']
    assert admin.get(endpoint).json()['reference'] == private_reference
    visible = member.get(endpoint).json()
    assert 'reference' not in visible and visible['reference_restricted']
    report = visible['checks'][-1]
    assert report['state'] == 'restricted' and report['snippets'] == [] and report['ratio'] is None
    assert not report.get('matched_sentences')
    edits = {'version': 1, 'reference': '伪造来源'}
    assert member.post('/api/drafts/checks', json={**edits, 'draft_id': draft_id}).status_code == 403
    assert member.patch(endpoint, json=edits).status_code == 403
    assert member.patch(endpoint, json={'version': 1, 'body': '修订团队稿件'}).status_code == 200
    assert admin.get(endpoint).json()['reference'] == private_reference


def test_settings_reject_invalid_configuration_types(env):
    app, admin, users, ip, team = env
    assert admin.put('/api/settings', json={'model': {'enabled': 'false'}}).status_code == 422
    assert admin.put('/api/settings', json={'model': {'base_url': 'https://example.org/v1?api_key=plaintext'}}).status_code == 422
    assert admin.put('/api/settings', json={'collection': {'daily_budget': -1}}).status_code == 422


def test_worker_wont_send_outdated_knowledge(env):
    from backend.app.worker import run_once
    app, admin, users, ip, team = env
    doc = users['member'].post('/api/knowledge/confirm', json={'batch_id': upload(users['member'], ip['id']).json()['id']}).json()['items'][0]
    admin.patch('/api/knowledge/'+doc['id'], json={'status': 'verified'})
    admin.put('/api/settings', json={'model': {'base_url': 'http://127.0.0.1:1/v1', 'model': 'test', 'api_key': 'test-key', 'enabled': True}})
    r = users['member'].post('/api/writing/generate', json={'ip_id': ip['id'], 'topic': 'weekly consulting', 'skill': 'original-video-writer'})
    assert r.status_code == 200
    admin.patch('/api/knowledge/'+doc['id'], json={'status': 'archived'})
    assert run_once(app)
    job = users['member'].get('/api/jobs').json()[0]
    assert job['status'] == 'failed'
    assert '知识' in job['error'] and job['attempts'] == 0


def test_schedule_cannot_publish_after_source_expiration(env):
    app, admin, users, ip, team = env
    batch = upload(admin, ip['id']).json()
    doc = admin.post('/api/knowledge/confirm', json={'batch_id': batch['id']}).json()['items'][0]
    admin.patch('/api/knowledge/'+doc['id'], json={'status': 'verified'})
    draft = admin.post('/api/drafts', json={'ip_id': ip['id'], 'title': '服务范围', 'body': '我们先确认你的实际需求。', 'source_ids': [doc['id']]}).json()
    admin.post('/api/drafts/'+draft['id']+'/approve', json={'version': 1})
    asset = admin.post('/api/assets', data={'draft_id': draft['id']}, files={'file': ('a.mp4', b'\x00\x00\x00\x18ftypmp42' + b'0'*32, 'video/mp4')})
    assert asset.status_code == 200
    sched = admin.post('/api/schedules', json={'draft_id': draft['id'], 'platform': '抖音', 'account': '自有账号', 'planned_at': '2026-11-20T10:00:00+08:00'}).json()
    from backend.app.db import Record
    with app.state.Session() as db:
        row = db.get(Record, doc['id'])
        row.payload = {**row.payload, 'valid_until': '2020-01-01'}
        db.commit()
    r = admin.patch('/api/schedules/'+sched['id'], json={'status': 'published', 'evidence': 'https://example.org/post/1'})
    assert r.status_code == 409


def test_local_backup_and_admin_recovery(env, tmp_path):
    from backend.app.manage import backup, reset_password
    app, admin, users, ip, team = env
    admin.put('/api/settings', json={'model': {'api_key': 'persist-private-key'}})
    snap = backup(app, tmp_path.parent / (tmp_path.name + '-backup'))
    recovered = TestClient(create_app(snap))
    assert recovered.post('/api/auth/login', json={'username': 'admin', 'password': 'Admin-123456!'}).status_code == 200
    assert recovered.get('/api/settings').json()['model']['api_key_configured']
    reset_password(app, 'admin', 'Recovered-123456!')
    assert admin.get('/api/auth/me').status_code == 401
    assert admin.post('/api/auth/login', json={'username': 'admin', 'password': 'Recovered-123456!'}).status_code == 200
    with pytest.raises(ValueError):
        backup(app, app.state.data_dir / 'nested-backup')


def test_dashboard_and_reports_follow_ip_filter(env):
    app, admin, users, ip, team = env
    ip2 = admin.post('/api/ips', json={'name': '第二IP', 'team_id': team['id']}).json()
    admin.post('/api/records/leads', json={'ip_id': ip['id'], 'title': '咨询客户'})
    admin.post('/api/records/leads', json={'ip_id': ip2['id'], 'title': '其他客户'})
    assert admin.get('/api/dashboard', params={'ip_id': ip['id']}).json()['leads'] == 1
    admin.post('/api/metrics/import', data={'ip_id': ip['id'], 'platform': '抖音'}, files={'file': ('one.csv', b'date,work_id,views\n2026-11-15,a,100', 'text/csv')})
    admin.post('/api/metrics/import', data={'ip_id': ip2['id'], 'platform': '抖音'}, files={'file': ('two.csv', b'date,work_id,views\n2026-11-15,b,200', 'text/csv')})
    assert admin.get('/api/reports', params={'ip_id': ip['id']}).json()['views'] == 100
    assert users['member'].get('/api/dashboard', params={'ip_id': ip2['id']}).status_code == 403


def test_metric_import_preview_has_no_side_effects(env):
    app, admin, users, ip, team = env
    data = b'date,work_id,views\n2026-11-15,v1,100\n2026-11-15,,bad\n'
    r = admin.post('/api/metrics/import', data={'ip_id': ip['id'], 'platform': '抖音', 'preview': 'true'}, files={'file': ('report.csv', data, 'text/csv')})
    assert r.status_code == 200
    assert r.json()['preview'] is True
    assert len(r.json()['items']) == 1 and len(r.json()['errors']) == 1
    assert admin.get('/api/records/metrics').json() == []


def _make_test_image_bytes(fmt: str = 'PNG', size: tuple[int, int] = (24, 18)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', size, (37, 99, 235)).save(buf, format=fmt)
    return buf.getvalue()


def test_directory_upload_reports_ignored_non_knowledge_files(env):
    app, admin, users, ip, team = env
    png_bytes = _make_test_image_bytes('PNG')
    r = admin.post('/api/knowledge/preview', data={'ip_id': ip['id'], 'category_id': 'product-medical-standard'}, files=[
        ('files', ('我的知识库/产品/服务.md', '服务说明。'.encode(), 'text/markdown')),
        ('files', ('我的知识库/.DS_Store', b'metadata', 'application/octet-stream')),
        ('files', ('我的知识库/图片/封面.png', png_bytes, 'image/png')),
    ])
    assert r.status_code == 200, r.text
    assert len(r.json()['items']) == 2
    assert len(r.json()['ignored']) == 1
    # Any unsupported non-knowledge file (e.g. .ps1) must forbid the entire batch
    bad = admin.post('/api/knowledge/preview', data={'ip_id': ip['id'], 'category_id': 'product-medical-standard'}, files=[
        ('files', ('我的知识库/产品/服务.md', '服务说明。'.encode(), 'text/markdown')),
        ('files', ('我的知识库/同步.ps1', b'Write-Output unsafe', 'text/plain')),
    ])
    assert bad.status_code == 422, bad.text
    assert '禁止整批导入' in bad.json()['detail']


def test_fresh_workspace_has_default_admin_without_initialization(tmp_path):
    client = TestClient(create_app(tmp_path))
    assert client.get('/api/bootstrap').status_code == 404
    response = client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert response.status_code == 200
    assert response.json()['role'] == 'admin'
    assert len(client.get('/api/users').json()) == 1


def test_existing_admin_password_is_not_reset_on_restart(tmp_path):
    from backend.app.manage import reset_password
    app = create_app(tmp_path)
    reset_password(app, 'admin', 'Changed-123456!')
    client = TestClient(create_app(tmp_path))
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 401
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'Changed-123456!'}).status_code == 200
    assert len(client.get('/api/users').json()) == 1


def test_remove_content_in_dependency_order(env):
    from backend.app.db import PlatformAccount, PublishAttempt, PublishTarget, Record

    app, admin, users, ip, _ = env
    draft = admin.post('/api/drafts', json={'ip_id': ip['id'], 'title': '待删除稿件', 'body': '独立口播正文。'}).json()
    draft_url = f"/api/drafts/{draft['id']}"
    assert admin.post(draft_url + '/approve', json={'version': 1}).status_code == 200
    asset = admin.post('/api/assets', data={'draft_id': draft['id']}, files={
        'file': ('sample.mp4', b'\x00\x00\x00\x18ftypmp42' + b'0' * 32, 'video/mp4'),
    }).json()
    asset_url = f"/api/assets/{asset['id']}"
    schedule = admin.post('/api/schedules', json={
        'draft_id': draft['id'], 'platform': '抖音', 'account': '测试账号', 'planned_at': '2026-11-30T10:00:00+08:00',
    }).json()
    schedule_url = f"/api/schedules/{schedule['id']}"
    assert users['member'].delete(schedule_url).status_code == 403
    assert admin.delete(asset_url).status_code == 409
    assert admin.delete(draft_url).status_code == 409
    assert admin.delete(f"/api/ips/{ip['id']}").status_code == 409
    with app.state.Session.begin() as db:
        db.add(PlatformAccount(id='account', node_id='node', vendor_uid='test-account', platform='Douyin'))
        db.add(PublishTarget(
            id='publish-target', schedule_id=schedule['id'], ip_id=ip['id'], draft_id=draft['id'],
            draft_version=1, account_id='account', platform='Douyin', snapshot_hash='test-hash',
            planned_at_utc='2026-11-30T02:00:00+00:00',
        ))
        db.add(PublishAttempt(
            id='publish-attempt', target_id='publish-target', idempotency_key='publish-key', state='QUEUED',
        ))
    assert admin.delete(schedule_url).status_code == 409
    with app.state.Session.begin() as db:
        db.get(PublishAttempt, 'publish-attempt').state = 'UNKNOWN'
    assert admin.delete(schedule_url).status_code == 409
    with app.state.Session.begin() as db:
        db.get(PublishAttempt, 'publish-attempt').state = 'CANCELLED'
    assert users['leader'].delete(schedule_url).status_code == 403
    assert admin.delete(schedule_url).status_code == 200
    assert admin.get('/api/schedules').json() == []
    assert admin.post(f"/api/ops/schedules/{schedule['id']}/dispatch", json={'account_id': 'account'}).status_code == 404
    assert admin.post('/api/ops/publish-tasks/publish-attempt/republish', json={}).status_code == 409
    history = admin.get('/api/ops/publish-tasks').json()
    assert history[0]['removal_reason'] == '发布排期已删除'
    with app.state.Session() as db:
        assert db.get(Record, schedule['id']).payload['deleted_at']
        assert db.get(PublishAttempt, 'publish-attempt').state == 'CANCELLED'
    assert admin.delete(asset_url).status_code == 200
    assert admin.get(asset_url + '/download').status_code == 404
    assert admin.get('/api/assets').json() == []
    assert admin.delete(draft_url).status_code == 200
    assert admin.get(draft_url).status_code == 404
    assert admin.get('/api/drafts').json() == []
    assert users['leader'].delete(f"/api/ips/{ip['id']}").status_code == 403
    assert admin.delete(f"/api/ips/{ip['id']}").status_code == 200
    assert admin.get('/api/ips').json() == []


def test_delete_knowledge_invalidates_approval_and_allows_reimport(env):
    _, admin, users, ip, _ = env
    batch = upload(admin, ip['id']).json()
    doc = admin.post('/api/knowledge/confirm', json={'batch_id': batch['id']}).json()['items'][0]
    doc_url = f"/api/knowledge/{doc['id']}"
    assert admin.patch(doc_url, json={'status': 'verified'}).status_code == 200
    draft = admin.post('/api/drafts', json={
        'ip_id': ip['id'], 'title': '引用稿件', 'body': '事实已人工确认。', 'fact_status': 'verified', 'source_ids': [doc['id']],
    }).json()
    draft_url = f"/api/drafts/{draft['id']}"
    assert admin.post(draft_url + '/approve', json={'version': 1}).status_code == 200
    assert users['member'].delete(doc_url).status_code == 403
    assert admin.delete(doc_url).status_code == 200
    assert admin.get(doc_url).status_code == 404
    assert admin.get(draft_url).json()['approved_version'] is None
    assert admin.get('/api/knowledge').json() == []
    assert admin.post('/api/knowledge/confirm', json={'batch_id': batch['id']}).json()['items'] == []
    second = upload(admin, ip['id']).json()
    assert second['items'][0]['duplicate'] is False
    imported = admin.post('/api/knowledge/confirm', json={'batch_id': second['id']}).json()['items'][0]
    assert imported['id'] != doc['id']


def test_builtin_auxiliary_skills_can_analyze_drafts(env, monkeypatch):
    import httpx
    from backend.app import worker

    class ModelClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            return httpx.Response(200, json={
                'choices': [{'message': {'content': '辅助报告：建议进一步核对客户的保障预算。'}}],
            }, request=httpx.Request('POST', url))

    app, admin, users, ip, _ = env
    monkeypatch.setattr(worker.httpx, 'Client', ModelClient)
    assert admin.put('/api/settings', json={
        'model': {'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'test', 'enabled': True},
    }).status_code == 200
    draft = admin.post('/api/drafts', json={
        'ip_id': ip['id'], 'title': '保障预算稿件', 'body': '先比较预算和现有保障。',
    }).json()
    path = f"/api/drafts/{draft['id']}/analysis"
    assistants = [w for w in admin.get('/api/default-writers').json() if w['kind'] == 'assistant']
    assert len(assistants) == 3
    for writer in assistants:
        params = {
            'ip_id': ip['id'], 'writer_id': writer['id'], 'writer_version': writer['version'],
            'source_version': draft['version'], 'request_id': writer['id'],
        }
        context = admin.post(path + '/context', json=params)
        assert context.is_success, context.text
        assert not context.json().get('structured_output')
        response = admin.post(path, json=params)
        assert response.is_success, response.text
        assert worker.run_once(app)
        completed = admin.get(f"/api/jobs/{response.json()['id']}").json()
        assert completed['status'] == 'completed', completed
        assert completed.get('analysis_id') and not completed.get('draft_id')
    assert admin.get('/api/writers').json() == []
    assert len(admin.get('/api/default-writers').json()) == 8


def test_knowledge_upload_images_limits_and_atomic_zip_validation(env, monkeypatch):
    from backend.app import knowledge as kb_mod
    from backend.app import main as main_mod

    app, admin, users, ip, _ = env
    assert kb_mod.MAX_FILE == 50 * 1024 * 1024
    assert kb_mod.MAX_FILES == 10

    kb_files_dir = app.state.data_dir / 'knowledge-files'
    png_bytes = _make_test_image_bytes('PNG', (64, 48))
    jpg_bytes = _make_test_image_bytes('JPEG', (80, 60))

    # 1. Valid image upload -> preview -> fetch preview image -> confirm -> fetch & download -> delete cleans disk file
    preview = admin.post(
        '/api/knowledge/preview',
        data={'category_id': 'product-medical-standard'},
        files=[
            ('files', ('产品海报.png', png_bytes, 'image/png')),
            ('files', ('费率表.jpg', jpg_bytes, 'image/jpeg')),
        ],
    )
    assert preview.status_code == 200, preview.text
    batch = preview.json()
    assert len(batch['items']) == 2
    png_item = next(it for it in batch['items'] if it['file_name'] == '产品海报.png')
    assert png_item['media_kind'] == 'image'
    assert png_item['image_width'] == 64 and png_item['image_height'] == 48
    assert png_item['preview_url'].startswith(f"/api/knowledge/batch/{batch['id']}/file/")
    prev_img = admin.get(png_item['preview_url'])
    assert prev_img.status_code == 200 and prev_img.headers['content-type'].startswith('image/png')

    confirmed = admin.post('/api/knowledge/confirm', json={'batch_id': batch['id']})
    assert confirmed.status_code == 200, confirmed.text
    docs = confirmed.json()['items']
    assert len(docs) == 2
    png_doc = next(d for d in docs if d.get('file_name') == '产品海报.png')
    assert (kb_files_dir / png_doc['kb_file_id']).is_file()
    inline_res = admin.get(f"/api/knowledge/{png_doc['id']}/file?inline=1")
    assert inline_res.status_code == 200 and inline_res.content == png_bytes
    dl_res = admin.get(f"/api/knowledge/{png_doc['id']}/file")
    assert dl_res.status_code == 200 and 'attachment' in dl_res.headers.get('content-disposition', '').lower()

    for d in docs:
        del_res = admin.delete(f"/api/knowledge/{d['id']}")
        assert del_res.status_code == 200, del_res.text
        assert not (kb_files_dir / d['kb_file_id']).exists()

    # 2. Fake / corrupted image must reject whole batch and write ZERO files
    corrupt = admin.post(
        '/api/knowledge/preview',
        data={'category_id': 'product-medical-standard'},
        files=[
            ('files', ('正常文档.md', '正常内容。'.encode(), 'text/markdown')),
            ('files', ('假图片.png', b'not-a-real-png', 'image/png')),
        ],
    )
    assert corrupt.status_code == 422, corrupt.text
    assert '禁止整批导入' in corrupt.json()['detail']
    assert list(kb_files_dir.glob('*')) == []

    # 3. Direct batch exceeding 10 files must reject whole batch
    eleven_files = [
        ('files', (f'doc_{i}.md', f'第{i}份医疗险说明。'.encode(), 'text/markdown'))
        for i in range(11)
    ]
    too_many = admin.post('/api/knowledge/preview', data={'category_id': 'product-medical-standard'}, files=eleven_files)
    assert too_many.status_code == 422, too_many.text
    assert '10' in too_many.json()['detail']

    # 4. ZIP containing 11 files must reject whole batch
    zip_11_buf = io.BytesIO()
    with zipfile.ZipFile(zip_11_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for i in range(11):
            zf.writestr(f'batch/doc_{i}.md', f'内容 {i}')
    zip_too_many = admin.post(
        '/api/knowledge/preview',
        data={'category_id': 'product-medical-standard'},
        files=[('files', ('eleven.zip', zip_11_buf.getvalue(), 'application/zip'))],
    )
    assert zip_too_many.status_code == 422, zip_too_many.text
    assert '10' in zip_too_many.json()['detail']

    # 5. ZIP with 1 invalid file alongside valid .md and .png -> forbid ENTIRE batch (0 files written)
    bad_zips = [
        ('unsupported.zip', [('ok.md', b'valid text'), ('ok.png', png_bytes), ('evil.sh', b'echo hi')]),
        ('bad_img.zip', [('ok.md', b'valid text'), ('ok.png', png_bytes), ('broken.png', b'corrupt')]),
        ('nested.zip', [('ok.md', b'valid text'), ('inner.zip', zip_11_buf.getvalue())]),
        ('empty_txt.zip', [('ok.md', b'valid text'), ('blank.txt', b'   \n')]),
    ]
    for zname, members in bad_zips:
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for mname, mdata in members:
                zf.writestr(mname, mdata)
        res = admin.post(
            '/api/knowledge/preview',
            data={'category_id': 'product-medical-standard'},
            files=[('files', (zname, zbuf.getvalue(), 'application/zip'))],
        )
        assert res.status_code == 422, (zname, res.text)
        assert '禁止整批导入' in res.json()['detail']
        assert list(kb_files_dir.glob('*')) == []

    # 6. ZIP with valid .md + valid .png + macOS OS metadata -> imports 2 valid items, skips OS metadata cleanly
    good_zip_buf = io.BytesIO()
    with zipfile.ZipFile(good_zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('资料包/产品条款.md', '癌症复发险理赔说明。')
        zf.writestr('资料包/保障表.png', png_bytes)
        zf.writestr('__MACOSX/资料包/._产品条款.md', b'\x00\x05\x16\x07junk')
        zf.writestr('资料包/.DS_Store', b'junk')
    good_zip = admin.post(
        '/api/knowledge/preview',
        data={'category_id': 'product-medical-standard'},
        files=[('files', ('valid_bundle.zip', good_zip_buf.getvalue(), 'application/zip'))],
    )
    assert good_zip.status_code == 200, good_zip.text
    assert len(good_zip.json()['items']) == 2
    assert len(good_zip.json()['ignored']) == 2

    # 7. Single-file size limit enforcement (direct & inside ZIP)
    monkeypatch.setattr(kb_mod, 'MAX_FILE', 1024)
    monkeypatch.setattr(main_mod, 'MAX_FILE', 1024)
    oversize_direct = admin.post(
        '/api/knowledge/preview',
        data={'category_id': 'product-medical-standard'},
        files=[('files', ('big.md', ('超长内容' * 400).encode(), 'text/markdown'))],
    )
    assert oversize_direct.status_code == 422, oversize_direct.text
    oversize_zip_buf = io.BytesIO()
    with zipfile.ZipFile(oversize_zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('small.md', '正常内容。')
        zf.writestr('huge.md', '超长内容' * 400)
    oversize_zip = admin.post(
        '/api/knowledge/preview',
        data={'category_id': 'product-medical-standard'},
        files=[('files', ('mixed.zip', oversize_zip_buf.getvalue(), 'application/zip'))],
    )
    assert oversize_zip.status_code == 422, oversize_zip.text
    assert '禁止整批导入' in oversize_zip.json()['detail']
