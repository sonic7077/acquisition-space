"""Tests for WeChat dual-mode (news / newspic), block orchestration, auto cover crops, and multi-article bundles."""
from __future__ import annotations

from io import BytesIO
import json
import httpx
from PIL import Image
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.operations.wechat_draft import _compute_wechat_cover_crops, push_official_account_draft
from backend.app.operations.wechat_mofang import extract_tencent_vid, render_mofang_wechat_html


def _login(client: TestClient, username: str, password: str) -> None:
    r = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert r.status_code == 200, r.text


def _make_png(w: int, h: int, color=(30, 110, 170)) -> bytes:
    buf = BytesIO()
    Image.new('RGB', (w, h), color).save(buf, format='PNG')
    return buf.getvalue()


def test_cover_crop_aspect_ratios_and_block_html_rendering():
    # 1. Cover crops match exact 2.35:1 and 1:1 pixel ratios across orientations
    for w, h in ((1600, 900), (800, 800), (900, 1200)):
        c235, c11 = _compute_wechat_cover_crops(_make_png(w, h))
        assert c235 and c11
        x1, y1, x2, y2 = (float(v) for v in c235.split('_'))
        ratio_235 = ((x2 - x1) * w) / ((y2 - y1) * h)
        assert abs(ratio_235 - 2.35) < 0.01
        ax1, ay1, ax2, ay2 = (float(v) for v in c11.split('_'))
        ratio_11 = ((ax2 - ax1) * w) / ((ay2 - ay1) * h)
        assert abs(ratio_11 - 1.0) < 0.01

    # 2. Extract Tencent Video VID cleanly
    assert extract_tencent_vid('https://v.qq.com/x/page/x0044abc123.html') == 'x0044abc123'
    assert extract_tencent_vid('x0044abc123') == 'x0044abc123'
    assert extract_tencent_vid('javascript:alert(1)') == ''

    # 3. Block orchestration renders image, video, mplink (rejects non-mp), and miniprogram cleanly
    blocks = [
        {'type': 'image', 'url': 'https://mmbiz.qpic.cn/demo1.png', 'caption': '图1：条款结构', 'position': 'after_intro'},
        {'type': 'video', 'source': 'tencent', 'vid': 'https://v.qq.com/x/page/z09876543ab.html', 'title': '条款拆解视频', 'position': 'middle'},
        {'type': 'video', 'source': 'asset', 'video_media_id': 'VID_MID_888', 'title': '口播短视频', 'position': 'middle'},
        {'type': 'mplink', 'url': 'https://mp.weixin.qq.com/s/validArticle123', 'title': '往期测评文章', 'position': 'end'},
        {'type': 'mplink', 'url': 'https://evil.example.com/phish', 'title': '应被过滤的外链', 'position': 'end'},
        {
            'type': 'miniprogram', 'app_id': 'wx1234567890ab', 'nickname': '保单助手',
            'path': 'pages/check/index', 'title': '立即保单体检', 'mode': 'card',
            'image_url': 'https://mmbiz.qpic.cn/mp_card.png', 'position': 'end',
        },
    ]
    res = render_mofang_wechat_html(
        '导语：核对责任条款。\n\n## 第一节 核心拆解\n\n正文说明内容。',
        blocks=blocks,
        preview_mode=False,
    )
    html_out = res['html']
    assert 'https://mmbiz.qpic.cn/demo1.png' in html_out
    assert '图1：条款结构' in html_out
    assert 'https://v.qq.com/txp/iframe/player.html?vid=z09876543ab' in html_out
    assert '<mpvideo data-media-id="VID_MID_888"></mpvideo>' in html_out
    assert 'https://mp.weixin.qq.com/s/validArticle123' in html_out
    assert 'evil.example.com' not in html_out
    assert '<mp-miniprogram data-miniprogram-appid="wx1234567890ab"' in html_out
    assert {'image', 'video', 'mplink', 'miniprogram'}.issubset(set(res['components_used']))


def test_wechat_insert_options_newspic_and_multi_article_push(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    sent_payloads: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if 'cgi-bin/stable_token' in u:
            return httpx.Response(200, json={'access_token': 'tok_orch', 'expires_in': 7200})
        if 'cgi-bin/material/add_material' in u:
            if 'type=video' in u:
                return httpx.Response(200, json={'media_id': 'PERM_VID_01'})
            return httpx.Response(200, json={'media_id': 'PERM_IMG_01'})
        if 'cgi-bin/media/uploadimg' in u:
            return httpx.Response(200, json={'url': 'https://mmbiz.qpic.cn/uploaded_body.png'})
        if 'cgi-bin/draft/add' in u:
            sent_payloads.append(json.loads(req.content.decode('utf-8')))
            return httpx.Response(200, json={'media_id': 'DRAFT_ORCH_99'})
        return httpx.Response(200, json={'errcode': 0})

    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr('backend.app.operations.wechat_draft.httpx.Client', mock_client)

    # 1. Direct push_official_account_draft test for `newspic` (Little Green Book)
    p1 = tmp_path / 'slide1.png'
    p2 = tmp_path / 'slide2.png'
    p1.write_bytes(_make_png(900, 1200))
    p2.write_bytes(_make_png(900, 1200, (120, 40, 80)))
    res_pic = push_official_account_draft(
        app_id='wx_demo', app_secret='sec_demo', title='小绿书测评合集', body='纯文本配文说明。',
        cover_path=p1, body_image_paths=[p2], need_open_comment=1, only_fans_can_comment=1, article_type='newspic',
    )
    assert res_pic.ok is True
    art_pic = sent_payloads[-1]['articles'][0]
    assert art_pic['article_type'] == 'newspic'
    assert len(art_pic['image_info']['image_list']) == 2
    assert art_pic['only_fans_can_comment'] == 1

    # 2. Direct push_official_account_draft test for `news` with blocks + auto crops + multi-article bundle
    vid_path = tmp_path / 'demo.mp4'
    vid_path.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'0' * 64)
    res_news = push_official_account_draft(
        app_id='wx_demo', app_secret='sec_demo', title='主头条文章', body='导语：主文章。\n\n正文内容。',
        cover_path=p1,
        layout_config={
            'theme_id': 'elegant-gold',
            'blocks': [
                {'type': 'image', 'asset_id': 'a_img', 'caption': '图注', 'position': 'after_intro'},
                {'type': 'video', 'source': 'asset', 'asset_id': 'a_vid', 'title': '口播视频', 'position': 'end'},
            ],
        },
        blocks_assets={'a_img': p2, 'a_vid': vid_path},
        extra_articles=[{'title': '配套次条文章', 'body': '次条正文内容。', 'cover_path': p2}],
    )
    assert res_news.ok is True
    arts = sent_payloads[-1]['articles']
    assert len(arts) == 2
    assert arts[0]['pic_crop_235_1'] and arts[0]['pic_crop_1_1']
    assert '<mpvideo data-media-id="PERM_VID_01"></mpvideo>' in arts[0]['content']
    assert 'https://mmbiz.qpic.cn/uploaded_body.png' in arts[0]['content']
    assert arts[1]['title'] == '配套次条文章'

    # 3. API endpoints: insert-options + layout/preview persist blocks & article_type
    with TestClient(app) as client:
        _login(client, 'admin', 'admin')
        ip = client.post('/api/ips', json={'name': '编排测试IP', 'positioning': '保险规划'}).json()
        assert client.post('/api/my/wechat-settings/items', json={
            'nickname': '我的测试号', 'app_id': 'wx8888777766665555', 'app_secret': 'sec',
            'miniprograms': [{'app_id': 'wxmp11223344', 'nickname': '保单计算器', 'default_path': 'pages/calc/index'}],
        }).status_code == 201
        draft = client.post('/api/drafts', json={
            'ip_id': ip['id'], 'title': '编排演示稿', 'skill': 'gzh-writer',
            'body': '导语段落说明核心条款边界。\n\n一、核心拆解\n\n详细说明家庭配置步骤。', 'fact_status': 'none',
        }).json()
        assert client.post(f"/api/drafts/{draft['id']}/approve", json={'version': 1}).status_code == 200
        up = client.post(
            '/api/assets',
            data={'draft_id': draft['id'], 'draft_version': '1', 'asset_type': 'image'},
            files={'file': ('配图A.png', _make_png(600, 400), 'image/png')},
        ).json()

        opts = client.get('/api/wechat/layout/insert-options', params={'draft_id': draft['id']}).json()
        assert len(opts['images']) == 1
        assert opts['miniprograms'][0]['app_id'] == 'wxmp11223344'

        prev = client.post('/api/wechat/layout/preview', json={
            'draft_id': draft['id'],
            'article_type': 'news',
            'blocks': [
                {'type': 'image', 'asset_id': up['id'], 'caption': '自定义图注', 'position': 'after_intro'},
                {'type': 'miniprogram', 'app_id': 'wxmp11223344', 'nickname': '保单计算器', 'path': 'pages/calc/index', 'title': '测一测', 'mode': 'text', 'position': 'end'},
            ],
            'save_to_draft': True,
        })
        assert prev.status_code == 200, prev.text
        pdata = prev.json()
        assert pdata['saved'] is True
        assert f"/api/assets/{up['id']}/preview" in pdata['html']
        assert '保单计算器' in pdata['html']
        assert len(pdata['blocks']) == 2

        # 4. tietu-writer with saved wechat_layout (or cover-only asset) immediately reports media_status='complete' & includes wechat_layout
        tietu = client.post('/api/drafts', json={
            'ip_id': ip['id'], 'title': '图文贴排版演示', 'skill': 'tietu-writer',
            'body': '第一条核心要点。\n\n第二条核对动作。', 'fact_status': 'none',
        }).json()
        assert client.post(f"/api/drafts/{tietu['id']}/approve", json={'version': 1}).status_code == 200
        pending_before = {d['id']: d for d in client.get('/api/assets/pending-content').json()}
        assert pending_before[tietu['id']]['media_status'] is None

        save_tt = client.post('/api/wechat/layout/preview', json={
            'draft_id': tietu['id'], 'article_type': 'news', 'save_to_draft': True,
        })
        assert save_tt.status_code == 200
        pending_after = {d['id']: d for d in client.get('/api/assets/pending-content').json()}
        assert pending_after[tietu['id']]['media_status'] == 'complete'
        assert pending_after[tietu['id']]['wechat_layout']['article_type'] == 'news'

        # Cover-only tietu-writer falls back into schedule_images / content-options
        cov_up = client.post(
            '/api/assets',
            data={'draft_id': tietu['id'], 'draft_version': '1', 'media_role': 'cover'},
            files={'file': ('AI封面-3x4.png', _make_png(600, 800), 'image/png')},
        )
        assert cov_up.status_code in (200, 201), cov_up.text
        c_opts = client.get('/api/schedules/content-options', params={'draft_id': tietu['id']}).json()
        assert c_opts['cover'] == 'AI封面-3x4.png'
        assert 'AI封面-3x4.png' in c_opts['images']


def test_wechat_md2wechat_cards_inspect_and_title_suggest(tmp_path, monkeypatch):
    """Verify curated 6 themes, 5 md2wechat-inspired native cards, inspect readiness, and 3-level title suggest/apply."""
    from backend.app.operations.wechat_draft import push_official_account_draft
    from backend.app.operations.wechat_mofang import render_mofang_wechat_html

    # 1. Render all 5 structural/interactive cards cleanly
    img1 = tmp_path / 'slide1.png'
    img2 = tmp_path / 'slide2.png'
    img1.write_bytes(_make_png(800, 600))
    img2.write_bytes(_make_png(800, 600))

    card_blocks = [
        {'type': 'myth_fact', 'title': '投保误区对照', 'myth': '买了就能全报', 'fact': '须核对目录与比例', 'position': 'after_intro'},
        {'type': 'verdict', 'badge': '一句话结论', 'conclusion': '优先核对特药目录', 'detail': '再看续保条款', 'position': 'middle'},
        {'type': 'checklist', 'title': '投保前 3 步', 'items': ['查目录', '看比例', '核对等待期'], 'position': 'middle'},
        {'type': 'faq', 'title': '高频问答', 'qa_items': [{'q': '能报非癌症吗？', 'a': '仅针对合同约定癌症特药'}], 'position': 'end'},
        {'type': 'swipe_gallery', 'title': '保障横滑对比', 'asset_ids': ['g1', 'g2'], 'urls': ['/api/assets/g1/preview', '/api/assets/g2/preview'], 'position': 'end'},
    ]
    res = render_mofang_wechat_html('导语内容。\n\n一、核心说明\n\n正文。', blocks=card_blocks, preview_mode=True)
    assert '常见误区' in res['html'] and '真实口径' in res['html']
    assert '一句话结论' in res['html'] and '优先核对特药目录' in res['html']
    assert '投保前 3 步' in res['html'] and '查目录' in res['html']
    assert '能报非癌症吗？' in res['html']
    assert '左右滑动 2 张' in res['html']

    # 2. Push swipe_gallery via official API -> uploads both images via uploadimg
    sent_payloads: list[dict] = []
    upload_idx = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal upload_idx
        u = str(req.url)
        if 'cgi-bin/stable_token' in u:
            return httpx.Response(200, json={'access_token': 'tok_swipe', 'expires_in': 7200})
        if 'cgi-bin/media/uploadimg' in u:
            upload_idx += 1
            return httpx.Response(200, json={'url': f'https://mmbiz.qpic.cn/swipe_{upload_idx}.png'})
        if 'cgi-bin/material/add_material' in u:
            return httpx.Response(200, json={'media_id': 'COV_SWIPE_1'})
        if 'cgi-bin/draft/add' in u:
            sent_payloads.append(json.loads(req.content.decode('utf-8')))
            return httpx.Response(200, json={'media_id': 'DRAFT_SWIPE_1'})
        return httpx.Response(200, json={'errcode': 0})

    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr('backend.app.operations.wechat_draft.httpx.Client', mock_client)
    push_res = push_official_account_draft(
        app_id='wx_swipe_test',
        app_secret='sec_swipe',
        title='横滑图集实测',
        body='导语说明。\n\n正文结束。',
        cover_path=img1,
        layout_config={'theme_id': 'elegant-gold', 'blocks': card_blocks},
        blocks_assets={'g1': img1, 'g2': img2},
    )
    assert push_res.ok is True
    pushed_html = sent_payloads[-1]['articles'][0]['content']
    assert 'https://mmbiz.qpic.cn/swipe_1.png' in pushed_html
    assert 'https://mmbiz.qpic.cn/swipe_2.png' in pushed_html

    # 3. API endpoints: curated_ids, inspect readiness, 3-level title-suggest & apply-title preserving approval
    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, 'admin', 'admin')
        themes_res = client.get('/api/wechat/layout/themes').json()
        assert len(themes_res['curated_ids']) == 6

        ip = client.post('/api/ips', json={'name': '重构测试IP', 'positioning': '保险规划'}).json()
        draft = client.post('/api/drafts', json={
            'ip_id': ip['id'], 'title': '康乐一生癌症特药金四项限制', 'skill': 'gzh-writer',
            'body': '先看外部参考 https://example.com/demo 再核对 30% 和 50% 的比例限制。',
            'fact_status': 'none',
        }).json()
        assert client.post(f"/api/drafts/{draft['id']}/approve", json={'version': 1}).status_code == 200

        insp = client.get('/api/wechat/layout/inspect', params={'draft_id': draft['id']}).json()
        warn_ids = {w['id'] for w in insp['warnings']}
        assert 'cover' in warn_ids
        assert 'external_links' in warn_ids

        # Title suggest across hook levels 1, 2, 3 (rule fallback works cleanly without LLM)
        for lv in (1, 2, 3):
            ts = client.post('/api/wechat/layout/title-suggest', json={'draft_id': draft['id'], 'hook_level': lv})
            assert ts.status_code == 200, ts.text
            tdata = ts.json()
            assert tdata['hook_level'] == lv
            assert len(tdata['candidates']) == 4

        # Apply title keeps approval intact on approved draft
        chosen = ts.json()['candidates'][0]['title']
        ap = client.post('/api/wechat/layout/apply-title', json={'draft_id': draft['id'], 'title': chosen})
        assert ap.status_code == 200, ap.text
        updated = client.get(f"/api/drafts/{draft['id']}").json()
        assert updated['title'] == chosen
        assert updated['approved_version'] == updated['version']


def test_wechat_draft_auto_generates_theme_cover_and_falls_back_to_block_image(tmp_path, monkeypatch):
    """Prevent errcode=40007 invalid media_id when primary or secondary WeChat news articles lack a cover."""
    from io import BytesIO
    from PIL import Image
    from backend.app.operations.wechat_draft import _format_wx_error, _render_default_wechat_cover

    # 1. Verify default cover PNG rendering matches 900x383 (2.35:1)
    fname, raw_png, mime = _render_default_wechat_cover(
        '给爸妈买医疗险，先分别查清两人的医保情况',
        layout_config={
            'theme_name': '薄荷清新',
            'custom_palette': {'primary': '#1A7A5A', 'accent': '#2BAE85', 'bg_outer': '#D4ECE3'},
        },
        author='森系奶爸',
    )
    assert fname == 'default-cover.png' and mime == 'image/png' and len(raw_png) > 1000
    with Image.open(BytesIO(raw_png)) as im:
        assert im.size == (900, 383)

    # 2. Verify friendly Chinese error hint for errcode=40007
    msg, _ = _format_wx_error('推送公众号草稿箱失败', {'errcode': 40007, 'errmsg': 'invalid media_id'}, ())
    assert '40007' in msg and '封面' in msg

    # 3. Text-only primary + secondary with cover + secondary with block image only -> all get valid thumb_media_id
    blk_img = tmp_path / 'block_only.png'
    Image.new('RGB', (900, 600), (60, 120, 180)).save(blk_img, format='PNG')
    uploaded_materials = []
    draft_payloads = []

    def handler(req: httpx.Request):
        u = str(req.url)
        if 'cgi-bin/stable_token' in u:
            return httpx.Response(200, json={'access_token': 'TOK_AUTO_COV'})
        if 'cgi-bin/material/add_material' in u:
            uploaded_materials.append(req.content)
            return httpx.Response(200, json={'media_id': f'PERM_COVER_{len(uploaded_materials)}'})
        if 'cgi-bin/media/uploadimg' in u:
            return httpx.Response(200, json={'url': 'https://mmbiz.qpic.cn/blk_img.png'})
        if 'cgi-bin/draft/add' in u:
            payload = json.loads(req.content.decode('utf-8'))
            draft_payloads.append(payload)
            # Simulate real WeChat validation: reject with 40007 if any news article lacks thumb_media_id!
            for art in payload['articles']:
                if not art.get('thumb_media_id'):
                    return httpx.Response(200, json={'errcode': 40007, 'errmsg': 'invalid media_id'})
            return httpx.Response(200, json={'media_id': 'DRAFT_AUTO_COV_OK'})
        return httpx.Response(404)

    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr('backend.app.operations.wechat_draft.httpx.Client', mock_client)
    res = push_official_account_draft(
        app_id='wx_auto_cov',
        app_secret='sec_auto_cov',
        title='给爸妈买医疗险，先分别查清两人的医保情况',
        body='纯文本正文内容，没有预先上传封面图。',
        cover_path=None,
        layout_config={'theme_name': '薄荷清新', 'custom_palette': {'primary': '#1A7A5A'}},
        extra_articles=[
            {
                'title': '次条仅有版块内配图',
                'body': '正文内容。',
                'cover_path': None,
                'layout_config': {'blocks': [{'type': 'image', 'asset_id': 'a1'}]},
                'blocks_assets': {'a1': blk_img},
            },
            {
                'title': '次条纯文本无图',
                'body': '另一条纯文本正文。',
                'cover_path': None,
            },
        ],
        auto_default_cover=True,
    )
    assert res.ok is True, res.error_message
    assert res.media_id == 'DRAFT_AUTO_COV_OK'
    # Primary (auto) + extra #1 (block image fallback, NOT auto) + extra #2 (auto) => 2 auto covers, 3 total covers!
    assert res.auto_cover_count == 2
    assert len(uploaded_materials) == 3
    arts = draft_payloads[-1]['articles']
    assert [a['thumb_media_id'] for a in arts] == ['PERM_COVER_1', 'PERM_COVER_2', 'PERM_COVER_3']
    assert all(a.get('pic_crop_235_1') and a.get('pic_crop_1_1') for a in arts)

