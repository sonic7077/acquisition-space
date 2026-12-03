import pytest
from fastapi.testclient import TestClient
from backend.app.main import create_app


@pytest.fixture()
def env(tmp_path):
    app=create_app(tmp_path);c=TestClient(app)
    c.post('/api/auth/login',json={'username':'admin','password':'admin'})
    team=c.post('/api/teams',json={'name':'写手团队'}).json()
    ip=c.post('/api/ips',json={'name':'写手IP','team_id':team['id']}).json()
    users={}
    for role in ['leader','member']:
        c.post('/api/users',json={'username':role,'name':role,'password':'Password-12345','role':role,'team_id':team['id'],'ip_ids':[ip['id']]})
        u=TestClient(app);u.post('/api/auth/login',json={'username':role,'password':'Password-12345'});users[role]=u
    return app,c,ip,users


def answers():
    return ['提供保险咨询服务，年限待核实','35岁家庭，关心预算','保险咨询，价格待核实','资质待核实','预算有限怎么选择；已有保险怎么调整','不承诺收益','不讲迷信','直接说判断，例如先看条款再看价格','无固定口头禅','称呼你，不叫家人们','1500','小红书和视频号，优先视频号']


def writer(c,ip,name='专业顾问'):
    r=c.post('/api/writers',json={'ip_id':ip,'name':name,'answers':answers(),'skill':'viral-rewrite-writer'})
    assert r.status_code==200,r.text
    return r.json()


def ready(c,ip,name='专业顾问'):
    w=writer(c,ip,name)
    w=c.post(f"/api/writers/{w['id']}/compile",json={'version':w['version']}).json()
    r=c.post(f"/api/writers/{w['id']}/activate",json={'version':w['version']})
    assert r.status_code==200,r.text
    return r.json()


def test_questionnaire_compile_and_versions(env):
    app,c,ip,users=env
    refs=c.get('/api/writers/reference');assert refs.status_code==200
    assert len(refs.json()['questions'])==12 and len(refs.json()['templates'])==8
    w=c.post('/api/writers',json={'ip_id':ip['id'],'name':'未完成','answers':[]}).json()
    assert c.post(f"/api/writers/{w['id']}/compile",json={'version':w['version']}).status_code==422
    assert c.post('/api/writers',json={'ip_id':ip['id'],'name':'无效','answers':answers()[:10]+['-1',answers()[11]]}).status_code==422
    w=ready(c,ip['id']);assert w['word_limit']==1500 and w['status']=='active'
    assert '称呼你' in w['skill_text'] and '待核实' in w['skill_text']
    old=w['version'];r=c.patch(f"/api/writers/{w['id']}",json={'version':old,'name':'新名字','answers':answers()})
    assert r.status_code==200 and r.json()['status']=='stale'
    assert c.patch(f"/api/writers/{w['id']}",json={'version':old,'name':'冲突'}).status_code==409
    assert c.post(f"/api/writers/{w['id']}/activate",json={'version':r.json()['version']}).status_code==409
    assert r.json()['history'][-1]['skill_text']==w['skill_text']


def test_permissions_rules_and_defaults(env):
    app,c,ip,users=env;member=users['member'];leader=users['leader']
    w=writer(member,ip['id']);w=member.post(f"/api/writers/{w['id']}/compile",json={'version':w['version']}).json()
    assert member.post(f"/api/writers/{w['id']}/activate",json={'version':w['version']}).status_code==403
    w=leader.post(f"/api/writers/{w['id']}/activate",json={'version':w['version']}).json()
    assert member.patch(f"/api/writers/{w['id']}",json={'version':w['version'],'name':'修改团队生效规则'}).status_code==403
    r=member.post(f"/api/writers/{w['id']}/rules",json={'kind':'replace','title':'不用模糊判断','before':'差不多','after':'请核对合同','source':'manual'})
    assert r.status_code==200,r.text
    rule=r.json()
    assert member.post(f"/api/writers/{w['id']}/rules/{rule['id']}/adopt",json={}).status_code==403
    assert leader.post(f"/api/writers/{w['id']}/rules/{rule['id']}/adopt",json={}).status_code==200
    w=c.get('/api/writers').json()[0];assert w['status']=='stale'
    w=c.post(f"/api/writers/{w['id']}/compile",json={'version':w['version']}).json()
    w=c.post(f"/api/writers/{w['id']}/activate",json={'version':w['version']}).json()
    assert '不用模糊判断' in w['skill_text']
    assert leader.post(f"/api/writers/{w['id']}/default",json={'version':w['version']}).status_code==200
    other=c.post('/api/teams',json={'name':'外组'}).json();outside=c.post('/api/ips',json={'name':'外部IP','team_id':other['id']}).json()
    assert member.post('/api/writers',json={'ip_id':outside['id'],'name':'越权'}).status_code==403
    outsider=ready(c,outside['id'],'别人的写手')
    assert leader.get(f"/api/writers/{outsider['id']}").status_code==403
    assert all(x['ip_id']==ip['id'] for x in member.get('/api/writers').json())


def test_learned_rules_need_three_independent_drafts(env):
    app,c,ip,users=env;w=ready(c,ip['id'])
    rule=c.post(f"/api/writers/{w['id']}/rules",json={'kind':'delete','title':'去掉问候','before':'大家好','after':'','source':'learned'}).json()
    assert c.post(f"/api/writers/{w['id']}/rules/{rule['id']}/adopt",json={'evidence_ids':[]}).status_code==409


def test_exported_skill_ignores_legacy_template_and_retains_answers(env):
    app,c,ip,users=env
    w=ready(c,ip['id'])
    original=c.post('/api/writers',json={'ip_id':ip['id'],'name':'原创写手','answers':answers(),'skill':'original-video-writer'}).json()
    compiled=c.post(f"/api/writers/{original['id']}/compile",json={'version':original['version']}).json()
    for profile in (w,compiled):
        assert profile['skill'] is None and profile['kind'] == 'content'
        assert '内容文体参考' not in profile['skill_text']
        assert '称呼你' in profile['skill_text']
        assert '## 先填' not in profile['skill_text']
        assert '＿＿＿' not in profile['skill_text']


def upload_knowledge(client, title, text, *, verify=True, valid_until=None):
    preview = client.post('/api/knowledge/preview', data={'category_id': 'product-medical-standard'},
                          files={'files': (title + '.md', text.encode(), 'text/markdown')})
    assert preview.status_code == 200, preview.text
    imported = client.post('/api/knowledge/confirm', json={'batch_id': preview.json()['id']})
    assert imported.status_code == 200, imported.text
    document = imported.json()['items'][0]
    if verify:
        verified = client.patch(f"/api/knowledge/{document['id']}",
                                json={'status': 'verified', 'valid_until': valid_until})
        assert verified.status_code == 200, verified.text
        return verified.json()
    return document


def generate_input(ip, **extra):
    return {'ip_id': ip['id'], 'name': '家庭医疗写手', 'industry': '社保断缴',
            'skill': 'original-video-writer', 'answers': answers(), **extra}


def test_generate_combines_valid_shared_knowledge_and_answers(env):
    _, admin, ip, users = env
    automatic = upload_knowledge(users['leader'], '社保断缴咨询流程', '社保断缴后先核对保障生效时间。')
    selected = upload_knowledge(users['leader'], '别的文档', '仅用于用户指定资料测试的正文。')
    upload_knowledge(users['leader'], '社保断缴待核实', '社保断缴情况尚未确认。', verify=False)
    upload_knowledge(users['leader'], '社保断缴历史说明', '社保断缴的旧说明。', valid_until='2000-01-01')

    result = users['leader'].post('/api/writers/generate', json=generate_input(
        ip, knowledge_ids=[selected['id'], selected['id']]))

    assert result.status_code == 200, result.text
    profile = result.json()
    assert profile['status'] == 'active' and profile['ip_id'] == ip['id']
    assert profile['word_limit'] == 1500 and profile['skill'] is None
    assert '称呼你' in profile['skill_text'] and '内容文体参考' not in profile['skill_text']
    assert selected['text'] not in profile['skill_text']
    assert profile['knowledge_ids'] == [selected['id']]
    assert [source['id'] for source in profile['knowledge_sources']] == [selected['id'], automatic['id']]
    for source, document in zip(profile['knowledge_sources'], (selected, automatic)):
        assert source == {key: document[key] for key in ('id', 'title', 'category_id', 'category_path', 'hash')}
    assert admin.get(f"/api/writers/{profile['id']}").json() == profile


def test_regenerate_preserves_versioned_binding_and_rejects_stale_updates(env):
    _, admin, ip, _ = env
    document = upload_knowledge(admin, '服务清单', '各项服务以确认清单为准。')
    data = generate_input(ip, knowledge_ids=[document['id']])
    profile = admin.post('/api/writers/generate', json=data).json()
    assert profile.get('id'), profile
    admin.post(f"/api/writers/{profile['id']}/default", json={'version': profile['version']})
    profile = admin.get(f"/api/writers/{profile['id']}").json()
    update = generate_input(ip, name='改版写手', writer_id=profile['id'], expected_version=profile['version'])

    regenerated = admin.post('/api/writers/generate', json=update)
    assert regenerated.status_code == 200, regenerated.text
    current = regenerated.json()
    assert current['id'] == profile['id'] and current['version'] == profile['version'] + 1
    assert current['status'] == 'active' and current['is_default'] is True
    assert current['knowledge_ids'] == [document['id']]
    assert admin.post('/api/writers/generate', json=update).status_code == 409

    update.update(expected_version=current['version'], knowledge_ids=[])
    cleared = admin.post('/api/writers/generate', json=update).json()
    assert cleared['knowledge_ids'] == []
    assert cleared['knowledge_sources'] == []
    assert cleared['history'][-1]['knowledge_ids'] == [document['id']]
    assert cleared['history'][-1]['knowledge_sources'] == current['knowledge_sources']


def test_generate_enforces_writer_permissions_and_validates_before_saving(env):
    _, admin, ip, users = env
    member = users['member']
    pending = upload_knowledge(admin, '未核实说明', '只供编辑阅读。', verify=False)
    expired = upload_knowledge(admin, '旧说明', '已经过期。', valid_until='2000-01-01')
    for extra in ({'knowledge_ids': [pending['id']]}, {'knowledge_ids': [expired['id']]},
                  {'knowledge_ids': ['missing']}, {'answers': []}, {'skill': 'unknown-skill'}):
        assert admin.post('/api/writers/generate', json=generate_input(ip, **extra)).status_code == 422
    assert admin.get('/api/writers').json() == []

    result = member.post('/api/writers/generate', json=generate_input(ip))
    assert result.status_code == 200, result.text
    profile = result.json()
    assert profile['status'] == 'compiled' and not profile.get('approved_by')
    assert member.post(f"/api/writers/{profile['id']}/activate", json={'version': profile['version']}).status_code == 403
    assert member.post('/api/writers/generate', json=generate_input({'id': 'not-authorized'})).status_code == 403
    active = users['leader'].post(f"/api/writers/{profile['id']}/activate", json={'version': profile['version']}).json()
    forbidden = member.post('/api/writers/generate', json=generate_input(
        ip, writer_id=profile['id'], expected_version=active['version']))
    assert forbidden.status_code == 403
    bad_update = admin.post('/api/writers/generate', json=generate_input(
        ip, writer_id=profile['id'], expected_version=active['version'], knowledge_ids=[expired['id']]))
    assert bad_update.status_code == 422
    assert admin.get(f"/api/writers/{profile['id']}").json() == active


def test_draft_apis_preserve_explicit_bindings_for_the_legacy_compile_route(env):
    _, admin, ip, users = env
    member = users['member']
    preview = member.post('/api/knowledge/preview', data={'category_id': 'product-medical-standard'},
                          files={'files': ('核验资料.md', '用于编辑草稿时选择。'.encode())}).json()
    document = member.post('/api/knowledge/confirm', json={'batch_id': preview['id']}).json()['items'][0]
    assert admin.patch(f"/api/knowledge/{document['id']}", json={'status': 'verified'}).status_code == 200
    created = member.post('/api/writers', json=generate_input(ip, knowledge_ids=[document['id']]))
    assert created.status_code == 200, created.text
    profile = created.json()
    assert profile['status'] == 'draft' and profile['knowledge_ids'] == [document['id']]
    endpoint = f"/api/writers/{profile['id']}"
    updated = member.patch(endpoint, json={'version': profile['version'], 'industry': '保险咨询'})
    assert updated.status_code == 200 and updated.json()['knowledge_ids'] == [document['id']]
    compiled = member.post(endpoint + '/compile', json={'version': updated.json()['version']})
    assert compiled.status_code == 200 and compiled.json()['knowledge_sources'][0]['id'] == document['id']
    cleared = member.patch(endpoint, json={'version': compiled.json()['version'], 'knowledge_ids': []})
    assert cleared.status_code == 200 and cleared.json()['knowledge_ids'] == []



def test_edit_skill_preserves_approval_knowledge_and_drives_new_tasks(env):
    _, client, ip, _ = env
    doc = upload_knowledge(client, '服务清单', '核验后的服务范围。')
    profile = client.post('/api/writers/generate', json=generate_input(ip, knowledge_ids=[doc['id']])).json()
    path = f"/api/writers/{profile['id']}"
    profile = client.post(path + '/default', json={'version': profile['version']}).json()
    text = (
        profile['skill_text'].replace('称呼你，不叫家人们', '称呼各位，不叫家人们')
        + '\n## 私人身份\n个人信息只可进入正式 IP 改写。'
        + '\n## 通用稿表达规则\n先给判断，再用两个步骤解释。'
    )
    response = client.patch(path + '/skill', json={'version': profile['version'], 'skill_text': text})
    assert response.status_code == 200, response.text
    edited = response.json()
    assert edited['skill_text'] == text and edited['version'] == profile['version'] + 1
    for field in ('status', 'approved_by', 'is_default', 'answers', 'word_limit', 'knowledge_ids', 'knowledge_sources'):
        assert edited[field] == profile[field]
    assert edited['history'][-1]['skill_text'] == profile['skill_text']
    assert client.get(path).json()['skill_text'] == text
    assert client.patch(path + '/skill', json={'version': profile['version'], 'skill_text': '打开后其他人已修改'}).status_code == 409
    assert client.patch(path + '/skill', json={'version': edited['version'], 'skill_text': '  \n'}).status_code == 422

    material = client.post('/api/records/materials', json={'title': '保险咨询'}).json()
    args = {'writer_id': edited['id'], 'writer_version': edited['version'], 'reference': '这是口播稿。',
            'transcript_confirmed': True}
    for ip_args, formal in (({}, False), ({'ip_id': ip['id']}, True)):
        result = client.post(f"/api/materials/{material['id']}/writing/context", json={**args, **ip_args})
        assert result.is_success, result.text
        ctx = result.json()
        assert '称呼各位，不叫家人们' in ctx['prompt']
        assert '称呼你，不叫家人们' not in ctx['prompt']
        assert '先给判断，再用两个步骤解释。' in ctx['prompt']
        assert ('个人信息只可进入正式 IP 改写。' in ctx['prompt']) == formal
        assert doc['id'] in [source['id'] for source in ctx['sources']]

    rebuilt = client.post('/api/writers/generate', json=generate_input(
        ip, writer_id=edited['id'], expected_version=edited['version'],
    ))
    assert rebuilt.is_success, rebuilt.text
    current = rebuilt.json()
    assert current['skill_text'] == profile['skill_text']
    assert current['history'][-1]['skill_text'] == text
    assert current['knowledge_ids'] == [doc['id']]


def test_edit_skill_requires_existing_generated_text_and_writer_permissions(env):
    _, admin, ip, users = env
    member = users['member']
    draft = member.post('/api/writers', json=generate_input(ip)).json()
    path = f"/api/writers/{draft['id']}"
    patch = {'version': draft['version'], 'skill_text': '## 通用稿表达规则\n先回答问题。'}
    assert member.patch(path + '/skill', json=patch).status_code == 409
    compiled = member.post(path + '/compile', json={'version': draft['version']}).json()
    edited = member.patch(path + '/skill', json={**patch, 'version': compiled['version']})
    assert edited.is_success, edited.text
    profile = edited.json()
    assert profile['status'] == 'compiled' and not profile.get('approved_by')
    confirmed = users['leader'].post(path + '/activate', json={'version': profile['version']}).json()
    assert member.patch(path + '/skill', json={**patch, 'version': confirmed['version']}).status_code == 403
    archived = admin.post(path + '/archive', json={'version': confirmed['version']}).json()
    assert admin.patch(path + '/skill', json={**patch, 'version': archived['version']}).status_code == 409


def test_standalone_ip_and_material_writer_context(env):
    _, admin, _, _ = env
    response = admin.post('/api/ips', json={
        'name': '独立IP', 'profile': '这段身份档案不能进入通用改写',
        'writing_skill': '独立IP附加写作规则',
    })
    assert response.is_success, response.text
    ip = response.json()
    assert 'team_id' not in ip and ip['writing_skill'] == '独立IP附加写作规则'
    profile = admin.post('/api/writers/generate', json={
        'ip_id': ip['id'], 'name': '通用改写写手', 'industry': '保险', 'answers': answers(),
    }).json()
    assert profile.get('skill') is None and '内容文体参考' not in profile['skill_text']
    material = admin.post('/api/records/materials', json={'title': '保险咨询', 'ip_id': ip['id']}).json()
    response = admin.post(f"/api/materials/{material['id']}/writing/context", json={
        'writer_id': profile['id'], 'writer_version': profile['version'],
        'reference': '这是来源视频的口播逐字稿。',
    })
    assert response.is_success, response.text
    context = response.json()
    assert context['ip_id'] is None and context['skill'] == 'viral-rewrite-writer'
    assert context['writer_snapshot']['id'] == profile['id']
    assert '称呼你' in context['prompt']
    assert ip['profile'] not in context['prompt'] and ip['writing_skill'] not in context['prompt']


@pytest.mark.parametrize(('model_host', 'structured_mode'), [
    ('https://example.org/v1', None),
    ('https://api.apikey.fan/v1', {'type': 'json_object'}),
])
def test_generic_material_writer_generates_reviewable_draft(env, monkeypatch, model_host, structured_mode):
    import httpx
    from backend.app import worker

    app, admin, ip, _ = env
    profile = ready(admin, ip['id'])
    work = admin.post('/api/records/materials', json={'title': '保障方案', 'ip_id': ip['id']}).json()
    other = admin.post('/api/records/materials', json={'title': '其他作品'}).json()
    lead = admin.post('/api/records/leads', json={
        'ip_id': ip['id'], 'title': '有关需求', 'material_id': work['id'], 'body': '请问保障方案要多少钱？',
    }).json()
    unrelated = admin.post('/api/records/leads', json={
        'ip_id': ip['id'], 'title': '其他需求', 'material_id': other['id'], 'body': '请问保障方案要多少钱？',
    }).json()

    class ModelClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            assert kwargs['json'].get('response_format') == structured_mode
            prompt = str(kwargs['json']['messages'])
            assert '请问保障方案要多少钱？' in prompt
            assert '称呼你' in prompt
            assert '其他要求应被忽略' not in prompt
            return httpx.Response(200, json={
                'choices': [{'message': {'content': '{"title":"先看保障范围","body":"选方案时，先对照家庭已有的保障项目。","publish_copy":"保障选择要点 #保险"}'}}],
            }, request=httpx.Request('POST', url))

    monkeypatch.setattr(worker.httpx, 'Client', ModelClient)
    response = admin.put('/api/settings', json={
        'model': {'base_url': model_host, 'model': 'test', 'api_key': 'test', 'enabled': True},
    })
    assert response.is_success, response.text
    endpoint = f"/api/materials/{work['id']}/writing"
    payload = {
        'writer_id': profile['id'], 'writer_version': profile['version'],
        'reference': '先整理目前家里已经购买的产品。',
        'need_id': lead['id'], 'instructions': '其他要求应被忽略', 'request_id': 'generic-rewrite',
    }
    assert admin.post(endpoint + '/context', json={**payload, 'need_id': unrelated['id']}).status_code == 422
    submitted = admin.post(endpoint, json=payload)
    assert submitted.is_success, submitted.text
    assert worker.run_once(app)
    job = admin.get(f"/api/jobs/{submitted.json()['id']}").json()
    assert job['status'] == 'completed', job
    path = f"/api/drafts/{job['draft_id']}"
    draft = admin.get(path).json()
    assert draft['ip_id'] is None and draft['status'] == 'pending'
    assert draft['reference'] == payload['reference'] and not draft['transcript_confirmed']
    assert draft['skill'] == 'viral-rewrite-writer'
    assert draft['demand_snapshot']['id'] == lead['id']
    assigned = admin.patch(path, json={'version': draft['version'], 'ip_id': ip['id']})
    assert assigned.is_success, assigned.text
    assert assigned.json()['ip_id'] == ip['id']
    assert admin.patch(path, json={'version': assigned.json()['version'], 'ip_id': other['id']}).status_code == 409


def test_startup_detaches_existing_writer_and_ip_bindings(env, tmp_path):
    from sqlalchemy import select
    from backend.app.db import Record, User

    app, admin, ip, users = env
    writer = ready(admin, ip['id'])
    old_text = writer['skill_text'] + '\n## 内容文体参考：复刻口播\n旧模板规则'
    with app.state.Session.begin() as db:
        leader = db.scalar(select(User).where(User.username == 'leader'))
        leader.ip_ids = []
        member = db.scalar(select(User).where(User.username == 'member'))
        member.ip_ids = []
        old_ip = db.get(Record, ip['id'])
        old_ip.payload = {**old_ip.payload, 'team_id': leader.team_id}
        old_writer = db.get(Record, writer['id'])
        old_writer.payload = {**old_writer.payload, 'skill': 'viral-rewrite-writer', 'skill_text': old_text}

    restarted = create_app(tmp_path)
    second_restart = create_app(tmp_path)
    for runtime in (restarted, second_restart):
        with runtime.state.Session() as db:
            leader = db.scalar(select(User).where(User.username == 'leader'))
            assert leader.ip_ids == [ip['id']]
            assert 'team_id' not in db.get(Record, ip['id']).payload
            profile = db.get(Record, writer['id']).payload
            assert profile['skill'] is None and profile['status'] == 'active'
            assert profile['version'] == writer['version'] + 1
            assert '旧模板规则' not in profile['skill_text']
            assert profile['history'][-1]['skill_text'] == old_text
    assert users['leader'].get('/api/ips').json()[0]['id'] == ip['id']
    assert users['member'].get('/api/ips').json() == []


def test_ip_content_skill_selection_validation_and_permissions(env):
    _, admin, _, users = env
    created = admin.post('/api/ips', json={'name': '新 IP', 'writing_skill_id': 'gzh-writer'})
    assert created.is_success, created.text
    ip = created.json()
    assert ip['writing_skill_id'] == 'gzh-writer'
    assert admin.post('/api/ips', json={
        'name': '辅助 Skill 无效', 'writing_skill_id': 'writer-self-evolve',
    }).status_code == 422
    path = f"/api/ips/{ip['id']}"
    assert users['leader'].patch(path, json={'writing_skill_id': 'moments-writer'}).status_code == 403
    assert users['member'].patch(path, json={'writing_skill_id': 'moments-writer'}).status_code == 403
    assert admin.patch(path, json={'writing_skill_id': False}).status_code == 422
    assert admin.patch(path, json={'writing_skill_id': 'customer-needs-miner'}).status_code == 422
    assert admin.patch(path, json={'name': '编辑 IP'}).json()['writing_skill_id'] == 'gzh-writer'
    assert admin.patch(path, json={'writing_skill_id': ''}).json()['writing_skill_id'] == ''
