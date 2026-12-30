"""Tests for CRM Executive Operations Dashboard (/api/crm/analytics)."""
from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient

from backend.app.db import Record, business_today
from backend.app.main import create_app


def _setup_client(tmp_path):
    app = create_app(tmp_path)
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    return app, c


def test_crm_analytics_periods_breakdowns_and_effective_premiums(tmp_path):
    app, c = _setup_client(tmp_path)
    today_d = date.fromisoformat(business_today())
    yesterday = (today_d - timedelta(days=1)).isoformat()
    next_month_renewal = (today_d + timedelta(days=18)).isoformat()

    # Create two CRM customers
    c1 = c.post('/api/crm/customers', json={
        'name': '张先生',
        'source': '抖音',
        'follow_level': 'A',
        'deal_status': '已成交',
        'proposal_need': '已出方案',
        'customer_type': '新客户',
    }).json()
    c2 = c.post('/api/crm/customers', json={
        'name': '李女士',
        'source': '小红书',
        'follow_level': 'S',
        'deal_status': '方案制作中',
        'proposal_need': '方案制作中',
        'customer_type': '老客户',
    }).json()

    # Add followups (one manual, one wechat_daily)
    assert c.post(f"/api/crm/customers/{c1['id']}/followups", json={
        'contact_date': today_d.isoformat(),
        'summary': '沟通家庭重疾险保额方案',
        'record_type': 'manual',
    }).status_code == 200
    with app.state.Session() as db:
        admin_id = db.query(Record).filter(Record.id == c1['id']).first().owner_id
        db.add(Record(
            id='fu-wx-test-1',
            kind='crm_followup',
            owner_id=admin_id,
            payload={
                'customer_id': c2['id'],
                'contact_date': yesterday,
                'record_type': 'wechat_daily',
                'summary': '微信沟通续保时间',
            },
        ))
        # Add one active policy and one surrendered policy to verify only active counts in premium
        db.add(Record(
            id='pol-active-1',
            kind='crm_policy',
            owner_id=admin_id,
            payload={
                'customer_id': c1['id'],
                'member_name': '张先生',
                'category': '重疾险',
                'product_name': '守卫者重疾',
                'annual_premium': 6800.0,
                'effective_date': today_d.isoformat(),
                'renewal_date': next_month_renewal,
                'status': '生效中',
            },
        ))
        db.add(Record(
            id='pol-surrender-1',
            kind='crm_policy',
            owner_id=admin_id,
            payload={
                'customer_id': c2['id'],
                'member_name': '李女士',
                'category': '医疗险',
                'product_name': '旧医疗险',
                'annual_premium': 1200.0,
                'effective_date': today_d.isoformat(),
                'renewal_date': next_month_renewal,
                'status': '已退保',
            },
        ))
        db.commit()

    # Check all 4 periods: day, month, quarter, year
    expected_spans = [('day', 14), ('month', 12), ('quarter', 8), ('year', 5)]
    for period, exp_len in expected_spans:
        resp = c.get(f'/api/crm/analytics?period={period}')
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body['period'] == period
        assert len(body['buckets']) == exp_len
        assert len(body['series']['customers_new']) == exp_len
        assert len(body['series']['followups_total']) == exp_len
        assert len(body['series']['premium_amount']) == exp_len

        kpi_map = {k['id']: k for k in body['kpis']}
        assert kpi_map['customers']['value'] == 2
        assert kpi_map['followups']['value'] == 2
        # Active premium only (6800), excluding surrendered 1200!
        assert kpi_map['premium']['value'] == 6800.0
        assert kpi_map['premium']['total'] == 6800.0
        assert kpi_map['policies']['total'] == 1
        # Pure CRM scope: zero public-domain acquisition metrics leak into CRM analytics
        assert 'acquisition' not in kpi_map
        assert 'archive_files' in kpi_map
        assert 'materials_count' not in body['series']
        assert 'drafts_count' not in body['series']
        assert 'published_posts_count' not in body['series']
        assert 'content_platform' not in body['breakdowns']
        assert 'file_category' in body['breakdowns']
        assert 'effective_leads_total' not in body['health_metrics']

        # Breakdowns check
        src_all = {i['name']: i['value'] for i in body['breakdowns']['source']['all']}
        assert src_all == {'抖音': 1, '小红书': 1}
        prem_all = {i['name']: i['value'] for i in body['breakdowns']['policy_category_premium']['all']}
        assert prem_all == {'重疾险': 6800.0}
        status_all = {i['name']: i['value'] for i in body['breakdowns']['policy_status']['all']}
        assert status_all == {'生效中': 1, '已退保': 1}
        assert body['health_metrics']['high_intent_count'] == 2
        assert body['health_metrics']['deal_closed_count'] == 1
        assert body['health_metrics']['renewals_30d_count'] == 1
        assert body['health_metrics']['renewals_30d_premium'] == 6800.0
        assert body['top_customers'][0]['name'] == '张先生'
        assert body['top_customers'][0]['annual_premium'] == 6800.0

    # Offset navigation works (offset=-1 enables can_next)
    prev_resp = c.get('/api/crm/analytics?period=month&span=6&offset=-1')
    assert prev_resp.status_code == 200
    prev_body = prev_resp.json()
    assert len(prev_body['buckets']) == 6
    assert prev_body['range']['can_next'] is True


def test_crm_analytics_respects_user_isolation(tmp_path):
    app, admin = _setup_client(tmp_path)
    assert admin.post('/api/crm/customers', json={'name': '管理员私有客户', 'source': '抖音'}).status_code == 200
    team = admin.post('/api/teams', json={'name': '测试组'}).json()
    created = admin.post('/api/users', json={
        'username': 'crm_member_1',
        'name': '顾问小王',
        'password': 'MemberPass123!',
        'role': 'member',
        'team_id': team['id'],
        'ip_ids': [],
    })
    assert created.status_code == 200, created.text

    member = TestClient(app)
    assert member.post('/api/auth/login', json={'username': 'crm_member_1', 'password': 'MemberPass123!'}).status_code == 200
    r = member.get('/api/crm/analytics?period=month')
    assert r.status_code == 200, r.text
    kpi_map = {k['id']: k for k in r.json()['kpis']}
    assert kpi_map['customers']['total'] == 0
    assert r.json()['top_customers'] == []
