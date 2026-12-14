from fastapi.testclient import TestClient

from backend.app.main import create_app


def test_approve_with_confirm_warnings_and_no_fact_status_rule(tmp_path):
    app = create_app(tmp_path)
    admin = TestClient(app)
    assert admin.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    ip = admin.post('/api/ips', json={'name': '测试IP'}).json()

    # Create a draft violating multiple rules (long title > 16 chars, traffic phrase, anti-AI phrase)
    draft = admin.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'original-video-writer',
        'title': '这是一个明显超过十六个字限制的测试长标题用于验证规则提示',
        'body': '今天按同口径拆解，私信我领取内部方案，帮你少走弯路。',
    }).json()
    reviewed = admin.get(f"/api/drafts/{draft['id']}").json()
    check_ids = {c['id']: c for c in reviewed['checks']}
    # Fact status rule is removed
    assert 'facts' not in check_ids
    # Blocking rules and advisory warnings are still detected and reported
    assert check_ids['title_length']['passed'] is False and check_ids['title_length']['blocking'] is True
    assert check_ids['traffic']['passed'] is False and check_ids['traffic']['blocking'] is True

    # Without confirm_warnings -> still returns 409 so callers must show warning confirmation first
    blocked = admin.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']})
    assert blocked.status_code == 409

    # Stale version with confirm_warnings -> still rejected (409)
    stale = admin.post(f"/api/drafts/{draft['id']}/approve", json={'version': 999, 'confirm_warnings': True})
    assert stale.status_code == 409

    # With confirm_warnings=True -> user confirmed warning modal -> draft approved and enters next stage
    approved = admin.post(f"/api/drafts/{draft['id']}/approve", json={
        'version': draft['version'],
        'confirm_warnings': True,
    })
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body['status'] == 'approved'
    assert body['approved_version'] == draft['version']
    acked_ids = {item['id'] for item in body.get('approved_with_warnings') or []}
    assert 'title_length' in acked_ids
    assert 'traffic' in acked_ids

    # Auxiliary analysis outputs can still never be approved as publishable drafts
    aux = admin.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'customer-needs-miner',
        'title': '需求洞察分析',
        'body': '客户分析汇总内容。',
    }).json()
    aux_approve = admin.post(f"/api/drafts/{aux['id']}/approve", json={
        'version': aux['version'],
        'confirm_warnings': True,
    })
    assert aux_approve.status_code == 409
