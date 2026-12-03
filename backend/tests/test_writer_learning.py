import pytest

from backend.app.writing import checks
from backend.tests.test_writer_profiles import env


@pytest.mark.parametrize(('count', 'passed'), [
    (79, False), (80, True), (90, True), (91, False),
    (100, False), (109, False), (110, True), (120, True), (121, False),
])
def test_relative_length_in_both_directions(count, passed):
    results = checks({'skill': 'viral-rewrite-writer', 'reference': '原' * 100,
                      'body': '稿' * (count - 1) + '\n。', 'word_limit': 5})
    length = next(result for result in results if result['id'] == 'body_length')
    assert length['passed'] == passed
    assert length['count'] == count


def test_learning_file_generates_ip_scoped_evolution_context(env, monkeypatch):
    app, client, ip, _ = env
    data = {'ip_id': ip['id'], 'topic': '学习写手表达', 'skill': 'writer-self-evolve'}
    response = client.post('/api/rules/files', data={'ip_id': ip['id']},
                           files={'file': ('语感.txt', '先给结论，再举一个具体场景。'.encode())})
    assert response.status_code == 200, response.text
    uploaded = response.json()
    assert uploaded['title'] == '语感.txt' and uploaded['status'] == 'uploaded'
    assert 'source_text' not in uploaded
    model = {'base_url': 'https://model.example/v1', 'model': 'local-test', 'api_key': 'test', 'enabled': True}
    assert client.put('/api/settings', json={'model': model}).is_success
    monkeypatch.setattr('backend.app.writer_style.analyze', lambda *_, **__: [
        {'title': '先给判断', 'kind': 'reorder', 'before': '说背景。', 'after': '先给判断，再解释。'}
    ])
    response = client.post(f"/api/rules/{uploaded['id']}/generate", json={})
    assert response.status_code == 200, response.text
    candidate = response.json()
    assert candidate['status'] == 'candidate'
    context = client.post('/api/writing/context', json=data).json()
    assert '先给判断，再解释。' in context['prompt']
    assert '先给结论，再举一个具体场景。' not in context['prompt']
    ordinary = {**data, 'skill': 'original-video-writer'}
    assert '语感.txt' not in client.post('/api/writing/context', json=ordinary).json()['prompt']
    assert client.post(f"/api/rules/{uploaded['id']}/adopt", json={}).is_success
    assert '语感.txt' in client.post('/api/writing/context', json=ordinary).json()['prompt']
    other = client.post('/api/ips', json={'name': '另一个IP'}).json()
    assert '语感.txt' not in client.post('/api/writing/context', json={**data, 'ip_id': other['id']}).json()['prompt']

    archived = client.post(f"/api/rules/{uploaded['id']}/archive", json={})
    assert archived.is_success
    assert archived.json()['status'] == 'archived'
    assert archived.json()['body'] == candidate['body']
    for writing_request in (data, ordinary):
        assert '语感.txt' not in client.post('/api/writing/context', json=writing_request).json()['prompt']


def test_pdf_compatibility_glyphs_and_separators_preserve_speaker_turns(env, monkeypatch):
    from backend.app.writer_style import speaker_turns

    app, client, ip, _ = env
    source = '标题\n说话⼈\x011\x0100:00:04\x01\n先给听众一个具体场景。\n说话⼈\x012\x0100:00:08\x01\n其他发言。'
    monkeypatch.setattr('backend.app.writer_learning.text_from', lambda *_: source)
    response = client.post('/api/rules/files', data={'ip_id': ip['id'], 'speaker': '说话人 1'},
                           files={'file': ('逐字稿.pdf', b'%PDF sample')})
    assert response.is_success, response.text
    from backend.app.db import Record
    with app.state.Session() as db:
        payload = db.get(Record, response.json()['id']).payload
        assert speaker_turns(payload['source_text'], payload['source_speaker']) == ['先给听众一个具体场景。']
