"""Tests for Tier-3 Customer Lead Evaluation Rubric, base-rule precision fixes,
dry-run preview, team inheritance, and Boss-Manual-grounded AI semantic review."""
from __future__ import annotations

import json
import httpx
from fastapi.testclient import TestClient

from backend.app.demand_analysis import EVAL_PRESETS, labels
from backend.app.main import create_app


def _login(client: TestClient, username: str = 'admin', password: str = 'admin') -> None:
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text


def test_base_rules_fix_all_four_real_world_misclassification_buckets():
    # 1. @豆包 / AI bot instructions -> C / 无关 (NOT effective)
    ai_noise = labels({'body': '@豆包帮我总结下立刻发给我'})
    assert ai_noise['intent'] == '无关' and ai_noise['effective_demand'] is False and ai_noise['lead_grade'] == 'C'

    # 2. Peer recruitment / spam -> C / 无关 (NOT effective)
    spam = labels({'body': '借您的风水宝地，发个招聘公告哦！招聘一位保险业务经理，六险二金'})
    assert spam['intent'] == '无关' and spam['effective_demand'] is False

    # 3. Drug-list / claim-doc context -> NOT misclassified as 要资料
    drug_list = labels({'body': '有没有姐妹保了不限清单的百万医疗推荐一下'})
    assert drug_list['intent'] == '问方案' and drug_list['effective_demand'] is True
    claim_doc = labels({'body': '我家四口人中招甲癌，出院后一星期整理资料送到保司'})
    assert claim_doc['intent'] != '要资料'

    # 4. Rescued high-intent underwriting / multi-sentence family consultations -> S / A effective
    underwriting = labels({'body': '乳腺结节+肝脏结节+室性早博+多囊卵巢能买哪种[笑哭R]'})
    assert underwriting['content_type'] == '需求'
    assert underwriting['intent'] == '问方案'
    assert underwriting['effective_demand'] is True
    assert underwriting['lead_grade'] == 'S'

    mid_sentence_q = labels({'body': '你好 我想问一下 之前我父亲结石住院 之后好了 他还有一些慢性病可以投保吗 我母亲也是'})
    assert mid_sentence_q['content_type'] == '需求'
    assert mid_sentence_q['intent'] == '问方案'
    assert mid_sentence_q['effective_demand'] is True
    assert mid_sentence_q['lead_grade'] == 'S'

    social_sec = labels({'body': '姐姐我想问一下你的社保交的是哪种类型的啊 是职工社保还是居民社保呀'})
    assert social_sec['intent'] == '问方案' and social_sec['effective_demand'] is True

    # 5. Generic praise "建议全国推广" -> NOT effective
    praise = labels({'body': '建议全国推广'})
    assert praise['intent'] == '无关' and praise['effective_demand'] is False


def test_custom_rubric_crud_preview_and_reanalyze_preserves_manual(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin)

        l1 = admin.post('/api/records/leads', json={'title': '定制咨询', 'body': '请问企业财税合规顾问年费多少'}).json()
        l2 = admin.post('/api/records/leads', json={'title': '同行词', 'body': '代理记账同行交流加个关注'}).json()
        l3 = admin.post('/api/records/leads', json={'title': '人工固定', 'body': '只是路过打个卡'}).json()
        # Manually mark l3 as 问价格 -> must be preserved across custom rubric & reanalysis!
        admin.patch(f"/api/records/leads/{l3['id']}", json={'intent': '问价格'})

        meta = admin.get('/api/leads/evaluation-rules')
        assert meta.status_code == 200, meta.text
        assert len(meta.json()['presets']) >= 4

        draft_rubric = {
            'preset_id': 'custom',
            'name': '企业财税专属评价体系',
            'industry': '企业财税',
            'min_effective_score': 3,
            'enable_base_rules': True,
            'grade_thresholds': {'S': 5, 'A': 3, 'B': 2},
            'exclude_keywords': ['同行交流', '代理记账同行'],
            'custom_rules': [
                {
                    'id': 'tax-s',
                    'name': '企业财税年费高意向',
                    'grade': 'S',
                    'score': 5,
                    'intent': '问价格',
                    'content_type': '需求',
                    'effective': True,
                    'keywords': ['财税合规', '年费'],
                    'combo_keywords': ['企业', '请问'],
                    'description': '明确咨询企业财税顾问报价的高客单线索',
                },
            ],
            'ai_review_criteria': '重点识别有企业财税合规或审计需求的企业主，排除同行交流。',
        }

        # Dry-run preview does not persist
        prev = admin.post('/api/leads/evaluation-rules/preview', json=draft_rubric)
        assert prev.status_code == 200, prev.text
        pjson = prev.json()
        assert pjson['total'] == 3
        assert pjson['after_grades']['S'] >= 1
        assert admin.get('/api/leads/evaluation-rules').json()['rubric']['name'] == '系统默认评价体系'

        # Save rubric and reanalyze
        saved = admin.put('/api/leads/evaluation-rules', json=draft_rubric)
        assert saved.status_code == 200, saved.text
        re = admin.post('/api/comments/analyze', json={})
        assert re.status_code == 200 and re.json()['analyzed'] == 3

        all_leads = {r['id']: r for r in admin.get('/api/records/leads').json()}
        assert all_leads[l1['id']]['lead_grade'] == 'S'
        assert all_leads[l1['id']]['lead_score'] == 5
        assert all_leads[l1['id']]['matched_rule'] == '企业财税年费高意向'
        assert all_leads[l2['id']]['lead_grade'] == 'C'
        assert all_leads[l2['id']]['effective_demand'] is False
        assert all_leads[l2['id']]['matched_rule'] == '黑名单排除'
        # Manual label strictly preserved!
        assert all_leads[l3['id']]['intent'] == '问价格'
        assert 'intent' in all_leads[l3['id']]['manual_labels']
        assert all_leads[l3['id']]['effective_demand'] is True


def test_ai_semantic_review_uses_owner_manual_and_rubric_and_persists(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    captured_payloads: list[dict] = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            req_json = kwargs['json']
            user_msg = json.loads(req_json['messages'][1]['content'])
            captured_payloads.append(user_msg)
            results = []
            for item in user_msg['comments']:
                if '姐都47了' in item['body']:
                    results.append({
                        'id': item['id'],
                        'content_type': '共鸣',
                        'intent': '无关',
                        'lead_grade': 'C',
                        'lead_score': 0,
                        'effective_demand': False,
                        'reason': '属于对博主年龄的感叹调侃，无保险咨询意图',
                        'suggested_action': '',
                    })
                else:
                    results.append({
                        'id': item['id'],
                        'content_type': '需求',
                        'intent': '问方案',
                        'lead_grade': 'S',
                        'lead_score': 5,
                        'effective_demand': True,
                        'reason': '符合老板说明书目标客群，有明确家庭规划咨询需求',
                        'suggested_action': '围绕家庭医疗保单缺口出答疑选题',
                    })
            raw = json.dumps({'results': results}, ensure_ascii=False)
            return httpx.Response(
                200,
                json={'choices': [{'message': {'content': raw}}]},
                request=httpx.Request('POST', url),
            )

    monkeypatch.setattr('backend.app.integrations.common.client', lambda _app: FakeClient())

    with TestClient(app) as admin:
        _login(admin)

        # Create Boss Manual so AI review can reference it
        answers = [
            '深耕家庭保险规划9年', '30-45岁家庭支柱', '家庭全险定制与保单体检，年缴8000-30000元',
            '47起真实理赔案例', '预算一万怎么配', '反对只吹卖点不讲免责', '不承诺收益',
            '直接平实讲账', '看明白条款再掏钱', '称呼你或各位朋友', '600', '视频号与小红书',
        ]
        gen = admin.post('/api/writers/generate', json={'name': '张伟', 'industry': '保险咨询', 'answers': answers})
        assert gen.status_code == 200, gen.text

        # Seed a gray-zone false-positive long comment & a true complex consultation comment
        fp_lead = admin.post('/api/records/leads', json={
            'title': '感叹评论',
            'body': '我以为是那种大学生刚毕业工作几年给自己规划养老生活呢，结果姐都47了？？？',
        }).json()
        true_lead = admin.post('/api/records/leads', json={
            'title': '复杂咨询',
            'body': '家里两个老人加上我们夫妻俩，今年想系统梳理一遍医疗和重疾缺口，不知道先从哪块下手比较稳妥',
        }).json()

        # Without model configured -> clear 409 error
        no_model = admin.post('/api/leads/ai-review', json={'scope': 'gray_zone', 'limit': 10})
        assert no_model.status_code == 409

        # Configure model & apply insurance preset
        admin.put('/api/settings', json={'model': {
            'base_url': 'https://mock-llm.local/v1',
            'model': 'gpt-test',
            'api_key': 'sk-test-123',
            'enabled': True,
        }})
        admin.put('/api/leads/evaluation-rules', json=EVAL_PRESETS['insurance'])

        rev = admin.post('/api/leads/ai-review', json={'scope': 'gray_zone', 'limit': 10})
        assert rev.status_code == 200, rev.text
        rjson = rev.json()
        assert rjson['reviewed'] == 2
        assert rjson['owner_manual_used'] == '张伟·老板说明书'
        # Verify both Boss Manual AND custom evaluation rubric were sent to LLM
        assert captured_payloads
        assert captured_payloads[0]['owner_manual']['title'] == '张伟·老板说明书'
        assert captured_payloads[0]['evaluation_rubric']['name'] == '保险规划与核保评价体系'

        # Verify persisted AI review results on leads list
        rows = {r['id']: r for r in admin.get('/api/records/leads').json()}
        assert rows[fp_lead['id']]['ai_reviewed'] is True
        assert rows[fp_lead['id']]['lead_grade'] == 'C'
        assert rows[fp_lead['id']]['effective_demand'] is False
        assert rows[true_lead['id']]['ai_reviewed'] is True
        assert rows[true_lead['id']]['lead_grade'] == 'S'
        assert rows[true_lead['id']]['effective_demand'] is True
        assert rows[true_lead['id']]['ai_suggested_action'] == '围绕家庭医疗保单缺口出答疑选题'
