"""Tests for the 10-item workflow & UX upgrade batch."""
import json
import httpx
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.main import create_app


def _make_admin(tmp_path):
    app = create_app(tmp_path)
    from backend.app.manage import reset_password
    reset_password(app, 'admin', 'Admin-123456!')
    client = TestClient(app)
    res = client.post('/api/auth/login', json={'username': 'admin', 'password': 'Admin-123456!'})
    assert res.status_code == 200, res.text
    return app, client


def test_manual_material_author_label_and_legacy_fallback(tmp_path):
    app, client = _make_admin(tmp_path)
    me = client.get('/api/auth/me').json()
    expected = f"本人-{me['name']}"

    created = client.post('/api/records/materials', json={
        'title': '手工录入测试素材',
        'body': '这是我自己整理的口播脚本内容，可以直接拿来发。',
        'platform': '抖音',
    })
    assert created.status_code == 200, created.text
    mat_id = created.json()['id']

    # Also insert a legacy manual material with empty author and no collected_at
    with app.state.Session.begin() as db:
        legacy = Record(
            kind='materials',
            owner_id=me['id'],
            payload={'title': '旧手工素材', 'body': '旧内容', 'platform': '抖音', 'status': 'new'},
        )
        db.add(legacy)
        db.flush()
        legacy_id = legacy.id

    rows = client.get('/api/records/materials').json()
    by_id = {r['id']: r for r in rows}

    assert by_id[mat_id]['is_manual'] is True
    assert by_id[mat_id]['manual_author_label'] == expected
    assert by_id[mat_id]['author'] == expected

    assert by_id[legacy_id]['is_manual'] is True
    assert by_id[legacy_id]['manual_author_label'] == expected
    assert by_id[legacy_id]['author'] == expected


def test_manual_material_direct_draft_and_latest_job_restore(tmp_path):
    app, client = _make_admin(tmp_path)
    me = client.get('/api/auth/me').json()
    mat = client.post('/api/records/materials', json={
        'title': '康乐一生结节赔付说明',
        'body': '女性朋友投保康乐一生2026时要注意，乳腺结节和甲状腺结节这两项责任只能赔其一。',
        'platform': '抖音',
    }).json()

    # Initially no active job
    empty = client.get(f"/api/materials/{mat['id']}/writing/latest-job")
    assert empty.status_code == 200
    assert empty.json() == {'active_job': None, 'recent_job': None}

    # Insert an active running job for this material and confirm reopening restores it
    with app.state.Session.begin() as db:
        job = Record(
            kind='jobs',
            owner_id=me['id'],
            payload={
                'status': 'running',
                'progress': 42,
                'stage': '正在组织上下文并调用模型',
                'context': {
                    'material_id': mat['id'],
                    'skill': 'viral-rewrite-writer',
                    'reference': '原视频逐字稿测试恢复文本',
                },
            },
        )
        db.add(job)
        db.flush()
        job_id = job.id

    restored = client.get(f"/api/materials/{mat['id']}/writing/latest-job")
    assert restored.status_code == 200
    data = restored.json()
    assert data['active_job']['id'] == job_id
    assert data['active_job']['status'] == 'running'
    assert data['active_job']['progress'] == 42
    assert data['active_job']['reference_preview'] == '原视频逐字稿测试恢复文本'
    assert 'context' not in data['active_job']

    # Direct save manual material to draft moves material to adopted and creates pending draft
    direct = client.post(f"/api/materials/{mat['id']}/direct-draft", json={
        'title': '康乐一生结节赔付提醒',
        'body': '女性朋友投保时要注意，乳腺和甲状腺结节金只能赔其一，核保前一定看清条款。',
        'skill': 'original-video-writer',
    })
    assert direct.status_code == 200, direct.text
    draft_id = direct.json()['id']

    draft = client.get(f'/api/drafts/{draft_id}').json()
    assert draft['title'] == '康乐一生结节赔付提醒'
    assert draft['skill'] == 'original-video-writer'
    assert draft['status'] == 'pending'
    assert draft['material_id'] == mat['id']

    mats = {r['id']: r for r in client.get('/api/records/materials').json()}
    assert mats[mat['id']]['status'] == 'adopted'


def test_edit_draft_skill_optional_reference_and_sensitive_word_label(tmp_path):
    app, client = _make_admin(tmp_path)
    # Create a viral-rewrite-writer draft WITHOUT reference transcript (now optional!)
    created = client.post('/api/drafts', json={
        'skill': 'viral-rewrite-writer',
        'title': '买重疾险先看这三条',
        'body': '很多人买重疾险只看保额，其实理赔条件和轻中症覆盖范围更关键，先看合同再决定。',
    })
    assert created.status_code == 200, created.text
    draft = created.json()

    detail = client.get(f"/api/drafts/{draft['id']}").json()
    by_id = {c['id']: c for c in detail['checks']}
    assert by_id['body_length']['passed'] is True
    assert by_id['overlap']['passed'] is True
    assert by_id['overlap']['blocking'] is False
    if 'sensitive_words' in by_id:
        assert '飞书' not in by_id['sensitive_words']['name']
        assert by_id['sensitive_words']['name'] == '敏感词校验'

    # Live preview with changed skill (gzh-writer allows 30-char title)
    long_title = '普通家庭配置医疗险与重疾险的完整对比分析指南'  # 22 chars (>16, <=30)
    preview_oral = client.post('/api/drafts/checks', json={
        'draft_id': draft['id'],
        'version': 1,
        'skill': 'viral-rewrite-writer',
        'title': long_title,
        'body': detail['body'],
    }).json()
    assert next(c for c in preview_oral['checks'] if c['id'] == 'title_length')['passed'] is False

    preview_gzh = client.post('/api/drafts/checks', json={
        'draft_id': draft['id'],
        'version': 1,
        'skill': 'gzh-writer',
        'title': long_title,
        'body': detail['body'],
    }).json()
    assert next(c for c in preview_gzh['checks'] if c['id'] == 'title_length')['passed'] is True

    # PATCH draft changes skill persistently
    patched = client.patch(f"/api/drafts/{draft['id']}", json={
        'version': 1,
        'skill': 'gzh-writer',
        'title': long_title,
        'body': detail['body'],
    })
    assert patched.status_code == 200, patched.text
    updated = patched.json()
    assert updated['skill'] == 'gzh-writer'
    assert updated['version'] == 2
    assert next(c for c in updated['checks'] if c['id'] == 'title_length')['passed'] is True
    assert updated['history'][-1]['skill'] == 'viral-rewrite-writer'


def test_draft_ai_suggest_fix_endpoint(tmp_path):
    app, client = _make_admin(tmp_path)
    # Without model enabled -> 409
    no_model = client.post('/api/drafts/ai-suggest-fix', json={
        'skill': 'original-video-writer',
        'title': '这是一个超过十六个字的超级无敌长标题测试一下',
        'body': '加微信私信领资料——来评论区看看吧。',
    })
    assert no_model.status_code == 409

    # Enable model + attach mock transport
    assert client.put('/api/settings', json={
        'model': {
            'base_url': 'https://mock-llm.example/v1',
            'model': 'mock-editor',
            'api_key': 'sk-test-123',
            'enabled': True,
        },
    }).status_code == 200

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith('/chat/completions')
        content = json.dumps({
            'summary': '已精简标题至 16 字以内，并去除导流话术、破折号及评论区字样。',
            'changes': ['标题缩短为 12 字', '删除「加微信」「私信领」与破折号'],
            'title': '家庭保险配置避坑指南',
            'cover': '买保险别踩坑',
            'body': '买家庭保险前先理清预算和保障顺序，优先配齐百万医疗和重疾保障，我把关键条款整理成了一份对照清单供大家参考。',
            'publish_copy': '家庭保险配置核心顺序说明，帮你避开常见投保误区。',
        }, ensure_ascii=False)
        return httpx.Response(200, json={'choices': [{'message': {'content': content}}]})

    app.state.ai_suggest_transport = httpx.MockTransport(_mock_handler)

    res = client.post('/api/drafts/ai-suggest-fix', json={
        'skill': 'original-video-writer',
        'title': '这是一个超过十六个字的超级无敌长标题测试一下',
        'body': '加微信私信领资料——来评论区看看吧。',
    })
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload['suggestion']['title'] == '家庭保险配置避坑指南'
    assert payload['issue_count_before'] > payload['issue_count_after']
    assert payload['blocking_after'] == 0
    assert len(payload['changes']) == 2
