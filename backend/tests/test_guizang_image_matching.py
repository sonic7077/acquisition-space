"""Unit tests for Guizang visual query precision, StockSnap relevance filtering,
and Boss Manual persona-faithful scene planning."""
from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import Record, User
from backend.app.integrations import guizang_social_card as gz
from backend.app.integrations import web_images
from backend.app.kb_images import _resolve_boss_manual_for_images
from backend.app.main import create_app


def test_baby_insurance_extracts_concrete_baby_visuals_without_financial_triggers():
    slots = web_images.extract_queries(
        '0到6岁宝宝保险，几岁该换重点',
        '给0到6岁宝宝买保险，刚满月先办少儿医保，1岁前后看住院医疗，3岁入园核对意外和保障。',
        max_slots=3,
    )
    assert len(slots) == 3
    first_en = slots[0]['query_en'].lower()
    assert 'baby' in first_en or 'mother' in first_en or 'child' in first_en
    for s in slots:
        en = s['query_en'].lower()
        assert 'insurance' not in en
        assert 'financial' not in en
        assert 'finance' not in en


def test_openverse_filters_skyscrapers_pets_and_camera_filenames():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if 'api.openverse.org/v1/images/' in url:
            return httpx.Response(200, json={
                'results': [
                    {
                        'id': 'bad-building',
                        'title': 'The Rockefeller Center',
                        'url': 'https://live.staticflickr.com/2626/4178808514_b45a8df6da_b.jpg',
                        'thumbnail': 'https://live.staticflickr.com/2626/4178808514_b45a8df6da_b.jpg',
                        'width': 1200,
                        'height': 800,
                        'source': 'flickr',
                        'license': 'by',
                        'tags': [{'name': 'financial'}, {'name': 'building'}],
                    },
                    {
                        'id': 'bad-cat',
                        'title': 'Cat portrait',
                        'url': 'https://live.staticflickr.com/1111/cat_b.jpg',
                        'thumbnail': 'https://live.staticflickr.com/1111/cat_b.jpg',
                        'width': 1200,
                        'height': 800,
                        'source': 'flickr',
                        'license': 'by',
                        'tags': [{'name': 'baby'}, {'name': 'cat'}],
                    },
                    {
                        'id': 'bad-generic',
                        'title': 'Week 1.',
                        'url': 'https://live.staticflickr.com/5244/week1_b.jpg',
                        'thumbnail': 'https://live.staticflickr.com/5244/week1_b.jpg',
                        'width': 1200,
                        'height': 800,
                        'source': 'flickr',
                        'license': 'by',
                        'tags': [{'name': 'family'}],
                    },
                    {
                        'id': 'good-baby',
                        'title': 'Baby Mother',
                        'url': 'https://cdn.stocksnap.io/img-thumbs/960w/GOODBABY.jpg',
                        'thumbnail': 'https://cdn.stocksnap.io/img-thumbs/960w/GOODBABY.jpg',
                        'width': 5472,
                        'height': 3648,
                        'source': 'stocksnap',
                        'license': 'cc0',
                        'tags': [{'name': 'baby'}, {'name': 'mother'}, {'name': 'family'}],
                    },
                ],
            })
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    hits = web_images.search_web_images('0到6岁宝宝保险', query_en='baby mother', limit=4, transport=transport)
    titles = [h['title'] for h in hits]
    assert 'Baby Mother' in titles
    assert 'The Rockefeller Center' not in titles
    assert 'Cat portrait' not in titles
    assert 'Week 1.' not in titles
    assert hits[0]['source_name'] == 'StockSnap CC0 精选摄影'


def test_boss_manual_plans_strictly_match_actual_persona_without_unrelated_seniors():
    young_family_manual = """---
name: writer-test
description: "张总的老板说明书"
---
# 张总 · 老板说明书
## 死规矩
- 事实只使用共享知识库中已核验资料。
## 我的12问
### 1. 你是谁？
从事家庭风险与保障规划 9 年的独立顾问，累计为 600+ 户家庭做过保单体检与方案配置。
### 2. 你的客户是谁？
30–45 岁一二线城市已婚有娃的家庭支柱，最焦虑买错产品花冤枉钱、真出事时理赔扯皮。
### 3. 你卖什么？
家庭全险定制规划与保单托管服务；主力家庭年缴方案区间在 8000–30000 元，企业团险按人数定制。
### 5. 客户最常问的问题？
预算 1 万一家三口怎么配？体检查出结节还能买吗？百万医疗会停售吗？
"""
    plans = gz.plan_boss_image_queries(
        {'industry': '保险经纪人', 'boss_name': '张总', 'positive_terms': ['养老', '老人']},
        young_family_manual,
        max_queries=5,
    )
    all_en = ' '.join(p['query_en'].lower() for p in plans)
    all_zh = ' '.join(p['query'] for p in plans)
    assert 'family' in all_en
    assert 'doctor' in all_en or 'medical' in all_en
    assert 'business' in all_en or 'writing' in all_en
    # Must NOT force unrelated retirement/senior photos when the manual serves 30-45 young parents
    assert 'senior' not in all_en
    assert '养老' not in all_zh

    # Conversely, when a manual explicitly focuses on retirement/seniors, it SHOULD include senior scenes
    senior_manual = """# 王姐 · 老板说明书
## 我的12问
### 1. 你是谁？
专注退休养老规划与父母长辈保障配置 8 年的顾问。
### 2. 你的客户是谁？
50–65 岁准备退休的中老年群体以及替父母买保险的子女。
"""
    senior_plans = gz.plan_boss_image_queries(
        {'industry': '养老保险顾问', 'boss_name': '王姐'},
        senior_manual,
        max_queries=4,
    )
    assert any('senior' in p['query_en'].lower() for p in senior_plans)


def test_boss_manual_resolution_falls_back_for_team_leader(tmp_path):
    app = create_app(tmp_path)
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    team = c.post('/api/teams', json={'name': '图库测试组'}).json()
    ip = c.post('/api/ips', json={'name': '图库IP', 'team_id': team['id']}).json()
    c.post('/api/users', json={
        'username': 'li_leader', 'name': '李总', 'password': 'LeaderPassword123!',
        'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
    })
    with app.state.Session() as db:
        admin = db.query(User).filter(User.username == 'admin').first()
        li = db.query(User).filter(User.username == 'li_leader').first()
        db.add(Record(
            kind='knowledge',
            ip_id=None,
            owner_id=admin.id,
            payload={
                'title': '李总·老板说明书',
                'category_id': 'owner-manual',
                'category_path': '1-老板说明书/老板说明书',
                'status': 'verified',
                'text': '# 李总 · 老板说明书\n## 我的12问\n### 1. 你是谁？\n专注少儿与家庭保障的独立顾问。\n### 2. 你的客户是谁？\n一二线城市 0到6岁宝宝家长。',
            },
        ))
        db.commit()
        resolved_title, resolved_text = _resolve_boss_manual_for_images(db, li)
    assert resolved_title == '李总·老板说明书'
    assert '0到6岁宝宝家长' in resolved_text
