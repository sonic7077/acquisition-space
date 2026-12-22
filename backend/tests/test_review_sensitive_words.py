import httpx

from backend.app.db import Record
from backend.tests.test_collection import setup


def test_generic_review_checks_feishu_words_and_keeps_formal_fact_rule(setup):
    app, client, ip, _ = setup
    assert client.put('/api/settings', json={'feishu': {
        'url': 'https://example.feishu.cn/base/ExampleBase',
        'app_id': 'test-app', 'app_secret': 'test-secret', 'enabled': True,
    }}).is_success
    record_pages = []
    online = True

    def respond(request):
        path = request.url.path
        if not online:
            return httpx.Response(503)
        if path.endswith('/tenant_access_token/internal'):
            return httpx.Response(200, json={'code': 0, 'tenant_access_token': 'test-token'})
        assert request.method == 'GET'
        if path.endswith('/tables'):
            data = {'items': [{'name': '敏感词', 'table_id': 'tblWords'}]}
        elif path.endswith('/tblWords/fields'):
            data = {'items': [{'field_name': '词', 'type': 1}]}
        else:
            assert path.endswith('/tblWords/records')
            cursor = request.url.params.get('page_token')
            record_pages.append(cursor)
            if not cursor:
                data = {'items': [{'fields': {'词': '额外词'}}], 'has_more': True, 'page_token': 'next'}
            else:
                data = {'items': [{'fields': {'词': [{'text': '保证赔付'}], '替换词': '以合同为准', '说明': '核对条款'}}]}
        return httpx.Response(200, json={'code': 0, 'data': data})

    app.state.integration_transport = httpx.MockTransport(respond)
    draft = client.post('/api/drafts', json={'ip_id': ip['id'], 'title': '先看保障',
        'body': '先核对合同内容。', 'publish_copy': '宣传保证赔付。', 'fact_status': 'pending'}).json()
    with app.state.Session.begin() as db:
        row = db.get(Record, draft['id'])
        row.payload = {**row.payload, 'generic_material': True}
    refresh = client.post('/api/drafts/sensitive-words/refresh', json={})
    assert refresh.is_success, refresh.text
    assert record_pages == [None, 'next']

    path = '/api/drafts/' + draft['id']
    rules = {rule['id']: rule for rule in client.get(path).json()['checks']}
    assert 'facts' not in rules
    hit = rules['sensitive_words']
    assert not hit['passed'] and hit['blocking']
    assert hit['matches'] == [{'word': '保证赔付', 'replacement': '以合同为准', 'note': '核对条款',
                               'fields': ['简述']}]
    assert client.post(path + '/approve', json={'version': 1}).status_code == 409
    online = False
    assert client.post('/api/drafts/sensitive-words/refresh?force=true', json={}).json() == {'status': 'stale'}
    assert client.post(path + '/approve', json={'version': 1}).status_code == 409
    saved = client.patch(path, json={'version': 1, 'publish_copy': '先看合同。'}).json()
    assert client.post(path + '/approve', json={'version': saved['version']}).is_success

    formal = client.post('/api/drafts', json={'ip_id': ip['id'], 'title': '正式口播', 'body': '先看合同。',
        'fact_status': 'pending'}).json()
    formal_review = client.get('/api/drafts/' + formal['id']).json()
    assert 'facts' not in {c['id']: c for c in formal_review['checks']}
    assert client.post('/api/drafts/' + formal['id'] + '/approve', json={'version': 1}).is_success


def test_background_refresh_returns_immediately_without_blocking(setup, monkeypatch):
    app, client, _ip, _ = setup
    assert client.put('/api/settings', json={'feishu': {
        'url': 'https://example.feishu.cn/base/ExampleBase',
        'app_id': 'test-app', 'app_secret': 'test-secret', 'enabled': True,
    }}).is_success
    import time
    from backend.app.integrations import feishu_sensitive_words as fsw

    started = []

    def slow_read_words(_app, _settings):
        started.append(True)
        time.sleep(0.4)
        return [{'word': '包赔', 'replacement': '按条款', 'note': ''}]

    monkeypatch.setattr(fsw, 'read_words', slow_read_words)
    t0 = time.perf_counter()
    res = client.post('/api/drafts/sensitive-words/refresh?force=false&background=true', json={})
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert res.status_code == 200
    assert res.json()['status'] == 'refreshing'
    assert elapsed_ms < 250
    # Wait briefly for daemon thread to finish cleanly before tmp_path teardown
    time.sleep(0.55)
    assert started == [True]
    res2 = client.post('/api/drafts/sensitive-words/refresh?force=false&background=true', json={})
    assert res2.status_code == 200
    assert res2.json() == {'status': 'synced', 'count': 1}
