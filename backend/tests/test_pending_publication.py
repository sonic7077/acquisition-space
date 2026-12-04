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
    assert all(('生成通用内容' in prompt) != with_ip for prompt in prompts)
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
