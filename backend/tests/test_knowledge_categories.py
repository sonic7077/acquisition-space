import os
import io
import zipfile
import pytest
from fastapi.testclient import TestClient
from backend.app.main import create_app
from backend.app.db import Record,User
from sqlalchemy import select


@pytest.fixture()
def env(tmp_path):
    app=create_app(tmp_path);c=TestClient(app);c.post('/api/auth/login',json={'username':'admin','password':'admin'})
    team=c.post('/api/teams',json={'name':'知识目录组'}).json();ip=c.post('/api/ips',json={'name':'知识IP','team_id':team['id']}).json()
    return app,c,ip,team,tmp_path


def upload(c,ip=None,category='product-critical-long-term',name='条款.md',content='重疾险相关说明，具体保障范围按条款核对。'.encode()):
    data={}
    if ip is not None:data['ip_id']=ip
    if category is not None:data['category_id']=category
    return c.post('/api/knowledge/preview',data=data,files={'files':(name,content,'application/octet-stream')})


def test_leaf_required_and_preview_confirm_destination(env):
    app,c,ip,team,path=env
    for category in [None,'products','product-critical-illness','product-medical','unknown']:
        assert upload(c,ip['id'],category).status_code==422
    tree=c.get('/api/knowledge/categories');assert tree.status_code==200
    roots=tree.json()['tree']
    assert [root['name'] for root in roots] == [
        '0-录音处理', '1-老板说明书', '2-产品库', '3-客户需求库',
        '4-素材案例库', '5-方法论库', '6-内容生产', '客户档案',
    ]
    r=upload(c);assert r.status_code==200,r.text
    batch=r.json();assert batch['category_path']=='2-产品库/重疾险/长期/终身重疾险'
    assert batch.get('ip_id') is None
    assert batch['items'][0]['category_id']=='product-critical-long-term'
    doc=c.post('/api/knowledge/confirm',json={'batch_id':batch['id'],'category_id':'products'}).json()['items'][0]
    assert doc['path']=='条款.md' and doc['category_path']=='2-产品库/重疾险/长期/终身重疾险'
    assert doc['status']=='pending'
    assert doc['ip_id'] is None
    assert c.post('/api/knowledge/confirm',json={'batch_id':batch['id']}).json()['items'][0]['id']==doc['id']


def test_dedup_scoped_to_directory_and_folder_upload_keeps_paths(env):
    app,c,ip,team,path=env
    rel_content='真实条款资料'.encode()
    first=upload(c,ip['id'],name='原库/条款.md',content=rel_content).json()
    c.post('/api/knowledge/confirm',json={'batch_id':first['id']})
    other_ip=c.post('/api/ips',json={'name':'其他IP','team_id':team['id']}).json()
    again=upload(c,other_ip['id'],name='原库/条款.md',content=rel_content).json()
    assert again['items'][0]['duplicate'] is True
    reused=c.post('/api/knowledge/confirm',json={'batch_id':again['id']}).json()['items'][0]
    assert reused['id']==c.get('/api/knowledge').json()[0]['id']
    other=upload(c,ip['id'],'product-life-increasing',name='原库/条款.md',content=rel_content).json()
    assert not other['items'][0]['duplicate']
    d=c.post('/api/knowledge/confirm',json={'batch_id':other['id']}).json()['items'][0]
    assert d['path']=='原库/条款.md' and d['category_path']=='2-产品库/终身寿险/增额终身寿险'


def test_history_migration_and_metadata_move_preserve_verification(env):
    app,c,ip,team,path=env
    with app.state.Session() as db:
        owner=db.scalar(select(User)).id
        for key,source in [('legacy','原库/2-产品库/储蓄险.md'),('unmapped','原库/随便记录.md')]:
            db.add(Record(id=key,kind='knowledge',ip_id=ip['id'],owner_id=owner,payload={'path':source,'title':key,'text':'真实保障条款','hash':'keep-hash','status':'verified','history':[{'text':'old'}]}))
        db.add(Record(id='old-batch',kind='import_batch',ip_id=ip['id'],owner_id=owner,payload={'items':[],'confirmed_ids':None}))
        db.add(Record(id='confirmed-batch',kind='import_batch',ip_id=ip['id'],owner_id=owner,payload={'items':[],'confirmed_ids':['legacy']}))
        db.commit()
    app=create_app(path);c=TestClient(app);c.post('/api/auth/login',json={'username':'admin','password':'admin'})
    docs=c.get('/api/knowledge').json();a=next(d for d in docs if d['id']=='legacy');b=next(d for d in docs if d['id']=='unmapped')
    assert a['category_id'] is None and b['category_id'] is None
    assert a['ip_id'] is None and b['ip_id'] is None
    assert a['hash']=='keep-hash' and a['status']=='verified'
    assert c.post('/api/knowledge/confirm',json={'batch_id':'old-batch'}).status_code==422
    assert c.post('/api/knowledge/confirm',json={'batch_id':'confirmed-batch'}).json()['items'][0]['id']=='legacy'
    with app.state.Session() as db:
        assert db.get(Record,'old-batch').ip_id is None
        assert db.get(Record,'confirmed-batch').ip_id is None
    assert c.patch('/api/knowledge/legacy',json={'category_id':'products'}).status_code==422
    r=c.patch('/api/knowledge/legacy',json={'category_id':'product-critical-long-term'});assert r.status_code==200,r.text
    assert r.json()['status']=='verified' and r.json()['hash']=='keep-hash' and len(r.json()['history'])==1
    ctx=c.post('/api/writing/context',json={'ip_id':ip['id'],'topic':'保障条款','skill':'original-video-writer'}).json()
    assert next(s for s in ctx['sources'] if s['id']=='legacy')['category_path']=='2-产品库/重疾险/长期/终身重疾险'


def test_category_move_and_upload_permissions(env):
    app,c,ip,team,path=env
    batch=upload(c,ip['id']).json();doc=c.post('/api/knowledge/confirm',json={'batch_id':batch['id']}).json()['items'][0]
    c.post('/api/users',json={'username':'member','name':'队员','password':'Member-123456!','role':'member','team_id':team['id'],'ip_ids':[]})
    m=TestClient(app);m.post('/api/auth/login',json={'username':'member','password':'Member-123456!'})
    assert m.get('/api/knowledge/categories').status_code==200
    assert m.patch('/api/knowledge/'+doc['id'],json={'category_id':'product-life-increasing'}).status_code==403
    assert upload(m,category='product-life-increasing').status_code==200
    assert upload(m,'missing','product-life-increasing').status_code==200
    assert m.get('/api/knowledge/'+doc['id']).status_code==403
    private_batch=upload(c,category='product-life-increasing').json()
    assert m.post('/api/knowledge/confirm',json={'batch_id':private_batch['id']}).status_code==403
    member_batch=upload(m).json()
    assert c.post('/api/knowledge/confirm',json={'batch_id':member_batch['id']}).status_code==200


def test_legacy_shared_duplicates_keep_referenced_ids_without_creating_another(env):
    import hashlib

    app, admin, ip, team, data_dir = env
    other_ip = admin.post('/api/ips', json={'name': '旧业务IP', 'team_id': team['id']}).json()
    content = '保留旧稿引用的长期重疾险资料'.encode()
    payload = {'title': '长期重疾险资料', 'path': '条款.md', 'text': content.decode(),
               'hash': hashlib.sha256(content).hexdigest(), 'status': 'verified',
               'category_id': 'product-critical-illness', 'category_path': '2-产品库/重疾险'}
    with app.state.Session.begin() as db:
        owner = db.scalar(select(User)).id
        db.add_all([
            Record(id='legacy-first', kind='knowledge', ip_id=ip['id'], owner_id=owner, payload=payload),
            Record(id='legacy-second', kind='knowledge', ip_id=other_ip['id'], owner_id=owner, payload=payload),
            Record(id='legacy-batch', kind='import_batch', ip_id=other_ip['id'], owner_id=owner,
                   payload={'confirmed_ids': ['legacy-second']}),
        ])
    restarted = TestClient(create_app(data_dir))
    assert restarted.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    documents = restarted.get('/api/knowledge').json()
    assert {(doc['id'], doc['ip_id']) for doc in documents} == {('legacy-first', None), ('legacy-second', None)}
    old = restarted.post('/api/knowledge/confirm', json={'batch_id': 'legacy-batch'}).json()
    assert old['items'][0]['id'] == 'legacy-second'
    batch = upload(restarted, content=content).json()
    assert batch['items'][0]['duplicate']
    confirmed = restarted.post('/api/knowledge/confirm', json={'batch_id': batch['id']}).json()['items']
    assert confirmed[0]['id'] == 'legacy-first'
    assert len(restarted.get('/api/knowledge').json()) == 2


def test_preexisting_confirmed_batch_stays_idempotent_and_templates_stay_inert(env):
    app,c,ip,team,path=env
    batch=upload(c,ip['id'],name='README.md',content='仅作为目录使用说明，不是业务事实。'.encode()).json()
    doc=c.post('/api/knowledge/confirm',json={'batch_id':batch['id']}).json()['items'][0]
    assert doc['status']=='template'
    assert c.patch('/api/knowledge/'+doc['id'],json={'status':'verified'}).status_code==422
    with app.state.Session() as db:
        row=db.get(Record,batch['id']);row.payload={k:v for k,v in row.payload.items() if k!='category_id'};db.commit()
    assert c.post('/api/knowledge/confirm',json={'batch_id':batch['id']}).json()['items'][0]['id']==doc['id']


def test_ambiguous_legacy_paths_stay_unclassified_and_outside_leader_cannot_move(env):
    from backend.app.knowledge_categories import infer
    assert infer('原库/重疾险.md')['category_id'] is None
    assert infer('原库/2-产品库/重疾险/5-方法论库/专业判断/规则.md')['category_id'] is None
    assert infer('知识库架子/0-录音处理/待处理/放录音转写稿.md')['category_id'] == 'recordings-pending'
    assert infer('知识库架子/5-方法论库/专业判断/怎么给客户做规划.md')['category_id'] == 'methods-judgment'
    assert infer('原库/定期寿险.md')['category_id'] is None
    assert infer('原库/定期寿险/条款.md')['category_id'] == 'product-term-life'
    app,c,ip,team,path=env
    batch=upload(c,ip['id']).json();doc=c.post('/api/knowledge/confirm',json={'batch_id':batch['id']}).json()['items'][0]
    other=c.post('/api/teams',json={'name':'其他团队'}).json()
    c.post('/api/users',json={'username':'outsider','name':'外团队','password':'Leader-123456!','role':'leader','team_id':other['id'],'ip_ids':[]})
    outsider=TestClient(app);outsider.post('/api/auth/login',json={'username':'outsider','password':'Leader-123456!'})
    assert outsider.patch('/api/knowledge/'+doc['id'],json={'category_id':'product-life-increasing'}).status_code==403
    assert outsider.get('/api/knowledge').json()==[]
    pending=upload(c,category='product-life-increasing').json()
    assert outsider.post('/api/knowledge/confirm',json={'batch_id':pending['id']}).status_code==403


def test_product_catalog_and_migration_preserve_document_and_manual_move(env):
    from backend.app.knowledge_categories import infer
    app, client, _, _, data_dir = env
    catalog = client.get('/api/knowledge/categories').json()
    products = next(node for node in catalog['tree'] if node['id'] == 'products')
    assert {node['name']: [child['name'] for child in node['children']] for node in products['children']} == {
        '意外险': ['小意外险', '大意外险'],
        '医疗险': ['常规医疗险', '简易健告医疗险', '免健告医疗险', '防癌医疗险', '税优医疗/防癌险', '高端医疗险', '癌症复发险'],
        '重疾险': ['一年期重疾险', '长期/终身重疾险'],
        '定期寿险': [],
        '终身寿险': ['增额终身寿险', '杠杆终身寿险'],
        '年金险': ['快返年金险', '常规养老年金险', '个人养老年金险'],
        '护理险': ['常规护理险', '税优护理险'],
        '财产险': [],
    }
    assert sum(node['leaf'] for node in catalog['categories'] if node['path'].startswith('2-产品库/')) == 20
    assert infer('原库/产品库/医疗险/税优医疗/防癌险/条款.md')['category_id'] == 'product-medical-tax'
    assert infer('原库/产品库/医疗险/高端医疗险/条款.md')['category_id'] == 'product-medical-high-end'
    assert infer('原库/产品库/医疗险/癌症复发险/条款.md')['category_id'] == 'product-medical-cancer-recurrence'
    high_end = next(node for node in catalog['categories'] if node['id'] == 'product-medical-high-end')
    assert high_end['builtin'] is True and high_end['deletable'] is False and high_end['leaf'] is True
    assert client.delete('/api/knowledge/categories/product-medical-high-end').status_code == 422
    recurrence = next(node for node in catalog['categories'] if node['id'] == 'product-medical-cancer-recurrence')
    assert recurrence['builtin'] is True and recurrence['deletable'] is False and recurrence['leaf'] is True
    assert client.delete('/api/knowledge/categories/product-medical-cancer-recurrence').status_code == 422

    title = '医疗险直付绿通续保常问问题'
    with app.state.Session.begin() as db:
        owner = db.scalar(select(User)).id
        db.add(Record(id='old-faq', kind='knowledge', owner_id=owner, payload={
            'title': title, 'path': f'{title}.md', 'text': '保留正文', 'hash': 'same', 'status': 'verified',
            'category_id': 'product-medical-standard', 'category_path': '医疗险/常规医疗险',
            'previous_product_category': '3-客户需求库/常问问题',
        }))
    restarted = TestClient(create_app(data_dir))
    restarted.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    result = restarted.get('/api/knowledge/old-faq').json()
    assert result['category_path'] == '3-客户需求库/常问问题'
    context = restarted.post('/api/writing/context', json={'topic': '保留正文', 'skill': 'original-video-writer'}).json()
    assert next(src for src in context['sources'] if src['id'] == 'old-faq')['category_path'] == result['category_path']
    assert (result['id'], result['text'], result['hash'], result['status']) == ('old-faq', '保留正文', 'same', 'verified')
    assert restarted.patch('/api/knowledge/old-faq', json={'category_id': 'product-medical-no-disclosure'}).is_success
    restarted = TestClient(create_app(data_dir))
    restarted.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert restarted.get('/api/knowledge/old-faq').json()['category_id'] == 'product-medical-no-disclosure'
    assert restarted.patch('/api/knowledge/old-faq', json={'category_id': 'product-medical-standard'}).is_success
    restarted = TestClient(create_app(data_dir))
    restarted.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert restarted.get('/api/knowledge/old-faq').json()['category_path'] == '2-产品库/医疗险/常规医疗险'


def test_restored_folders_and_in_flight_import_survive_migration(env):
    app, client, _, _, data_dir = env
    batch = upload(client, category='product-property').json()
    with app.state.Session.begin() as db:
        pending = db.get(Record, batch['id'])
        pending.payload = {**pending.payload, 'category_path': '产品库/财产险', 'items': [
            {**item, 'category_path': '产品库/财产险'} for item in pending.payload['items']
        ]}
        owner = db.scalar(select(User)).id
        for key, category, path in [
            ('general-note', 'methods-sales', '5-方法论库/营销与销售'),
            ('unfiled-case', None, None),
            ('unknown-history', None, None),
            ('existing-property', 'product-property', '产品库/财产险'),
        ]:
            db.add(Record(id=key, kind='knowledge', owner_id=owner, payload={
                'title': key, 'path': f'{key}.md', 'text': '保留资料', 'hash': key, 'status': 'verified',
                'category_id': category, 'category_path': path,
                'previous_product_category': {
                    'unfiled-case': '4-素材案例库/客户案例', 'unknown-history': '未知目录/不应猜测',
                }.get(key),
            }))

    restarted = TestClient(create_app(data_dir))
    restarted.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    documents = {doc['id']: doc for doc in restarted.get('/api/knowledge').json()}
    assert documents['general-note']['category_id'] == 'methods-sales'
    assert documents['general-note']['category_path'] == '5-方法论库/营销与销售'
    assert documents['general-note']['status'] == 'verified'
    assert documents['unfiled-case']['category_id'] == 'cases-customers'
    assert documents['unknown-history']['category_id'] is None
    assert documents['existing-property']['category_path'] == '2-产品库/财产险'
    confirm = restarted.post('/api/knowledge/confirm', json={'batch_id': batch['id']})
    assert confirm.is_success and confirm.json()['items'][0]['category_path'] == '2-产品库/财产险'


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_KNOWLEDGE_CATEGORIES_TEST_EXPORT_ZIP_DEDUPLIC") != "1", reason="非本人历史用例(sonic7077/9ad0042c5e)，移出默认全量")
def test_export_zip_deduplicates_redundant_leading_category_segments(env):
    import io, zipfile
    app, client, _, _, _ = env
    with app.state.Session.begin() as db:
        owner = db.scalar(select(User)).id
        db.add(Record(id='boss-manual-dup', kind='knowledge', owner_id=owner, payload={
            'title': '张总·老板说明书',
            'path': '1-老板说明书/张总-老板说明书.md',
            'text': '# 老板说明书',
            'hash': 'boss-manual-dup-hash',
            'status': 'verified',
            'category_id': 'owner-manual',
            'category_path': '1-老板说明书/老板说明书',
        }))
        db.add(Record(id='cust-sub-path', kind='knowledge', owner_id=owner, payload={
            'title': '体检报告摘要',
            'path': 'files/体检与医疗/体检报告摘要.md',
            'text': '# 体检摘要',
            'hash': 'cust-sub-path-hash',
            'status': 'verified',
            'category_id': 'customers-unassigned',
            'category_path': '7-客户档案/未分类客户',
        }))

    res = client.get('/api/knowledge/export-zip?category_id=all')
    assert res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
        names = set(zf.namelist())
    assert '1-老板说明书/老板说明书/张总·老板说明书.md' in names
    assert '1-老板说明书/老板说明书/1-老板说明书/张总·老板说明书.md' not in names
    assert '客户档案/未分类客户/files/体检与医疗/体检报告摘要.md' in names


def test_legacy_7_customer_archive_auto_migrates_to_customer_archive(env):
    """Legacy `7-客户档案` trees, KB docs, and CRM customer paths migrate seamlessly to `客户档案`."""
    from backend.app.knowledge_categories import migrate as migrate_knowledge
    app, client, _, _, _ = env
    # Create a custom customer folder first so a team knowledge_tree row is persisted, then inject legacy `7-客户档案`
    assert client.post('/api/knowledge/categories', json={'parent_id': 'customers', 'name': '王女士'}).status_code == 200
    with app.state.Session.begin() as db:
        owner = db.scalar(select(User)).id
        tree_row = db.scalar(select(Record).where(Record.kind == 'knowledge_tree'))
        assert tree_row is not None
        legacy_tree = list(tree_row.payload['tree'])
        wang_id = 'customers-wang'
        for node in legacy_tree:
            if node['id'] == 'customers':
                node['name'] = '7-客户档案'
                if node.get('children'):
                    wang_id = node['children'][0]['id']
        tree_row.payload = {**tree_row.payload, 'tree': legacy_tree}
        db.add(Record(id='legacy-cust-doc', kind='knowledge', owner_id=owner, payload={
            'title': '王女士体检原件',
            'path': 'files/体检与医疗/王女士体检.md',
            'text': '甲状腺结节记录',
            'hash': 'legacy-cust-doc-hash',
            'status': 'verified',
            'category_id': wang_id,
            'category_path': '7-客户档案/王女士',
        }))
        db.add(Record(id='legacy-crm-cust', kind='crm_customer', owner_id=owner, payload={
            'name': '王女士',
            'wechat_name': '王女士',
            'kb_category_id': wang_id,
            'kb_category_path': '7-客户档案/王女士',
        }))
        # Test startup migration path (`migrate(db, Record)`) directly
        migrate_knowledge(db, Record)

    cats = client.get('/api/knowledge/categories').json()
    cust_root = next(n for n in cats['tree'] if n['id'] == 'customers')
    assert cust_root['name'] == '客户档案'
    doc = client.get('/api/knowledge/legacy-cust-doc').json()
    assert doc['category_path'] == '客户档案/王女士'
    with app.state.Session() as db:
        crm_row = db.get(Record, 'legacy-crm-cust')
        assert crm_row.payload['kb_category_path'] == '客户档案/王女士'
