"""Tests for 42-魔方排版 WeChat 18-component typography, theme derivation, and skeleton imitation."""
from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.operations.wechat_draft import render_wechat_html
from backend.app.operations.wechat_mofang import (
    PALETTE_KEYS,
    analyze_reference_article,
    derive_palette,
    list_mofang_themes,
)


def _login(client: TestClient, username: str, password: str) -> None:
    r = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert r.status_code == 200, r.text


def test_mofang_themes_and_palette_derivation():
    themes = list_mofang_themes()
    assert len(themes) >= 12
    for t in themes:
        pal = t['palette']
        for k in PALETTE_KEYS:
            assert k in pal and pal[k], f"{t['id']} missing {k}"
        # Ensure calibrated body text contrast (not washed out #767676 or bright blue)
        assert pal['text_main'].upper() not in ('#767676', '#1F4F8A')

    derived = derive_palette('#B8623A')
    for k in PALETTE_KEYS:
        assert k in derived and derived[k]
    assert derived['primary'] == '#B8623A'


def test_mofang_reference_skeleton_feasibility_and_ssrf_guard():
    clean_html = """
    <html><head><title>爆款保险避坑指南</title></head><body>
    <div id="js_content">
      <section style="background-color:#2b2824;padding:18px;"><p style="color:#fff;">买错一份重疾险，往往不是因为价格太贵，而是忽略了最关键的三条免责条款。</p></section>
      <h2>01 为什么先看条款再看价格</h2>
      <p>很多家庭买保险只看首年保费，却忽略了长期续保稳定性。</p>
      <section style="background-color:#faf7f2;border-left:4px solid #b68944;padding:12px;"><p>核心原则：先保大风险，再补小医疗。</p></section>
      <section style="background-color:#b68944;padding:20px;text-align:center;"><p style="color:#fff;">好方案一定先替你兜底最坏情况。</p></section>
      <section style="border-top:2px dashed #ddd;"></section>
      <section style="background-color:#2b2824;padding:18px;"><p style="color:#fff;">总结：配置家庭保障前先做保单体检，每年至少复核一次家庭责任变化。</p></section>
    </div></body></html>
    """
    res = analyze_reference_article(html_source=clean_html)
    assert res['ok'] is True
    assert res['title'] == '爆款保险避坑指南'
    types = [s['type'] for s in res['skeleton']]
    assert 'intro_card' in types
    assert 'section_heading' in types
    assert 'verdict_card' in types
    assert res['feasibility']['level'] == 'green'
    assert res['feasibility']['similarity_pct'] >= 70
    for k in PALETTE_KEYS:
        assert res['extracted_palette'].get(k)

    # SVG-dense + foreignObject + horizontal scroll -> red warning!
    svg_dense_html = (
        '<div id="js_content" style="overflow-x:auto;">'
        + ''.join(f'<svg><filter id="f{i}"></filter><foreignObject>x</foreignObject></svg>' for i in range(10))
        + ''.join(f'<div style="display:flex;color:#{i:02x}80{9-i:02x}0;">块{i}</div>' for i in range(1, 13))
        + '</div>'
    )
    bad = analyze_reference_article(html_source=svg_dense_html)
    assert bad['feasibility']['level'] == 'red'
    assert bad['feasibility']['svg_count'] >= 10
    assert any('SVG' in r for r in bad['feasibility']['risks'])


def test_mofang_18_components_xss_escaping_and_api_end_to_end(tmp_path):
    rich_body = """【导语】家庭风险规划前先看清<script>alert(1)</script>三条底线，避免多花冤枉钱。

## 第一章 核心判断框架

普通正文包含 ==高亮关键词==、**加粗重点观点** 以及 __下划线结论语__。

### 1.1 方案对比

| 常规方案 | 定制规划方案 |
| --- | --- |
| 盲目堆砌附加险 | 按家庭负债与现金流精确测算 |

### 1.2 收益测算对比

| 60岁 | 70岁 | 80岁 |
| --- | --- | --- |
| 68.4万 | 128.6万 | 192.1万 |
| 现价稳健 | 累计领31万 | 终身保障 |

第一步：梳理家庭现有保单与房贷负债。
第二步：优先配齐百万医疗与定期寿险。
第三步：再用闲置资金做长期稳健储蓄。

股东背景：北京市西城区国资委控股
成立年限：超过20年稳健经营

Q：有甲状腺结节还能买医疗险吗？
A：可以通过智能核保或人工预核保，优先选择不留拒保记录的产品。

1. 先保大人：家庭经济支柱优先配置。
2. 再保孩子：重点覆盖大病与意外。

- 明确预算不超过年收入 10%
- 核对等待期与免责条款

---

【金句】保险不是买最贵的，而是买最匹配家庭责任的。

【结论】先体检再配置，每年复核一次保单结构。
"""
    html_out = render_wechat_html(
        rich_body,
        image_urls=['https://mmbiz.qpic.cn/demo_img_1.png'],
        layout_config={'theme_id': 'yuelu-zaowu'},
    )
    assert '<script>' not in html_out
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html_out
    assert '#B8623A' in html_out  # yuelu-zaowu primary
    assert '#F4EFE6' in html_out  # yuelu-zaowu bg_main
    assert 'https://mmbiz.qpic.cn/demo_img_1.png' in html_out
    assert 'display:table-cell' in html_out
    assert 'border-top:2px dashed' in html_out
    assert 'Q：有甲状腺结节还能买医疗险吗？' in html_out

    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, 'admin', 'admin')

        # 1. Themes endpoint
        t_res = client.get('/api/wechat/layout/themes')
        assert t_res.status_code == 200
        assert len(t_res.json()['themes']) >= 12

        # 2. Brand color derivation endpoint
        d_res = client.post('/api/wechat/layout/derive-palette', json={'primary': '#1F4F8A'})
        assert d_res.status_code == 200
        assert d_res.json()['palette']['quote_bg']
        assert d_res.json()['palette']['divider']

        # 3. Analyze endpoint blocks private loopback SSRF URLs
        ssrf = client.post('/api/wechat/layout/analyze', json={'url': 'http://127.0.0.1:8787/api/health'})
        assert ssrf.status_code == 422

        # 4. Create approved gzh-writer draft, preview & save layout -> reflected in /api/schedules/content-options
        ip_res = client.post('/api/ips', json={'name': '魔方排版测试IP', 'positioning': '家庭风险规划'})
        assert ip_res.status_code in (200, 201), ip_res.text
        ip_id = ip_res.json()['id']
        api_body = """导语：家庭风险规划前先看清三条底线，避免多花冤枉钱。

一、核心判断框架

很多家庭在配置方案时容易只看首年支出，却忽略了长期续保稳定性与免责条款边界。

第一步：梳理家庭现有保单与房贷负债。
第二步：优先配齐医疗与定期保障。

股东背景：北京市西城区国资委控股
成立年限：稳健经营超过二十年

问：有甲状腺结节还能配置吗？
答：可以通过智能核保或人工预核保，优先选择不留拒保记录的方案。

结论：先体检再配置，每年复核一次保单结构。
"""
        draft_res = client.post('/api/drafts', json={
            'ip_id': ip_id,
            'title': '家庭保障体检实操指南',
            'skill': 'gzh-writer',
            'body': api_body,
            'fact_status': 'none',
        })
        assert draft_res.status_code in (200, 201), draft_res.text
        draft = draft_res.json()
        app_res = client.post(f"/api/drafts/{draft['id']}/approve", json={'version': 1})
        assert app_res.status_code == 200, app_res.text

        prev = client.post('/api/wechat/layout/preview', json={
            'draft_id': draft['id'],
            'theme_id': 'yuelu-zaowu',
            'skeleton': [
                {'index': 1, 'type': 'intro_card', 'label': '引言卡片'},
                {'index': 2, 'type': 'section_heading', 'label': '章节标题'},
                {'index': 3, 'type': 'centered_quote', 'label': '居中金句'},
                {'index': 4, 'type': 'verdict_card', 'label': '结尾判断卡片'},
            ],
            'reference_title': '爆款保险避坑指南',
            'save_to_draft': True,
        })
        assert prev.status_code == 200, prev.text
        pdata = prev.json()
        assert pdata['saved'] is True
        assert pdata['skeleton_applied'] is True
        assert pdata['theme_id'] == 'yuelu-zaowu'
        assert 'intro_card' in pdata['components_used']
        assert 'steps_card' in pdata['components_used']
        assert 'info_grid' in pdata['components_used']
        assert 'qa_block' in pdata['components_used']
        assert 'verdict_card' in pdata['components_used']

        co = client.get('/api/schedules/content-options', params={'draft_id': draft['id']}).json()
        assert co['wechat_layout']['theme_id'] == 'yuelu-zaowu'
        assert co['wechat_layout']['reference_title'] == '爆款保险避坑指南'
        assert len(co['wechat_layout']['skeleton']) == 4


def test_mofang_baoyu_fusion_50_themes_cjk_format_table_and_footnotes():
    from backend.app.operations.wechat_mofang import format_baoyu_cjk_text, render_mofang_wechat_html

    # 1) All 50 calibrated themes unlocked with group metadata
    themes = list_mofang_themes()
    assert len(themes) == 50
    groups = {t['group'] for t in themes}
    assert {'雅致系列', '简约系列', '聚焦系列', '醒目系列', '科技极简', '品牌与创意'}.issubset(groups)
    assert any(t['id'] == 'sunset-amber' for t in themes)
    assert any(t['id'] == 'focus-red' and '""' not in t['palette']['highlight_bg'] for t in themes)

    # 2) Baoyu CJK preprocessing cleans spacing, fullwidth commas, quotes, and bold boundaries while keeping URLs/tags safe
    raw = '康乐一生2026的"特药金",按30%赔付,详见https://example.com/a,b与** 重点条款 **。'
    cleaned, stats = format_baoyu_cjk_text(raw)
    assert '康乐一生 2026 的“特药金”，按 30% 赔付，详见 https://example.com/a,b 与**重点条款**。' == cleaned
    assert stats['spaces_added'] >= 3
    assert stats['punct_normalized'] >= 2
    assert stats['quotes_converted'] == 1
    assert stats['bold_fixed'] == 1

    # 3) Multi-row comparison table + Markdown footnotes + compliance disclaimer card
    sample_md = """【导语】康乐一生2026与超级玛丽18号怎么选,看清特药金4点限制再决定[^1]。

| 对比维度 | 康乐一生2026 | 超级玛丽18号 |
| --- | --- | --- |
| 癌症特药金 | 化疗放疗30%(9万),免疫靶向50%(15万) | 无专项特药金 |
| 癌症赔付总额 | 主险+专项特药补贴 | 保额200%(60万)现金赔付 |
| 重疾后医疗 | 需看条款约定 | 终身、无疾病限制、门急诊可赔 |
| 参考价格 | 4116元 | 3993元(低123元) |

[^1]: 上述保额测算均以30万基本保额口径整理。

以上为责任简述,具体以保险条款及合同特约为准。
"""
    res = render_mofang_wechat_html(sample_md, theme_id='elegant-navy', baoyu_cjk_format=True)
    assert 'comparison_table' in res['components_used']
    assert 'footnotes_card' in res['components_used']
    assert '<table ' in res['html']
    assert '[1]' in res['html']
    assert '康乐一生 2026' in res['html']
    assert '参考说明与条款注脚' in res['html']
    assert '具体以保险条款及合同特约为准' in res['html']

    # 4) Plain oral copy (without Markdown headings) auto-structures ordinals & trailing disclaimer cleanly
    oral = """康乐一生2026的癌症特药金,有几处限制,看测评时容易漏掉。
先说内容。化疗放疗按30%,免疫靶向按50%。
限制有四点。
第一,只针对癌症特药,其他重疾的用药不在范围内。
第二,比例固定,化疗放疗30%,免疫靶向50%。
第三,可能有药品清单限制,不在目录里的药有可能不赔,要看条款。
第四,是否与主险共享额度,或者有独立上限,也要看条款。
所以它更像癌症用药的专项补贴,不能按全额报销来理解。
以上为责任简述,具体以保险条款及合同特约为准"""
    oral_res = render_mofang_wechat_html(oral, theme_id='elegant-gold', baoyu_cjk_format=True)
    assert 'intro_card' in oral_res['components_used']
    assert 'section_heading' in oral_res['components_used']
    assert 'numbered_list' in oral_res['components_used']
    assert 'blockquote' in oral_res['components_used']
    assert 'footnotes_card' in oral_res['components_used']
    assert '康乐一生 2026 的癌症特药金，有几处限制，看测评时容易漏掉。' in oral_res['html']


def test_mofang_layout_preview_uses_valid_asset_preview_url_and_image_mime(tmp_path):
    """Uploaded draft images must render via /api/assets/{id}/preview with proper image/* MIME."""
    # Minimal valid 1x1 PNG
    png_bytes = (
        b'\x89PNG\r\n\x1a\n'
        b'\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde'
        b'\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0'
        b'\x00\x00\x00\x00IEND\xaeB`\x82'
    )
    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, 'admin', 'admin')
        ip_res = client.post('/api/ips', json={'name': '配图测试IP', 'positioning': '家庭保险科普'})
        assert ip_res.status_code in (200, 201), ip_res.text
        ip_id = ip_res.json()['id']

        draft_res = client.post('/api/drafts', json={
            'ip_id': ip_id,
            'title': '癌症特药金四点核查指南',
            'skill': 'gzh-writer',
            'body': '第一段介绍癌症特药金的基本责任范围。\n\n第二段说明药品清单与赔付比例。\n\n第三段总结家庭选品建议。',
            'fact_status': 'none',
        })
        assert draft_res.status_code in (200, 201), draft_res.text
        draft_id = draft_res.json()['id']

        app_res = client.post(f'/api/drafts/{draft_id}/approve', json={'version': 1})
        assert app_res.status_code == 200, app_res.text

        up_res = client.post(
            '/api/assets',
            data={'draft_id': draft_id, 'draft_version': '1', 'asset_type': 'image'},
            files={'file': ('特药配图.png', png_bytes, 'image/png')},
        )
        assert up_res.status_code in (200, 201), up_res.text
        asset_id = up_res.json()['id']

        prev_res = client.post('/api/wechat/layout/preview', json={'draft_id': draft_id})
        assert prev_res.status_code == 200, prev_res.text
        body_html = prev_res.json()['html']
        expected_url = f'/api/assets/{asset_id}/preview'
        assert expected_url in body_html
        assert f'/api/assets/{asset_id}/file' not in body_html
        assert 'image' in prev_res.json()['components_used']

        img_res = client.get(expected_url)
        assert img_res.status_code == 200, img_res.text
        assert img_res.headers['content-type'].startswith('image/png')
        assert img_res.content == png_bytes


def test_wechat_schedule_accepts_layout_options_and_compresses_oversized_images(tmp_path):
    """WeChat schedule creation must accept theme_id/wechat_layout without 422, and oversized body images compress <=950KB."""
    from datetime import datetime, timezone
    import random
    from PIL import Image
    from backend.app.operations.wechat_draft import _prepare_wechat_image

    # 1. Oversized noisy PNG (>1.2 MB) compresses cleanly under WeChat uploadimg 1MB limit
    rng = random.Random(42)
    img = Image.frombytes('RGB', (1600, 900), rng.randbytes(1600 * 900 * 3))
    big_png = tmp_path / '熊掌柜封面.png'
    img.save(big_png, format='PNG')
    assert big_png.stat().st_size > 1_000_000
    fname, data, mime = _prepare_wechat_image(big_png, max_bytes=950_000)
    assert fname.endswith('.jpg')
    assert mime == 'image/jpeg'
    assert data.startswith(b'\xff\xd8\xff')
    assert len(data) <= 950_000

    # 2. POST /api/schedules for 公众号 accepts theme_id & wechat_layout (no 422!)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, 'admin', 'admin')
        ip = client.post('/api/ips', json={'name': '公众号排期测试IP', 'positioning': '保险规划'}).json()
        acc_res = client.post('/api/ops/accounts/wechat', json={
            'nickname': '测试公众号',
            'app_id': 'wx_test_layout_001',
            'app_secret': 'wx_secret_layout_001',
            'certified': False,
            'verify': False,
        })
        assert acc_res.status_code == 200, acc_res.text
        acc = acc_res.json()
        draft = client.post('/api/drafts', json={
            'ip_id': ip['id'],
            'title': '康乐一生2026癌症特药金',
            'skill': 'gzh-writer',
            'body': '导语：核对条款责任。\n\n正文说明给付条件。',
            'fact_status': 'none',
        }).json()
        assert client.post(f"/api/drafts/{draft['id']}/approve", json={'version': 1}).status_code == 200
        assert client.post('/api/wechat/layout/preview', json={
            'draft_id': draft['id'],
            'theme_id': 'focus-red',
            'save_to_draft': True,
        }).status_code == 200

        # Upload a small cover so WeChat schedule passes media check
        tiny_png = (
            b'\x89PNG\r\n\x1a\n'
            b'\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde'
            b'\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0'
            b'\x00\x00\x00\x00IEND\xaeB`\x82'
        )
        assert client.post(
            '/api/assets',
            data={'draft_id': draft['id'], 'draft_version': '1', 'asset_type': 'cover'},
            files={'file': ('cover.png', tiny_png, 'image/png')},
        ).status_code in (200, 201)

        sched = client.post('/api/schedules', json={
            'draft_id': draft['id'],
            'draft_version': 1,
            'platform': '公众号',
            'account_id': acc['id'],
            'mode': 'draft',
            'schedule_mode': 'immediate_draft',
            'schedule_owner': 'server',
            'content_type': 'wechat_draft',
            'planned_at': datetime.now(timezone.utc).isoformat(),
            'platform_options': {
                'need_open_comment': False,
                'theme_id': 'focus-red',
                'wechat_layout': {'theme_id': 'focus-red', 'baoyu_cjk_format': True},
            },
        })
        assert sched.status_code in (200, 201), sched.text

        # Unknown arbitrary option is still rejected with 422
        bad = client.post('/api/schedules', json={
            'draft_id': draft['id'],
            'draft_version': 1,
            'platform': '公众号',
            'account_id': acc['id'],
            'mode': 'draft',
            'schedule_mode': 'immediate_draft',
            'schedule_owner': 'server',
            'content_type': 'wechat_draft',
            'planned_at': datetime.now(timezone.utc).isoformat(),
            'platform_options': {'hacked_param': 'x'},
        })
        assert bad.status_code == 422
