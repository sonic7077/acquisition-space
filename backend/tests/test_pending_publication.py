import json

import httpx
import pytest

from backend.app import worker
from backend.app.db import Record
from backend.tests.test_writer_profiles import env, ready


@pytest.mark.parametrize("with_ip", [True, False], ids=["ip-draft", "generic-draft"])
def test_batch_creates_independent_content_and_uploads_media_by_child_version(env, monkeypatch, with_ip):
    app, client, ip, users = env
    ip_id = ip['id']
    writer = ready(client, ip_id)
    parent = client.post('/api/drafts', json={
        'ip_id': ip_id, 'title': '先检查你的保单', 'body': '把现有合同列出来，逐项核对责任。',
    }).json()
    assert client.post(f"/api/drafts/{parent['id']}/approve", json={'version': 1}).is_success
    with app.state.Session.begin() as db:
        row = db.get(Record, parent['id'])
        if not with_ip:
            row.ip_id = None
        row.payload = {**row.payload, 'writer_snapshot': {'id': writer['id'], 'version': writer['version']}}
    assert client.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'test',
    }}).is_success

    prompts = []

    class ModelClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            prompts.append(kwargs['json']['messages'][1]['content'])
            result = json.dumps({'title': '先核实内容', 'body': '从手头的条款开始检查。'})
            return httpx.Response(200, json={'choices': [{'message': {'content': result}}]}, request=httpx.Request('POST', url))

    monkeypatch.setattr(worker.httpx, 'Client', ModelClient)
    base = '/api/assets/pending-content'
    path = f'{base}/{parent["id"]}/generate'
    skills = ['original-video-writer', 'gzh-writer', 'tietu-writer', 'moments-writer']
    data = {'version': 1, 'skills': skills}
    assert users['member'].post(path, json=data).status_code == 403
    response = client.post(path, json=data)
    assert response.is_success, response.text
    jobs = response.json()['jobs']
    assert len(jobs) == len(skills)
    assert client.post(path, json=data).json()['jobs'] == jobs
    for _ in skills:
        assert worker.run_once(app)
    assert len(prompts) == 4 and all(parent['body'] in p and '称呼你' in p for p in prompts)
    assert all('生成通用内容' in prompt for prompt in prompts)
    assert {name for name in ('原创口播', '公众号', '图文贴', '朋友圈')
            if any('文体：' + name + '\n' in prompt for prompt in prompts)} == {'原创口播', '公众号', '图文贴', '朋友圈'}
    listing = client.get(base).json()
    group = next(item for item in listing if item['id'] == parent['id'])
    assert group['approved_at']
    assert not users['member'].get(base).json()
    children = {item['skill']: item for item in group['children']}
    assert set(children) == set(skills)
    assert all(item['status'] == 'pending' and item['ip_id'] == (ip_id if with_ip else None)
               for item in children.values())
    photo = children['tietu-writer']
    image = b'\x89PNG\r\n\x1a\n' + b'data'
    video = b'\x00\x00\x00\x18ftypmp42'
    def upload(child, filename, raw, version=1):
        return client.post('/api/assets', data={'draft_id': child['id'], 'draft_version': version},
                           files={'file': (filename, raw)})
    assert upload(photo, 'video.mp4', video).status_code == 422
    assert upload(photo, 'one.png', image, 2).status_code == 409
    for filename in ('one.png', 'two.png'):
        asset = upload(photo, filename, image).json()
        assert (asset['draft_id'], asset['draft_version'], asset['type']) == (photo['id'], 1, 'image')
    short = children['original-video-writer']
    assert upload(short, 'video.mp4', video).json()['type'] == 'video'
    assert upload(short, 'cover.png', image).json()['type'] == 'cover'
    current = next(item for item in client.get(base).json() if item['id'] == parent['id'])
    status = {child['skill']: child['media_status'] for child in current['children']}
    assert status == {'tietu-writer': 'complete', 'original-video-writer': 'complete',
                      'gzh-writer': None, 'moments-writer': None}
    assert client.get(f"/api/drafts/{parent['id']}").json()['version'] == 1
    assert all(row['id'] != photo['id'] for row in client.get('/api/drafts/options').json())
    photo_path = f"/api/drafts/{photo['id']}"
    assert client.patch(photo_path, json={'version': 1, 'fact_status': 'none'}).is_success
    assert client.post(photo_path + '/approve', json={'version': 2}).is_success
    choice = next(item for item in client.get('/api/drafts/options').json() if item['id'] == photo['id'])
    assert (choice['title'], choice['skill'], choice['publish_derivative']) == (
        photo['title'], 'tietu-writer', True,
    )
    assert choice['writer_name'] == writer['name']
    assert 'writer_snapshot' not in choice

    assert upload(photo, 'publish.png', image, 2).is_success
    preview = client.get('/api/schedules/content-options', params={'draft_id': photo['id']})
    assert preview.json()['images'] == ['publish.png']
    task = client.post('/api/schedules', json={
        'draft_id': photo['id'], 'draft_version': 2, 'platform': '小红书', 'account': '图文账号',
        'planned_at': '2027-06-01T12:00:00+08:00', 'mode': 'manual',
    })
    assert task.is_success, task.text
    manual = task.json()
    assert manual['execution_mode'] == 'manual' and not manual.get('publish_task_id')
    assert manual['snapshot']['body'] == '从手头的条款开始检查。'
    assert manual['snapshot']['images'] == ['publish.png']
    assert client.delete('/api/assets/' + manual['snapshot']['image_asset_ids'][0]).status_code == 409
    assert client.post(f"/api/ops/schedules/{manual['id']}/dispatch", json={'account_id': 'unavailable'}).status_code == 409


def test_queued_content_stops_if_approval_is_invalidated(env):
    app, client, ip, _ = env
    parent = client.post('/api/drafts', json={
        'ip_id': ip['id'], 'title': '测试', 'body': '现有稿件内容。',
    }).json()
    path = f"/api/drafts/{parent['id']}"
    assert client.post(path + '/approve', json={'version': 1}).is_success
    assert client.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'test',
    }}).is_success
    response = client.post(f"/api/assets/pending-content/{parent['id']}/generate",
                           json={'version': 1, 'skills': ['moments-writer']})
    assert response.is_success, response.text
    assert client.patch(path, json={'version': 1, 'body': '新版稿件。'}).is_success
    assert worker.run_once(app)
    job = client.get('/api/jobs/' + response.json()['jobs'][0]['id']).json()
    assert job['status'] == 'failed' and not job.get('draft_id')


def test_review_images_are_manually_placed_versioned_and_scoped(env, monkeypatch):
    from backend.app.integrations import commons_images

    app, client, ip, users = env
    source = client.post('/api/drafts', json={
        'ip_id': ip['id'], 'skill': 'tietu-writer', 'title': '保单怎么读',
        'body': '先找到合同。\n\n核对保障责任。',
    }).json()
    path = f"/api/drafts/{source['id']}"
    with app.state.Session.begin() as db:
        row = db.get(Record, source['id'])
        row.payload = {**row.payload, 'publish_derivative': True}
    candidate = {'page_id': 42, 'title': '保单示意照片', 'creator': 'Example',
                 'license': 'CC BY 4.0', 'license_url': 'https://creativecommons.org/licenses/by/4.0/',
                 'source_url': 'https://commons.wikimedia.org/wiki/File:Policy.jpg',
                 'preview_url': 'https://upload.wikimedia.org/wikipedia/commons/a/a0/Policy.jpg'}
    raw = b'\xff\xd8\xffmock-photo'
    calls = []
    monkeypatch.setattr(commons_images, 'search', lambda term: calls.append(term) or [candidate])
    monkeypatch.setattr(commons_images, 'download', lambda page_id: (candidate, raw, 'image/jpeg'))
    assert users['member'].post(path + '/image-search', json={'query': '保险合同'}).status_code == 403
    assert client.post(path + '/image-search', json={'query': '保险合同'}).json() == {'images': [candidate]}
    assert calls == ['保险合同']
    data = {'page_id': 42, 'version': 1, 'after_paragraph': 2}
    assert client.post(path + '/images', json={**data, 'after_paragraph': 3}).status_code == 422
    response = client.post(path + '/images', json=data)
    assert response.is_success, response.text
    draft = response.json()
    image, = draft['review_images']
    assert (image['after_paragraph'], image['license'], image['source_url']) == (2, 'CC BY 4.0', candidate['source_url'])
    assert draft['body'] == source['body'] and draft['version'] == 2
    preview = path + '/images/' + image['id']
    assert client.get(preview).content == raw
    assert client.get(preview).headers['content-type'] == 'image/jpeg'
    assert users['member'].get(preview).status_code == 403
    assert client.post(path + '/images', json=data).status_code == 409
    assert client.post(path + '/images', json={**data, 'version': 2}).status_code == 409
    assert client.delete('/api/assets/' + image['id']).status_code == 409
    updated = client.patch(path, json={'version': 2, 'body': '先找到手上的保险合同。'}).json()
    assert updated['review_images'][0]['id'] == image['id']
    assert updated['review_images'][0]['after_paragraph'] == 1
    assert client.delete(preview + '?version=2').status_code == 409
    removed = client.delete(preview + '?version=3').json()
    assert removed['version'] == 4 and not removed['review_images']
    assert client.get(preview).status_code == 404
    assert client.post(path + '/images', json={**data, 'version': 4, 'after_paragraph': 0}).is_success
    assert client.post(path + '/approve', json={'version': 5}).is_success
    assert client.delete(path + '/images/' + client.get(path).json()['review_images'][0]['id'] + '?version=5').status_code == 409


def test_draft_origin_material_and_repeated_generation_on_adopted_material(env, monkeypatch):
    app, client, ip, users = env
    assert client.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'test',
    }}).is_success
    mat = client.post('/api/records/materials', json={
        'title': '老人免费意外险怎么查',
        'body': '原始素材正文内容，讲述如何核对当地免费意外险政策。',
        'platform': '抖音',
        'author': '保险观察员',
    }).json()
    assert client.patch(f"/api/records/materials/{mat['id']}", json={'status': 'pending_rewrite'}).is_success

    class ModelClient:
        call_no = 0
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def post(self, url, **kwargs):
            ModelClient.call_no += 1
            result = json.dumps({
                'title': f'老人意外险核查第{ModelClient.call_no}版',
                'body': f'第{ModelClient.call_no}次改写后的完整口播文案，按当地核对步骤展开说明。',
            })
            return httpx.Response(200, json={'choices': [{'message': {'content': result}}]}, request=httpx.Request('POST', url))

    monkeypatch.setattr(worker.httpx, 'Client', ModelClient)
    writer_id = 'default:ip-writer-skill-builder'

    # 1st generation from pending_rewrite material
    j1 = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': writer_id,
        'writer_version': 1,
        'reference': '对标逐字稿内容：先去社区确认是否纳入政府免费意外险名单。',
        'request_id': 'req-origin-1',
    })
    assert j1.is_success, j1.text
    assert worker.run_once(app)
    job1 = client.get('/api/jobs/' + j1.json()['id']).json()
    assert job1['status'] == 'completed' and job1.get('draft_id')

    # Material transitions to adopted, and can still generate a 2nd draft cleanly
    mats = {m['id']: m for m in client.get('/api/records/materials').json()}
    assert mats[mat['id']]['status'] == 'adopted'

    j2 = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': writer_id,
        'writer_version': 1,
        'reference': '对标逐字稿内容：换一个角度再讲一遍老人免费意外险核查方法。',
        'request_id': 'req-origin-2',
    })
    assert j2.is_success, j2.text
    assert worker.run_once(app)
    job2 = client.get('/api/jobs/' + j2.json()['id']).json()
    assert job2['status'] == 'completed' and job2.get('draft_id')
    assert job2['draft_id'] != job1['draft_id']

    # Approve draft 1 and generate a publish derivative
    assert client.post(f"/api/drafts/{job1['draft_id']}/approve", json={'version': 1}).is_success
    gen = client.post(f"/api/assets/pending-content/{job1['draft_id']}/generate", json={
        'version': 1, 'skills': ['gzh-writer'],
    })
    assert gen.is_success, gen.text
    assert worker.run_once(app)
    deriv_job = client.get('/api/jobs/' + gen.json()['jobs'][0]['id']).json()
    deriv_id = deriv_job['draft_id']
    assert deriv_id

    # Verify both direct drafts and publish derivative expose origin_material
    drafts_map = {d['id']: d for d in client.get('/api/drafts').json()}
    for did in (job1['draft_id'], job2['draft_id'], deriv_id):
        origin = drafts_map[did]['origin_material']
        assert origin is not None
        assert origin['id'] == mat['id']
        assert origin['title'] == '老人免费意外险怎么查'
        assert origin['exists'] is True
        assert origin['status'] == 'adopted'

    # Also verify legacy derivative without material_id still resolves via parent_draft_id
    with app.state.Session.begin() as db:
        deriv_row = db.get(Record, deriv_id)
        stripped = dict(deriv_row.payload)
        stripped.pop('material_id', None)
        deriv_row.payload = stripped
    legacy_deriv = client.get(f"/api/drafts/{deriv_id}").json()
    assert legacy_deriv['origin_material']['id'] == mat['id']
    assert legacy_deriv['origin_material']['exists'] is True

    # Verify /api/drafts?view=summary also exposes origin_material for every draft row
    summary_map = {d['id']: d for d in client.get('/api/drafts?view=summary').json()}
    for did in (job1['draft_id'], job2['draft_id'], deriv_id):
        assert summary_map[did]['origin_material']['id'] == mat['id']
        assert summary_map[did]['origin_material']['title'] == '老人免费意外险怎么查'
        assert summary_map[did]['origin_material']['exists'] is True

    # Verify /api/assets/pending-content exposes origin_material and reference transcript on both parent and child
    pending_list = client.get('/api/assets/pending-content').json()
    pending_parent = next(item for item in pending_list if item['id'] == job1['draft_id'])
    assert pending_parent['origin_material']['id'] == mat['id']
    assert pending_parent['origin_material']['title'] == '老人免费意外险怎么查'
    assert pending_parent['origin_material']['exists'] is True
    assert pending_parent['reference'] == '对标逐字稿内容：先去社区确认是否纳入政府免费意外险名单。'
    pending_child = next(c for c in pending_parent['children'] if c['id'] == deriv_id)
    assert pending_child['origin_material']['id'] == mat['id']
    assert pending_child['origin_material']['exists'] is True
    assert pending_child['reference'] == '对标逐字稿内容：先去社区确认是否纳入政府免费意外险名单。'

    # Also verify fallback to completed material_transcript when draft payload omits reference
    from backend.app.integrations.transcript import manual_transcript_key
    with app.state.Session.begin() as db:
        parent_row = db.get(Record, job1['draft_id'])
        stripped_parent = dict(parent_row.payload)
        stripped_parent.pop('reference', None)
        parent_row.payload = stripped_parent
        db.merge(Record(
            id=manual_transcript_key(mat['id']),
            kind='material_transcript',
            ip_id=None,
            owner_id=parent_row.owner_id,
            payload={'status': 'completed', 'text': '这是来自逐字稿缓存记录的兜底口播原文。'},
        ))
    pending_fallback = next(
        item for item in client.get('/api/assets/pending-content').json() if item['id'] == job1['draft_id']
    )
    assert pending_fallback['reference'] == '这是来自逐字稿缓存记录的兜底口播原文。'
    assert pending_fallback['children'][0]['reference'] == '这是来自逐字稿缓存记录的兜底口播原文。'


def test_generic_and_short_video_derivative_preserve_length_without_600_cap(env, monkeypatch):
    from backend.app import video_director
    from backend.app.writing import body_length_check, relative_length_ranges
    from scripts.video_schemes import NARRATION_SPEED

    app, client, ip, _ = env
    assert NARRATION_SPEED == 1.1
    assert client.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'test',
    }}).is_success

    long_transcript = ('爸妈有糖尿病买医疗险要分三档看核保结果和并发症清单。' * 60).strip()
    assert len(long_transcript) == 1560
    assert relative_length_ranges(long_transcript) == [(1326, 1794)]
    same_len_chk = body_length_check(
        {'skill': 'viral-rewrite-writer', 'generic_material': True, 'reference': long_transcript},
        long_transcript,
    )
    assert same_len_chk['passed'] is True

    mat = client.post('/api/records/materials', json={
        'title': '爸妈有糖尿病怎么买医疗险',
        'body': '视频简介',
        'platform': '抖音',
        'author': '医疗险顾问',
    }).json()
    assert client.patch(f"/api/records/materials/{mat['id']}", json={'status': 'pending_rewrite'}).is_success

    seen_requests = []

    class CaptureClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            req_json = kwargs['json']
            seen_requests.append(req_json)
            if req_json.get('max_tokens', 0) <= 400:
                content = json.dumps({'route': 'C', 'reason': '体况核保问答', 'audience_angle': '按三档拆解'}, ensure_ascii=False)
            else:
                body_out = ('父母血糖偏高挑选保障方案时，先把近期体检单与门诊诊断逐项分类整理清楚。' * 45).strip()
                content = json.dumps({'title': '父母血糖高怎么选保障', 'body': body_out}, ensure_ascii=False)
            return httpx.Response(200, json={'choices': [{'message': {'content': content}}]}, request=httpx.Request('POST', url))

    monkeypatch.setattr(worker.httpx, 'Client', CaptureClient)

    # Stage 2: Generic draft from long transcript
    gen_resp = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': long_transcript,
        'request_id': 'req-long-generic',
    })
    assert gen_resp.is_success, gen_resp.text
    assert worker.run_once(app)
    gen_job = client.get('/api/jobs/' + gen_resp.json()['id']).json()
    assert gen_job['status'] == 'completed' and gen_job.get('draft_id')

    generic_req = next(r for r in seen_requests if r.get('max_tokens', 0) >= 4000)
    generic_prompt = generic_req['messages'][1]['content']
    assert generic_req['max_tokens'] >= 6400
    assert '篇幅与信息密度硬要求' in generic_prompt
    assert '85%–115%' in generic_prompt
    assert '正文硬上限600字' not in generic_prompt
    assert '相对占比' in generic_prompt

    # Stage 3: Approve generic draft and derive original-video-writer (short video)
    assert client.post(f"/api/drafts/{gen_job['draft_id']}/approve", json={'version': 1}).is_success
    seen_requests.clear()
    deriv_resp = client.post(f"/api/assets/pending-content/{gen_job['draft_id']}/generate", json={
        'version': 1,
        'skills': ['original-video-writer'],
    })
    assert deriv_resp.is_success, deriv_resp.text
    assert worker.run_once(app)
    deriv_job = client.get('/api/jobs/' + deriv_resp.json()['jobs'][0]['id']).json()
    assert deriv_job['status'] == 'completed' and deriv_job.get('draft_id')

    short_req = next(r for r in seen_requests if r.get('max_tokens', 0) > 1000)
    short_prompt = short_req['messages'][1]['content']
    assert short_req['max_tokens'] >= 6400
    assert '正文硬上限600字' not in short_prompt
    assert '严禁大幅删减母稿' in short_prompt
    assert '85%–115%' in short_prompt

    short_draft = client.get(f"/api/drafts/{deriv_job['draft_id']}").json()
    assert short_draft['word_limit'] >= 2000

    # Stage 4: Video script director supports >1500 chars up to 3000 chars and rejects >28% truncation
    long_video_body = ('这是一段完整的保险科普口播说明，讲清楚免赔额、等待期、既往症和续保条件。' * 55).strip()
    assert 1800 < len(long_video_body) < 2500

    monkeypatch.setattr(
        video_director,
        '_call_director_llm',
        lambda *a, **kw: json.dumps({'polished_body': long_video_body, 'issues_fixed': ['顺句']}, ensure_ascii=False),
    )
    ok_res = video_director.orchestrate_video_script(app, title='长口播测试', body=long_video_body)
    assert ok_res['applied'] is True
    assert len(ok_res['body']) > 1800

    # Over-compressed output (<72% length) must be rejected so full script is preserved
    over_compressed = long_video_body[:int(len(long_video_body) * 0.6)]
    monkeypatch.setattr(
        video_director,
        '_call_director_llm',
        lambda *a, **kw: json.dumps({'polished_body': over_compressed, 'issues_fixed': ['删减']}, ensure_ascii=False),
    )
    guard_res = video_director.orchestrate_video_script(app, title='过度压缩拦截', body=long_video_body)
    assert guard_res['applied'] is False
    assert guard_res['body'] == long_video_body


def test_admin_generated_derivative_isolates_owner_knowledge_and_leader_can_approve(env, monkeypatch):
    app, admin, ip, users = env
    leader = users['leader']
    assert admin.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'test',
    }}).is_success

    # Admin owns a private verified knowledge doc (e.g. another person's owner-manual)
    ab = admin.post('/api/knowledge/preview', data={'category_id': 'owner-manual'}, files={
        'files': ('other-owner.md', '50岁养老金规划与每月1300元测算规则，仅供参考。'.encode(), 'text/markdown'),
    }).json()
    admin_doc = admin.post('/api/knowledge/confirm', json={'batch_id': ab['id']}).json()['items'][0]
    assert admin.patch(f"/api/knowledge/{admin_doc['id']}", json={'status': 'verified'}).is_success

    # Leader owns their own verified knowledge doc and an approved parent draft
    lb = leader.post('/api/knowledge/preview', data={'category_id': 'owner-manual'}, files={
        'files': ('leader-owner.md', '张总家庭保障规划，专注50岁养老金与每月1300元测算。'.encode(), 'text/markdown'),
    }).json()
    leader_doc = leader.post('/api/knowledge/confirm', json={'batch_id': lb['id']}).json()['items'][0]
    assert leader.patch(f"/api/knowledge/{leader_doc['id']}", json={'status': 'verified'}).is_success

    parent = leader.post('/api/drafts', json={
        'title': '50岁想领1300怎么测',
        'body': '先把50岁后每月领1300元的养老金缴费表和领取年龄算清楚。',
        'fact_status': 'verified',
    }).json()
    assert leader.post(f"/api/drafts/{parent['id']}/approve", json={'version': 1, 'confirm_warnings': True}).is_success

    # Admin triggers derivative generation on leader's approved parent draft
    class SimpleClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            req_json = kwargs['json']
            if req_json.get('max_tokens', 0) <= 400:
                content = json.dumps({'route': 'B1', 'reason': '测算规划', 'audience_angle': '先看缴费表'}, ensure_ascii=False)
            else:
                content = json.dumps({'title': '50岁想领1300怎么测', 'body': '先把五十岁后每月领一千三百元的缴费表看清楚。'}, ensure_ascii=False)
            return httpx.Response(200, json={'choices': [{'message': {'content': content}}]}, request=httpx.Request('POST', url))

    monkeypatch.setattr(worker.httpx, 'Client', SimpleClient)
    gen = admin.post(f"/api/assets/pending-content/{parent['id']}/generate", json={
        'version': 1,
        'skills': ['original-video-writer'],
    })
    assert gen.is_success, gen.text
    assert worker.run_once(app)
    job = admin.get('/api/jobs/' + gen.json()['jobs'][0]['id']).json()
    child_id = job['draft_id']
    assert child_id

    # 1) Generated derivative must ONLY cite leader's knowledge, NEVER leaking admin-only docs
    with app.state.Session() as db:
        child_row = db.get(Record, child_id)
        cited_ids = [s['id'] for s in (child_row.payload.get('sources') or [])]
        assert admin_doc['id'] not in cited_ids
        assert leader_doc['id'] in cited_ids

    # 2) Legacy compatibility: even if an older draft already has an admin-owned doc in auto-attached `sources`,
    # leader must STILL be able to approve their own draft without 403!
    with app.state.Session.begin() as db:
        child_row = db.get(Record, child_id)
        child_row.payload = {
            **child_row.payload,
            'sources': [
                *(child_row.payload.get('sources') or []),
                {'id': admin_doc['id'], 'title': 'other-owner', 'hash': 'x'},
            ],
        }
    approve_resp = leader.post(f'/api/drafts/{child_id}/approve', json={'version': 1, 'confirm_warnings': True})
    assert approve_resp.status_code == 200, approve_resp.text

    # 3) Explicit manual `source_ids` citing an inaccessible doc MUST still return 403!
    bad_create = leader.post('/api/drafts', json={
        'title': '越权引用拦截测试',
        'body': '测试手工传入不可访问知识ID。',
        'source_ids': [admin_doc['id']],
    })
    assert bad_create.status_code == 403


def test_newly_approved_derivative_floats_parent_and_matches_sidebar_badge(env, monkeypatch):
    app, client, ip, _ = env
    assert client.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'test',
    }}).is_success

    # Create an older parent and a newer parent
    old_parent = client.post('/api/drafts', json={
        'ip_id': ip['id'], 'title': '旧母稿-参观幼儿园', 'body': '参观幼儿园前先问清这几件事。', 'fact_status': 'none',
    }).json()
    assert client.post(f"/api/drafts/{old_parent['id']}/approve", json={'version': 1}).is_success
    with app.state.Session.begin() as db:
        r = db.get(Record, old_parent['id'])
        r.payload = {**r.payload, 'approved_at': '2026-12-10T02:00:00+00:00'}

    new_parent = client.post('/api/drafts', json={
        'ip_id': ip['id'], 'title': '新母稿-年金规划', 'body': '先算清每年缴费与领取口径。', 'fact_status': 'none',
    }).json()
    assert client.post(f"/api/drafts/{new_parent['id']}/approve", json={'version': 1}).is_success
    with app.state.Session.begin() as db:
        r = db.get(Record, new_parent['id'])
        r.payload = {**r.payload, 'approved_at': '2026-12-20T02:00:00+00:00'}

    class FakeModel:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            content = json.dumps({'title': '参观幼儿园别被带节奏', 'body': '家长参观幼儿园时重点核对六项细节。'}, ensure_ascii=False)
            return httpx.Response(200, json={'choices': [{'message': {'content': content}}]}, request=httpx.Request('POST', url))

    monkeypatch.setattr(worker.httpx, 'Client', FakeModel)

    # Generate 2 derivatives under the OLD parent
    gen = client.post(f"/api/assets/pending-content/{old_parent['id']}/generate", json={
        'version': 1, 'skills': ['tietu-writer', 'moments-writer'],
    })
    assert gen.is_success, gen.text
    assert worker.run_once(app)
    assert worker.run_once(app)

    listing_before = client.get('/api/assets/pending-content').json()
    old_group_before = next(item for item in listing_before if item['id'] == old_parent['id'])
    assert len(old_group_before['children']) == 2
    tietu_child = next(ch for ch in old_group_before['children'] if ch['skill'] == 'tietu-writer')

    # Approve the derivative child under old_parent
    assert client.patch(f"/api/drafts/{tietu_child['id']}", json={'version': 1, 'fact_status': 'none'}).is_success
    assert client.post(f"/api/drafts/{tietu_child['id']}/approve", json={'version': 2}).is_success

    listing_after = client.get('/api/assets/pending-content').json()
    # Old parent MUST float to index 0 because its child was just approved!
    assert listing_after[0]['id'] == old_parent['id']
    assert listing_after[0]['approved_children_count'] == 1
    assert listing_after[0]['need_media_count'] == 1
    assert listing_after[0]['latest_child_approved_at'] is not None
    # Newly approved child awaiting media must come FIRST inside children
    assert listing_after[0]['children'][0]['id'] == tietu_child['id']
    assert listing_after[0]['children'][0]['needs_media'] is True
    # Total need_media_count across pending-content MUST match notifications sidebar badge 1-to-1!
    notif = client.get('/api/notifications').json()
    total_need_media = sum(item['need_media_count'] for item in listing_after)
    assert total_need_media == notif['pending_publish']['need_media']
    assert total_need_media == notif['pending_publish']['count']

    # Orphaned derivative case: editing old_parent revokes its approval, yet approved child MUST stay visible at top level
    assert client.patch(f"/api/drafts/{old_parent['id']}", json={'version': 1, 'body': '修改母稿正文。'}).is_success
    listing_orphan = client.get('/api/assets/pending-content').json()
    orphan_entry = next((item for item in listing_orphan if item['id'] == tietu_child['id']), None)
    assert orphan_entry is not None
    assert orphan_entry['publish_derivative'] is True
    assert orphan_entry['needs_media'] is True
    assert orphan_entry['need_media_count'] == 1
    assert 'review_images' in orphan_entry
    notif_orphan = client.get('/api/notifications').json()
    assert sum(item['need_media_count'] for item in listing_orphan) == notif_orphan['pending_publish']['need_media']


def test_admin_generates_derivatives_for_member_draft_with_different_owner_manual_and_deleted_material(env, monkeypatch):
    """Reproduces the exact '写手规则或素材/评论权限已变更，请重新预览' bug when:
    1) Admin submits/retries derivative generation on a member's draft while Admin has an owner-manual
       (or custom default-writer rules) that the draft owner does not;
    2) The parent draft's upstream raw material record was soft-deleted after approval.
    """
    app, client, ip, users = env
    member = users['member']

    assert client.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'test',
    }}).is_success

    # Admin owns a verified Boss Manual (gives admin `owner-manual-default` on every default writer, while member has none)
    with app.state.Session.begin() as db:
        admin_user = db.query(worker.User).filter(worker.User.role == 'admin').first()
        member_user = db.query(worker.User).filter(worker.User.role == 'member').first()
        assert admin_user is not None and member_user is not None
        db.add(Record(
            id='know-admin-owner-manual',
            kind='knowledge',
            ip_id=None,
            owner_id=admin_user.id,
            payload={
                'title': '管理员老板说明书',
                'text': '我是管理员，专注家庭医疗险配置。',
                'hash': 'hash-admin-om',
                'status': 'verified',
                'category_id': 'owner-manual',
                'category_path': '1-老板说明书/老板说明书',
                'path': '1-老板说明书/老板说明书',
            },
        ))
        # Upstream raw material that has already been soft-deleted
        db.add(Record(
            id='mat-deleted-origin',
            kind='materials',
            ip_id=None,
            owner_id=member_user.id,
            payload={
                'title': '医疗险三条底线原素材',
                'body': '旧素材正文',
                'deleted_at': '2027-01-01T00:00:00+00:00',
            },
        ))

    # Member creates a generic parent draft referencing the soft-deleted material, then admin approves it
    parent = member.post('/api/drafts', json={
        'title': '医疗险三条底线',
        'body': '买百万医疗险先盯住保证续保、外购药清单和免赔额三条底线。',
    }).json()
    with app.state.Session.begin() as db:
        prow = db.get(Record, parent['id'])
        prow.payload = {**prow.payload, 'material_id': 'mat-deleted-origin'}
    assert client.post(f"/api/drafts/{parent['id']}/approve", json={'version': 1}).is_success

    class FakeModel:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            content = json.dumps({'title': '医疗险三条底线', 'body': '逐项核对续保、外购药与免赔额。'}, ensure_ascii=False)
            return httpx.Response(200, json={'choices': [{'message': {'content': content}}]}, request=httpx.Request('POST', url))

    monkeypatch.setattr(worker.httpx, 'Client', FakeModel)

    # Admin clicks generate/retry for all 4 derivative skills on member's draft
    skills = ['original-video-writer', 'gzh-writer', 'tietu-writer', 'moments-writer']
    gen = client.post(f"/api/assets/pending-content/{parent['id']}/generate", json={
        'version': 1, 'skills': skills,
    })
    assert gen.is_success, gen.text
    job_ids = [j['id'] for j in gen.json()['jobs']]
    assert len(job_ids) == 4

    for _ in skills:
        assert worker.run_once(app)

    # All 4 jobs MUST complete cleanly without '写手规则或素材/评论权限已变更，请重新预览'
    with app.state.Session() as db:
        for jid in job_ids:
            jrow = db.get(Record, jid)
            assert jrow.payload['status'] == 'completed', jrow.payload
            assert not jrow.payload.get('error')
            assert jrow.payload.get('draft_id')

    listing = client.get('/api/assets/pending-content').json()
    group = next(item for item in listing if item['id'] == parent['id'])
    assert {ch['skill'] for ch in group['children']} == set(skills)


def test_draft_title_syncs_cover_and_pending_content_exposes_failed_media_jobs(env):
    app, client, ip, _ = env
    # 1) Updating draft title without cover syncs cover = title cleanly
    draft = client.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'original-video-writer',
        'title': '旧标题',
        'cover': '旧封面字',
        'body': '这是测试正文内容，用于验证标题封面统一和媒体失败提醒。',
    }).json()
    edited = client.patch(f"/api/drafts/{draft['id']}", json={
        'version': draft['version'],
        'title': '少儿医疗险怎么选？分五档看',
        'body': draft['body'],
    }).json()
    assert edited['title'] == '少儿医疗险怎么选？分五档看'
    assert edited['cover'] == '少儿医疗险怎么选？分五档看'
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={'version': edited['version']}).is_success

    # 2) Failed pixel_media_jobs exposes prominent failed media_job summary on pending-content
    with app.state.Session.begin() as db:
        owner_id = db.get(Record, draft['id']).owner_id
        db.add(Record(
            id='pm-fail-1',
            kind='pixel_media_jobs',
            ip_id=ip['id'],
            owner_id=owner_id,
            payload={
                'draft_id': draft['id'],
                'version': edited['version'],
                'status': 'failed',
                'progress': 42,
                'error': '配音额度不足，请充值后重试',
            },
        ))
    item = next(x for x in client.get('/api/assets/pending-content').json() if x['id'] == draft['id'])
    assert item['media_job']['status'] == 'failed'
    assert item['media_job']['stage'] == '视频生成失败'
    assert '配音额度不足' in item['media_job']['error']

    # 3) Once a newer job succeeds/attaches for same draft+version, older failed job no longer surfaces
    with app.state.Session.begin() as db:
        owner_id = db.get(Record, draft['id']).owner_id
        db.add(Record(
            id='pm-ok-2',
            kind='pixel_media_jobs',
            ip_id=ip['id'],
            owner_id=owner_id,
            payload={
                'draft_id': draft['id'],
                'version': edited['version'],
                'status': 'ready',
                'progress': 100,
            },
        ))
    item2 = next(x for x in client.get('/api/assets/pending-content').json() if x['id'] == draft['id'])
    assert item2['media_job']['status'] == 'ready'

    # 4) Failed baoyu_graphic_sessions exposes failed status on pending-content too
    tietu = client.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'tietu-writer',
        'title': '图文贴失败提醒测试',
        'body': '这是图文贴测试正文，核验失败提醒展示。',
    }).json()
    assert client.post(f"/api/drafts/{tietu['id']}/approve", json={'version': 1}).is_success
    with app.state.Session.begin() as db:
        owner_id = db.get(Record, tietu['id']).owner_id
        db.add(Record(
            id=f"baoyu:{tietu['id']}:v1",
            kind='baoyu_graphic_sessions',
            ip_id=ip['id'],
            owner_id=owner_id,
            payload={
                'draft_id': tietu['id'],
                'version': 1,
                'active_skill': 'baoyu-xhs-images',
                'xhs': {'status': 'failed', 'progress': 35, 'error': '生图模型连接超时'},
            },
        ))
    t_item = next(x for x in client.get('/api/assets/pending-content').json() if x['id'] == tietu['id'])
    assert t_item['media_job']['status'] == 'failed'
    assert t_item['media_job']['stage'] == '图文贴生成失败'
    assert '生图模型连接超时' in t_item['media_job']['error']


def test_pending_content_exposes_operator_accounts_for_drafts_jobs_and_media(env):
    from sqlalchemy import select
    from backend.app.db import User

    app, client, ip, users = env
    with app.state.Session.begin() as db:
        leader_u = db.scalar(select(User).where(User.username == 'leader'))
        admin_u = db.scalar(select(User).where(User.username == 'admin'))
        assert leader_u is not None and admin_u is not None
        leader_id, leader_username, leader_name = leader_u.id, leader_u.username, leader_u.name
        admin_id, admin_username, admin_name = admin_u.id, admin_u.username, admin_u.name

    parent = users['leader'].post('/api/drafts', json={
        'ip_id': ip['id'],
        'title': '操作账号归属验证母稿',
        'body': '测试待发布任务列表中的操作账号字段。',
    }).json()
    assert users['leader'].post(f"/api/drafts/{parent['id']}/approve", json={'version': 1}).is_success

    # Simulate a child derivative owned by leader and a pixel media job triggered by admin,
    # plus a failed derivative generation job triggered by admin.
    with app.state.Session.begin() as db:
        child = Record(
            id='child-op-test',
            kind='drafts',
            ip_id=ip['id'],
            owner_id=leader_id,
            payload={
                'title': '操作账号验证子稿',
                'body': '口播正文内容。',
                'skill': 'original-video-writer',
                'version': 1,
                'status': 'approved',
                'approved_version': 1,
                'approved_at': '2027-01-02T10:00:00+08:00',
                'approved_by': leader_id,
                'parent_draft_id': parent['id'],
                'parent_version': 1,
                'publish_derivative': True,
            },
        )
        mjob = Record(
            id='pm-op-test',
            kind='pixel_media_jobs',
            ip_id=ip['id'],
            owner_id=leader_id,
            payload={
                'draft_id': 'child-op-test',
                'version': 1,
                'status': 'failed',
                'progress': 30,
                'error': '测试媒体失败',
                'requested_by': admin_id,
            },
        )
        pub_job = Record(
            id='job-op-test',
            kind='jobs',
            ip_id=ip['id'],
            owner_id=admin_id,
            payload={
                'status': 'failed',
                'error': '测试衍生失败',
                'context': {
                    'parent_draft_id': parent['id'],
                    'parent_version': 1,
                    'skill': 'gzh-writer',
                    'publish_derivative': True,
                },
            },
        )
        db.add_all([child, mjob, pub_job])

    listing = client.get('/api/assets/pending-content').json()
    item = next(x for x in listing if x['id'] == parent['id'])
    assert item['owner_username'] == leader_username
    assert item['owner_name'] == leader_name
    assert item['operator_username'] == leader_username
    assert item['approved_by_username'] == leader_username

    assert len(item['jobs']) == 1
    assert item['jobs'][0]['operator_username'] == admin_username
    assert item['jobs'][0]['operator_name'] == admin_name

    assert len(item['children']) == 1
    ch = item['children'][0]
    assert ch['owner_username'] == leader_username
    assert ch['media_job']['operator_username'] == admin_username
    assert ch['media_job']['operator_name'] == admin_name



