"""Regression cases from the 2026-11-21 whole-system rules audit."""
import pytest
from fastapi.testclient import TestClient
from backend.app.main import create_app


@pytest.fixture()
def env(tmp_path):
    app = create_app(tmp_path)
    admin = TestClient(app, raise_server_exceptions=False)
    admin.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    team = admin.post('/api/teams', json={'name': '规则核查组'}).json()
    ip = admin.post('/api/ips', json={'name': '保险核查IP', 'team_id': team['id']}).json()
    admin.post('/api/users', json={'username': 'auditor', 'password': 'Audit-123456!', 'name': '队员', 'role': 'member', 'team_id': team['id'], 'ip_ids': [ip['id']]})
    member = TestClient(app, raise_server_exceptions=False)
    member.post('/api/auth/login', json={'username': 'auditor', 'password': 'Audit-123456!'})
    return app, admin, member, ip


def verified_draft(admin, ip, owner=None):
    draft = (owner or admin).post('/api/drafts', json={'ip_id': ip['id'], 'title': '保险说明', 'body': '这是经过人工核实的服务说明。'}).json()
    return admin.patch('/api/drafts/'+draft['id'], json={'version': draft['version'], 'fact_status': 'verified'}).json()


def test_editing_verified_facts_requires_new_verification(env):
    _, admin, member, ip = env
    d = verified_draft(admin, ip, member)
    result = member.patch('/api/drafts/'+d['id'], json={'version': d['version'], 'body': '替换了具体服务范围及承诺内容。'})
    assert result.status_code == 200
    assert result.json()['fact_status'] == 'pending'
    assert admin.post('/api/drafts/'+d['id']+'/approve', json={'version': d['version'] + 1}).status_code == 409
    confirmed = admin.patch('/api/drafts/'+d['id'], json={'version': d['version'] + 1, 'body': '重新核实的服务内容。', 'fact_status': 'verified'})
    assert confirmed.status_code == 200 and confirmed.json()['fact_status'] == 'verified'


def test_edit_invalidates_staged_schedule_but_preserves_cancelled(env):
    _, admin, member, ip = env
    d = verified_draft(admin, ip, member)
    assert admin.post('/api/drafts/'+d['id']+'/approve', json={'version': d['version']}).status_code == 200
    assert member.post('/api/assets', data={'draft_id': d['id']}, files={'file': ('audit.mp4', b'\0\0\0\x18ftypmp42'+b'0'*32, 'video/mp4')}).status_code == 200
    rows = []
    for account in ('准备发布', '已取消'):
        s = member.post('/api/schedules', json={'draft_id': d['id'], 'platform': '抖音', 'account': account, 'planned_at': '2026-12-01T10:00:00+08:00'}).json()
        member.patch('/api/schedules/'+s['id'], json={'status': 'staged' if account=='准备发布' else 'cancelled'})
        rows.append(s)
    member.patch('/api/drafts/'+d['id'], json={'version': d['version'], 'body': '改过之后需要重新审稿。'})
    got = {r['id']: r for r in member.get('/api/schedules').json()}
    assert got[rows[0]['id']]['status'] == 'needs_review'
    assert got[rows[1]['id']]['status'] == 'cancelled'


@pytest.mark.parametrize('kind,patch', [
    ('materials', {'title': ['非法标题']}),
    ('materials', {'interaction_snapshots': 'broken'}),
    ('materials', {'likes': '一万'}),
    ('leads', {'body': ['非法评论']}),
    ('authors', {'followers': -10}),
    ('materials', {'published_at': 'not-a-date'}),
])
def test_invalid_record_inputs_are_rejected_without_breaking_library(env, kind, patch):
    _, _, member, ip = env
    r = member.post('/api/records/'+kind, json={'title': '异常输入', 'ip_id': ip['id'], **patch})
    assert r.status_code == 422
    assert member.get('/api/records/'+kind).status_code == 200


def test_null_draft_body_is_validation_error(env):
    _, admin, _, ip = env
    assert admin.post('/api/drafts', json={'ip_id': ip['id'], 'title': '空输入', 'body': None}).status_code == 422


def test_failed_model_raw_output_is_private_to_submitter_and_admin(env):
    from backend.app.db import Record
    _, admin, member, ip = env
    app=env[0]
    with app.state.Session() as db:
        owner=admin.get('/api/auth/me').json()['id']
        row=Record(kind='jobs',ip_id=ip['id'],owner_id=owner,payload={'status':'failed','error':'模型格式无效','raw_output':'提交者私有研究评论原文','context':{'prompt':'私有提示'}})
        db.add(row);db.commit()
    assert admin.get('/api/jobs').json()[0]['raw_output']=='提交者私有研究评论原文'
    r=member.get('/api/jobs')
    assert r.status_code==200 and '私有' not in r.text
    assert r.json()==[]


def test_knowledge_change_preserves_cancelled_and_unknown_schedule(env):
    from backend.app.db import Record
    app, admin, _, ip=env
    batch=admin.post('/api/knowledge/preview',data={'ip_id':ip['id'],'category_id':'product-medical-standard'},files={'files':('保险服务.md','保险咨询的范围经过核实。'.encode(),'text/markdown')}).json()
    doc=admin.post('/api/knowledge/confirm',json={'batch_id':batch['id']}).json()['items'][0]
    admin.patch('/api/knowledge/'+doc['id'],json={'status':'verified'})
    d=admin.post('/api/drafts',json={'ip_id':ip['id'],'title':'来源测试','body':'根据核实资料说明服务范围。','fact_status':'verified','source_ids':[doc['id']]}).json()
    with app.state.Session() as db:
        for state in ('cancelled','unknown','staged'):
            db.add(Record(id='schedule-'+state,kind='schedules',ip_id=ip['id'],payload={'draft_id':d['id'],'status':state}))
        db.commit()
    assert admin.patch('/api/knowledge/'+doc['id'],json={'status':'archived'}).status_code==200
    rows={r['id']:r for r in admin.get('/api/schedules').json()}
    assert rows['schedule-cancelled']['status']=='cancelled'
    assert rows['schedule-unknown']['status']=='unknown'
    assert rows['schedule-staged']['status']=='needs_review'


def test_repeated_publish_evidence_update_preserves_first_publish_time(env):
    from backend.app.db import Record
    app,admin,member,ip=env
    d=verified_draft(admin,ip)
    admin.post('/api/drafts/'+d['id']+'/approve',json={'version':d['version']})
    owner=member.get('/api/auth/me').json()['id']
    first='2026-11-20T10:00:00+00:00'
    with app.state.Session() as db:
        db.add(Record(id='published-audit',kind='schedules',ip_id=ip['id'],owner_id=owner,payload={'draft_id':d['id'],'version':d['version'],'status':'published','published_at':first,'evidence':'https://example.org/first'}));db.commit()
    result=member.patch('/api/schedules/published-audit',json={'evidence':'https://example.org/confirmed'})
    assert result.status_code==200
    assert result.json()['published_at']==first


def test_returning_draft_invalidates_waiting_schedules(env):
    from backend.app.db import Record
    app,admin,_,ip=env
    d=verified_draft(admin,ip)
    admin.post('/api/drafts/'+d['id']+'/approve',json={'version':d['version']})
    with app.state.Session() as db:
        db.add(Record(id='return-schedule',kind='schedules',ip_id=ip['id'],payload={'draft_id':d['id'],'status':'staged'}));db.commit()
    assert admin.post('/api/drafts/'+d['id']+'/return',json={'reason':'需要核对条款'}).status_code==200
    assert admin.get('/api/schedules').json()[0]['status']=='needs_review'


def test_check_and_clean_layout_markers_without_removing_source_or_disclosure(env):
    app, admin, _, ip = env
    body = '##先核对条款\n条款须读 **保障范围** 和 __除外责任__。\n```text\n来源：[保单条款]\nAI 辅助生成，已人工核对。\n```'
    draft = admin.post('/api/drafts', json={
        'ip_id': ip['id'], 'skill': 'gzh-writer', 'title': '# 合同怎么读', 'body': body,
        'cover': '**逐项核对**', 'publish_copy': '#保单核对\n#家庭保障',
    }).raise_for_status().json()
    path = f'/api/drafts/{draft["id"]}'
    report = admin.get(path).raise_for_status().json()['checks']
    layout = next((item for item in report if item['id'] == 'format_markers'), None)
    assert layout is not None
    assert layout['name'] == '排版标记检查' and layout['blocking'] and not layout['passed']
    hits = layout['format_hits']
    assert layout['hit_count'] == 7 == len(hits)
    assert {(item['field'], item['line']) for item in hits} == {
        ('title', 1), ('cover', 1), ('body', 1), ('body', 2), ('body', 3), ('body', 6),
    }
    assert all(item['text'] and item['reason'] for item in hits)
    fields = layout['cleaned_fields']
    assert fields['title'] == '合同怎么读' and fields['cover'] == '逐项核对'
    assert fields['body'].splitlines() == [
        '先核对条款', '条款须读 保障范围 和 除外责任。', '来源：[保单条款]', 'AI 辅助生成，已人工核对。',
    ]
    assert 'publish_copy' not in fields
    assert report[-1]['id'] == 'overlap'
    assert admin.post(path + '/approve', json={'version': 1}).status_code == 409
    preview = admin.post('/api/drafts/checks', json={
        **fields, 'draft_id': draft['id'], 'version': 1,
    }).raise_for_status().json()['checks']
    assert next(item for item in preview if item['id'] == 'format_markers')['passed']
    assert admin.get(path).json()['body'] == body
    updated = admin.patch(path, json={**fields, 'version': 1}).raise_for_status().json()
    assert updated['publish_copy'] == draft['publish_copy']
    assert admin.post(path + '/approve', json={'version': 2}).is_success


def test_cleaning_format_fences_keeps_image_with_original_paragraph(env):
    from backend.app.db import Record

    app, admin, _, ip = env
    draft = admin.post('/api/drafts', json={
        'ip_id': ip['id'], 'skill': 'tietu-writer', 'title': '怎么读合同',
        'body': '```\r\n## 核对条款\r\n合同来源说明。\r\n\r\n```',
    }).raise_for_status().json()
    path = f'/api/drafts/{draft["id"]}'
    with app.state.Session.begin() as db:
        row = db.get(Record, draft['id'])
        image = Record(id='draft-layout-test-image', kind='assets', ip_id=row.ip_id, owner_id=row.owner_id, payload={
            'draft_id': row.id, 'draft_version': 1, 'title': '合同', 'creator': '', 'license': 'CC0',
            'license_url': 'https://creativecommons.org/publicdomain/zero/1.0/',
            'source_url': 'https://example.org/image', 'after_paragraph': 2, 'page_id': 17,
        })
        db.add(image)
        row.payload = {**row.payload, 'review_image_ids': [image.id], 'publish_derivative': True}
    original = admin.get(path).raise_for_status().json()
    layout = next((item for item in original['checks'] if item['id'] == 'format_markers'), None)
    assert layout is not None
    # A browser textarea normalizes CRLF to LF on submit.
    cleaned_body = layout['cleaned_fields']['body'].replace('\r\n', '\n')
    updated = admin.patch(path, json={'body': cleaned_body, 'version': 1}).raise_for_status().json()
    assert updated['body'].splitlines()[:2] == ['核对条款', '合同来源说明。']
    assert updated['review_images'][0]['after_paragraph'] == 1


def test_new_illustrated_draft_prompt_requires_plain_text_and_keeps_meaningful_tokens(env):
    _, admin, _, ip = env
    for kind in ('gzh-writer', 'tietu-writer'):
        for writer in ({}, {'writer_id': f'default:{kind}', 'writer_version': 1}):
            result = admin.post('/api/writing/context', json={
                'ip_id': ip['id'], 'topic': '家庭保单核对', 'skill': kind, **writer,
            }).raise_for_status().json()
            assert '小标题只写文字，不加 Markdown 井号、加粗标记或代码围栏' in result['prompt']
            assert '保留有实际用途的话题、来源和必要的 AI 披露' in result['prompt']


def test_format_marker_preview_is_bounded_without_truncating_clean_draft():
    from backend.app.writing import checks

    heading = '## 概述'
    details = '核对合同内容。' * 40
    body = heading + '\n' + details + ' **保障范围**'
    layout = next(item for item in checks({'body': body}) if item['id'] == 'format_markers')
    assert layout['hit_count'] == 2
    assert len(layout['format_hits'][1]['text']) <= 160
    assert layout['cleaned_fields']['body'] == '概述\n' + details + ' 保障范围'
