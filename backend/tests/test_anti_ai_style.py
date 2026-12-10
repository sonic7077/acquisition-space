from fastapi.testclient import TestClient

from backend.app.anti_ai_style import ANTI_AI_PROMPT_RULES, BUILTIN_STYLE_RULES, check_anti_ai_style
from backend.app.main import create_app
from backend.app.writing import build_context, checks


def _login(client, username, password):
    assert client.post('/api/auth/login', json={'username': username, 'password': password}).status_code == 200


def test_anti_ai_prompt_injected_for_content_skills_only():
    for skill in ('original-video-writer', 'viral-rewrite-writer', 'gzh-writer', 'tietu-writer', 'moments-writer'):
        ctx = build_context(None, [], '商业保险获客', skill)
        assert '系统通用去 AI 味表达约束' in ctx['prompt']
        assert ANTI_AI_PROMPT_RULES.strip() in ctx['prompt']

    analysis_ctx = build_context(None, [], '需求挖掘', 'customer-needs-miner')
    assert '系统通用去 AI 味表达约束' not in analysis_ctx['prompt']


def test_anti_ai_style_checker_detects_all_categories_and_avoids_false_positives():
    dirty = {
        'title': '先说结论：最狠的是这套底层逻辑',
        'body': (
            '你以为买保险看价格？错！这其实不是价格问题，而是认知问题。'
            '我们给到客户的是一份松弛的保障方案，不仅省钱，简直是拉满体验。'
            '任务 1:拆、盘、点需求，狠狠地把风险焊死。'
            '他简直是神一般的存在，很真实。这就够了。'
        ),
        'publish_copy': '穩穩地給到一份底層邏輯，這就夠了',
        'skill': 'original-video-writer',
    }
    res = check_anti_ai_style(dirty)
    assert res['id'] == 'anti_ai_style'
    assert res['passed'] is False
    assert res['blocking'] is False
    categories = {h['category'] for h in res['style_hits']}
    assert categories == {'高频词汇', '标志性句式', '结构习惯', '其他特征'}
    matched = {h['matched'] for h in res['style_hits']}
    assert '给到' in matched
    assert '松弛' in matched
    assert '底层逻辑' in matched
    assert '穩穩地' in matched or '給到' in matched

    clean = {
        'title': '最近帮三位客户复核保单后发现的常见缺口',
        'body': (
            '最近连续复核了三份家庭保单，最后发现大家最容易漏看的是免责条款和等待期。'
            '我们直接向客户提供一份逐项对照说明，把保障范围、保费支出和理赔条件讲清楚，'
            '方便家人按自己的预算决定是否配置。'
        ),
        'publish_copy': '最近整理了保单复核中的三项常见问题，供家庭规划参考。',
        'skill': 'original-video-writer',
    }
    ok = check_anti_ai_style(clean)
    assert ok['passed'] is True
    assert ok['hit_count'] == 0


def test_default_writers_and_review_check_expose_anti_ai_rules(tmp_path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as admin:
        _login(admin, 'admin', 'admin')
        defaults = admin.get('/api/default-writers').json()
        assert defaults
        assert len(defaults[0]['builtin_style_rules']) == len(BUILTIN_STYLE_RULES) == 4

        review = admin.post('/api/drafts/checks', json={
            'skill': 'original-video-writer',
            'title': '先说结论',
            'body': '我们要给到客户松弛的体验，这不是卖产品，而是做服务，这就够了。',
        })
        assert review.status_code == 200, review.text
        style_check = next(c for c in review.json()['checks'] if c['id'] == 'anti_ai_style')
        assert style_check['passed'] is False
        assert style_check['blocking'] is False
        assert style_check['hit_count'] >= 4

    # Auxiliary analysis skill does not include anti_ai_style check
    analysis_checks = checks({'skill': 'customer-needs-miner', 'title': '分析', 'body': '给到松弛'})
    assert not any(c['id'] == 'anti_ai_style' for c in analysis_checks)
