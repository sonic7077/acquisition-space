"""Tests for multi-image OCR on Xiaohongshu carousel notes and auto-OCR writer integration."""
import io
import json
import re

import httpx
from PIL import Image

from backend.app import worker
from backend.tests.test_writer_profiles import env


def _make_png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (64, 64), color).save(buf, format='PNG')
    return buf.getvalue()


def _extract_slide_index(req_json: dict) -> int:
    for msg in req_json.get('messages') or []:
        content = msg.get('content')
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get('type') == 'text':
                    m = re.search(r'第\s*(\d+)\s*/\s*\d+\s*张', str(part.get('text') or ''))
                    if m:
                        return int(m.group(1))
    return 0


def test_xhs_multi_image_ocr_ordering_partial_failure_and_cache(env):
    app, client, ip, _ = env
    assert client.put('/api/settings', json={
        'collection': {'enabled': True, 'base_url': 'https://api.tikhub.io', 'api_key': 'th-test-key'},
        'vision': {'enabled': True, 'base_url': 'https://api.apikey.fan/v1', 'model': 'deepseek-flash', 'api_key': 'sk-vis'},
    }).is_success

    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '一家三口健康风险不同，医疗险这样配才对',
        'body': '一家三口生病特点大不同，保障重点千万别配错！',
        'platform': '小红书',
        'platform_id': '67f8a123000000001e00abcd',
        'content_type': 'normal',
        'cover': 'https://sns-img-bd.xhscdn.com/cover-only.jpg',
        'status': 'pending_rewrite',
    }).json()

    slide_urls = [
        'https://sns-img-bd.xhscdn.com/slide-1.png',
        'https://sns-img-bd.xhscdn.com/slide-2.png',
        'https://sns-img-bd.xhscdn.com/slide-3.png',
        'https://sns-img-bd.xhscdn.com/slide-4-broken.png',
    ]
    png_1 = _make_png_bytes((220, 40, 40))
    png_2 = _make_png_bytes((40, 160, 40))
    png_3 = _make_png_bytes((40, 80, 220))

    vision_calls: list[dict] = []
    tikhub_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if 'api.tikhub.io' in url:
            tikhub_calls.append(url)
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'data': [{
                        'note_list': [{
                            'id': '67f8a123000000001e00abcd',
                            'type': 'normal',
                            'title': '一家三口健康风险不同，医疗险这样配才对',
                            'desc': '一家三口生病特点大不同，保障重点千万别配错！',
                            'images_list': [{'url': u} for u in slide_urls],
                        }],
                    }],
                },
            }, request=request)
        if url == slide_urls[0]:
            return httpx.Response(200, content=png_1, headers={'content-type': 'image/png'}, request=request)
        if url == slide_urls[1]:
            return httpx.Response(200, content=png_2, headers={'content-type': 'image/png'}, request=request)
        if url == slide_urls[2]:
            return httpx.Response(200, content=png_3, headers={'content-type': 'image/png'}, request=request)
        if url == slide_urls[3]:
            return httpx.Response(404, content=b'not found', request=request)
        if '/chat/completions' in url:
            body = json.loads(request.content.decode('utf-8'))
            vision_calls.append(body)
            idx = _extract_slide_index(body)
            if idx == 1:
                txt = '封面大字：一家三口医疗险别乱配！先保挣钱的，再配孩子的。'
            elif idx == 2:
                txt = '对比清单：\n- 大人：保大病住院，优先保证续保20年\n- 孩子：兼顾门诊+小额住院，0免赔优先'
            elif idx == 3:
                txt = '[无正文文字]'
            else:
                txt = ''
            return httpx.Response(200, json={
                'choices': [{'finish_reason': 'stop', 'message': {'content': txt}}],
            }, request=request)
        return httpx.Response(404, request=request)

    app.state.integration_transport = httpx.MockTransport(handler)

    # First OCR call: fetches full 4-slide list from TikHub, OCRs slides 1-3, isolates slide 4 404
    res = client.post(f"/api/materials/{mat['id']}/ocr-images", json={'force': False})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data['ok'] is True
    assert data['cached'] is False
    assert data['ocr_status'] == 'completed'
    assert data['ocr_image_count'] == 4
    assert data['ocr_success_count'] == 2
    assert len(data['images']) == 4
    assert len(tikhub_calls) >= 1
    assert len(vision_calls) == 3
    # Verify thinking disabled on DeepSeek vision calls
    assert all(req.get('thinking') == {'type': 'disabled'} for req in vision_calls)

    # Strict page ordering preserved even with concurrent workers
    ocr_text = data['ocr_text']
    pos_1 = ocr_text.find('【图 1（封面）】')
    pos_2 = ocr_text.find('【图 2】')
    assert pos_1 != -1 and pos_2 != -1 and pos_1 < pos_2
    assert '封面大字：一家三口医疗险别乱配' in ocr_text
    assert '优先保证续保20年' in ocr_text
    assert '【图 3】' not in ocr_text  # pure photo filtered out
    assert '【图 4】' not in ocr_text  # failed slide isolated

    pages = {pg['index']: pg for pg in data['ocr_pages']}
    assert pages[1]['status'] == 'ok'
    assert pages[2]['status'] == 'ok'
    assert pages[3]['status'] == 'empty'
    assert pages[4]['status'] == 'failed'

    # Second call without force -> instant cache hit with ZERO extra Vision API calls
    res_cached = client.post(f"/api/materials/{mat['id']}/ocr-images", json={'force': False})
    assert res_cached.status_code == 200
    assert res_cached.json()['cached'] is True
    assert len(vision_calls) == 3

    # Source preview exposes persisted OCR fields & combined reference text
    prev = client.get(f"/api/materials/{mat['id']}/source-preview")
    assert prev.status_code == 200
    pdata = prev.json()
    assert pdata['is_image_note'] is True
    assert pdata['vision_ready'] is True
    assert pdata['ocr_status'] == 'completed'
    assert pdata['ocr_image_count'] == 4
    assert pdata['ocr_success_count'] == 2
    assert '【笔记文字简介】' in pdata['combined_text']
    assert '【图 1（封面）】' in pdata['combined_text']


def test_xhs_ocr_auto_refreshes_expired_cdn_urls(env):
    app, client, ip, _ = env
    assert client.put('/api/settings', json={
        'collection': {'enabled': True, 'base_url': 'https://api.tikhub.io', 'api_key': 'th-test-key'},
        'vision': {'enabled': True, 'base_url': 'https://api.apikey.fan/v1', 'model': 'deepseek-flash', 'api_key': 'sk-vis'},
    }).is_success

    expired_urls = [
        'https://sns-img-bd.xhscdn.com/expired-1.png?t=1000',
        'https://sns-img-bd.xhscdn.com/expired-2.png?t=1000',
    ]
    fresh_urls = [
        'https://sns-img-bd.xhscdn.com/fresh-1.png?t=9999',
        'https://sns-img-bd.xhscdn.com/fresh-2.png?t=9999',
    ]
    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '少儿医疗险避坑清单',
        'body': '给娃买医疗险看这2页图',
        'platform': '小红书',
        'platform_id': '67f8a123000000001e009999',
        'content_type': 'normal',
        'images': expired_urls,
        'status': 'pending_rewrite',
    }).json()

    png_bytes = _make_png_bytes((20, 120, 200))
    refresh_hits = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal refresh_hits
        url = str(request.url)
        if 'expired-' in url:
            return httpx.Response(403, content=b'expired', request=request)
        if 'api.tikhub.io' in url:
            refresh_hits += 1
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'data': [{
                        'note_list': [{
                            'id': '67f8a123000000001e009999',
                            'type': 'normal',
                            'title': '少儿医疗险避坑清单',
                            'desc': '给娃买医疗险看这2页图',
                            'images_list': [{'url': u} for u in fresh_urls],
                        }],
                    }],
                },
            }, request=request)
        if 'fresh-' in url:
            return httpx.Response(200, content=png_bytes, headers={'content-type': 'image/png'}, request=request)
        if '/chat/completions' in url:
            idx = _extract_slide_index(json.loads(request.content.decode('utf-8')))
            return httpx.Response(200, json={
                'choices': [{'finish_reason': 'stop', 'message': {'content': f'第{idx}页新鲜图核心文案：外购药写进合同。'}}],
            }, request=request)
        return httpx.Response(404, request=request)

    app.state.integration_transport = httpx.MockTransport(handler)
    res = client.post(f"/api/materials/{mat['id']}/ocr-images", json={'force': False})
    assert res.status_code == 200, res.text
    out = res.json()
    assert refresh_hits == 1
    assert out['ocr_status'] == 'completed'
    assert out['ocr_success_count'] == 2
    assert '第1页新鲜图核心文案' in out['ocr_text']
    assert '第2页新鲜图核心文案' in out['ocr_text']


def test_writer_job_auto_runs_xhs_multi_image_ocr_and_caches_result(env, monkeypatch):
    app, client, ip, _ = env
    app.state.enable_llm_routing = False
    assert client.put('/api/settings', json={
        'copywriting': {'enabled': True, 'base_url': 'https://api.apikey.fan/v1', 'model': 'deepseek-flash', 'api_key': 'sk-wr'},
        'vision': {'enabled': True, 'base_url': 'https://api.apikey.fan/v1', 'model': 'deepseek-flash', 'api_key': 'sk-vis'},
    }).is_success

    slide_urls = [
        'https://sns-img-bd.xhscdn.com/auto-1.png',
        'https://sns-img-bd.xhscdn.com/auto-2.png',
        'https://sns-img-bd.xhscdn.com/auto-3.png',
    ]
    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '一家三口健康风险不同，医疗险这样配才对',
        'body': '一家三口生病特点大不同，看看图里的配置表！',
        'platform': '小红书',
        'platform_id': '67f8a123000000001e007777',
        'content_type': 'normal',
        'images': slide_urls,
        'status': 'pending_rewrite',
    }).json()

    png_bytes = _make_png_bytes((90, 90, 200))
    vision_count = 0
    writer_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal vision_count
        url = str(request.url)
        if url in slide_urls:
            return httpx.Response(200, content=png_bytes, headers={'content-type': 'image/png'}, request=request)
        if '/chat/completions' in url:
            body = json.loads(request.content.decode('utf-8'))
            msgs = body.get('messages') or []
            is_vision = any(
                isinstance(m.get('content'), list)
                and any(isinstance(p, dict) and p.get('type') == 'image_url' for p in m['content'])
                for m in msgs
            )
            if is_vision:
                vision_count += 1
                idx = _extract_slide_index(body)
                slide_texts = {
                    1: '配图1标题：30岁夫妻+3岁娃，年度医疗险配置预算2680元',
                    2: '配图2要点：父母重点看外购药与质子重离子，免赔额1万可接受',
                    3: '配图3要点：幼儿肺炎住院频发，小额医疗0免赔补齐1万内缺口',
                }
                return httpx.Response(200, json={
                    'choices': [{'finish_reason': 'stop', 'message': {'content': slide_texts[idx]}}],
                }, request=request)
            full_prompt = '\n'.join(str(m.get('content') or '') for m in msgs)
            writer_prompts.append(full_prompt)
            return httpx.Response(200, json={
                'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
                    'title': '一家三口医疗险这样配，少花冤枉钱',
                    'cover': '一家三口医疗险预算表',
                    'body': '大人重点保大病住院和外购药，孩子补齐一万以内的小额住院缺口。',
                    'publish_copy': '一家三口医疗险怎么配看这篇就够了 #家庭医疗险 #少儿医疗险',
                    'tags': ['#家庭医疗险', '#少儿医疗险'],
                    'comment_insights': '高频咨询免赔额与外购药。',
                    'fact_check': '保费及免赔额以具体条款为准。',
                    'extras': '',
                }, ensure_ascii=False)}}],
            }, request=request)
        return httpx.Response(404, request=request)

    mock_transport = httpx.MockTransport(handler)
    app.state.integration_transport = mock_transport
    orig_client = worker.httpx.Client
    monkeypatch.setattr(
        worker.httpx,
        'Client',
        lambda *a, **kw: orig_client(*a, **{**kw, 'transport': mock_transport}),
    )

    # Submit writer job passing caption body (same as PendingMaterials inline click) -> auto-OCR runs in worker!
    gen1 = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': mat['body'],
        'request_id': 'req-xhs-auto-ocr-1',
    })
    assert gen1.status_code == 200, gen1.text
    assert worker.run_once(app) is True

    job1 = client.get('/api/jobs/' + gen1.json()['id']).json()
    assert job1['status'] == 'completed' and job1.get('draft_id')
    assert vision_count == 3
    assert len(writer_prompts) == 1
    assert '30岁夫妻+3岁娃，年度医疗险配置预算2680元' in writer_prompts[0]
    assert '幼儿肺炎住院频发，小额医疗0免赔补齐1万内缺口' in writer_prompts[0]
    latest_job = client.get(f"/api/materials/{mat['id']}/writing/latest-job").json()
    assert '【图 1（封面）】' in (latest_job.get('recent_job') or {}).get('reference_preview', '')

    # Material now has cached OCR text; a second writer run reuses cache with ZERO extra Vision API calls!
    gen2 = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': '',
        'request_id': 'req-xhs-auto-ocr-2',
    })
    assert gen2.status_code == 200, gen2.text
    assert worker.run_once(app) is True
    job2 = client.get('/api/jobs/' + gen2.json()['id']).json()
    assert job2['status'] == 'completed'
    assert vision_count == 3  # no duplicate Vision calls!
    assert len(writer_prompts) == 2
    assert '30岁夫妻+3岁娃，年度医疗险配置预算2680元' in writer_prompts[1]


def test_xhs_source_preview_auto_hydrates_single_cover_nested_web_v3_and_upsert_preserves_images(env):
    """Verify:
    1. Opening `/source-preview` on a 1-cover searched XHS note auto-hydrates full carousel via fallback `web_v3/fetch_note_detail`;
    2. Nested `items[0].note_card.image_list` with `url_multi_level` & list-shaped `data` unwrap cleanly without losing `xsec_token`;
    3. Re-upserting the same note from search with only 1 cover NEVER overwrites the hydrated 4-image carousel;
    4. Truly single-image notes return a clear `原帖仅含 1 张配图` confirmation message.
    """
    from backend.app.db import Record
    from backend.app.integrations.collection import upsert

    app, client, ip, _ = env
    assert client.put('/api/settings', json={
        'collection': {'enabled': True, 'base_url': 'https://api.tikhub.io', 'api_key': 'th-multi-key'},
    }).is_success

    # Seed a searched XHS material that currently only has 1 cover image stored in `images`
    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '卖保险客户从哪里来？6个经典方法',
        'body': '保险拓客方式有很多，重在实践。',
        'platform': '小红书',
        'platform_id': '67f9b234000000001e009999',
        'content_type': 'normal',
        'cover': 'https://sns-img-bd.xhscdn.com/cover-1.webp',
        'images': ['https://sns-img-bd.xhscdn.com/cover-1.webp'],
        'status': 'pending_rewrite',
    }).json()

    # Seed a truly 1-image XHS note to verify honest confirmation message
    mat_single = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '单图长文笔记',
        'body': '正文很长但原帖只有一张封面图。',
        'platform': '小红书',
        'platform_id': '67f9b234000000001e008888',
        'content_type': 'normal',
        'cover': 'https://sns-img-bd.xhscdn.com/only-one.webp',
        'images': ['https://sns-img-bd.xhscdn.com/only-one.webp'],
        'status': 'pending_rewrite',
    }).json()

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        # Note 1: app_v2/get_image_note_detail returns ONLY 1 cover (should NOT stop early!),
        # then web_v3/fetch_note_detail returns nested items[0].note_card.image_list (4 images + xsec_token)
        if '67f9b234000000001e009999' in url:
            if 'get_image_note_detail' in url:
                return httpx.Response(200, json={
                    'code': 200,
                    'data': [{
                        'note_list': [{
                            'id': '67f9b234000000001e009999',
                            'type': 'normal',
                            'title': '卖保险客户从哪里来？6个经典方法',
                            'desc': '保险拓客方式有很多，重在实践。',
                            'cover': {'url_default': 'https://sns-img-bd.xhscdn.com/cover-1.webp'},
                        }],
                    }],
                }, request=request)
            if 'web_v3/fetch_note_detail' in url:
                return httpx.Response(200, json={
                    'code': 200,
                    'data': {
                        'items': [{
                            'id': '67f9b234000000001e009999',
                            'xsec_token': 'ABc_xsec_token_v3',
                            'note_card': {
                                'note_id': '67f9b234000000001e009999',
                                'title': '卖保险客户从哪里来？6个经典方法',
                                'desc': '保险拓客方式有很多，重在实践，详见 4 张图完整拆解。',
                                'type': 'normal',
                                'image_list': [
                                    {'url_default': 'https://sns-img-bd.xhscdn.com/slide-1.webp'},
                                    {'url_multi_level': {'high': 'https://sns-img-bd.xhscdn.com/slide-2.webp'}},
                                    {'info_list': [{'url': 'https://sns-img-bd.xhscdn.com/slide-3.webp'}]},
                                    {'url_size_large': 'https://sns-img-bd.xhscdn.com/slide-4.webp'},
                                ],
                            },
                        }],
                    },
                }, request=request)
        # Note 2: both endpoints confirm only 1 image
        if '67f9b234000000001e008888' in url:
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'note_id': '67f9b234000000001e008888',
                    'title': '单图长文笔记',
                    'desc': '正文很长但原帖只有一张封面图。',
                    'type': 'normal',
                    'image_list': [{'url': 'https://sns-img-bd.xhscdn.com/only-one.webp'}],
                },
            }, request=request)
        return httpx.Response(404, request=request)

    app.state.integration_transport = httpx.MockTransport(handler)

    # 1. Opening `/source-preview` (without refresh=true!) automatically hydrates 4 slides via fallback web_v3!
    res = client.get(f"/api/materials/{mat['id']}/source-preview")
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body['images']) == 4
    assert body['refreshed'] is True
    assert body['has_xsec_token'] is True
    assert 'xsec_token=ABc_xsec_token_v3' in body['source']
    assert any('get_image_note_detail' in u for u in calls)
    assert any('web_v3/fetch_note_detail' in u for u in calls)

    # 2. Verify collection.upsert() re-search with 1 cover does NOT overwrite the 4 hydrated slides
    with app.state.Session() as db:
        row = db.get(Record, mat['id'])
        assert row is not None and len(row.payload.get('images') or []) == 4
        # Create an upsert-keyed row, hydrate 4 images on it, then upsert 1-image search result
        u_row = upsert(db, 'materials', ip['id'], row.owner_id, '67f9b234000000001e009999', {
            'platform': '小红书',
            'platform_id': '67f9b234000000001e009999',
            'title': '卖保险客户从哪里来？6个经典方法',
            'images': [
                'https://sns-img-bd.xhscdn.com/slide-1.webp',
                'https://sns-img-bd.xhscdn.com/slide-2.webp',
                'https://sns-img-bd.xhscdn.com/slide-3.webp',
                'https://sns-img-bd.xhscdn.com/slide-4.webp',
            ],
            'ocr_text': '缓存OCR文本',
            '_xhs_detail_fetched': True,
        })
        db.commit()
        u_row_after = upsert(db, 'materials', ip['id'], row.owner_id, '67f9b234000000001e009999', {
            'platform': '小红书',
            'platform_id': '67f9b234000000001e009999',
            'title': '卖保险客户从哪里来？6个经典方法',
            'cover': 'https://sns-img-bd.xhscdn.com/cover-1.webp',
            'images': ['https://sns-img-bd.xhscdn.com/cover-1.webp'],
        })
        db.commit()
        assert len(u_row_after.payload['images']) == 4
        assert u_row_after.payload['ocr_text'] == '缓存OCR文本'

    # 3. Truly single-image note gives explicit confirmation message on refresh
    res_s = client.get(f"/api/materials/{mat_single['id']}/source-preview?refresh=true")
    assert res_s.status_code == 200, res_s.text
    s_body = res_s.json()
    assert len(s_body['images']) == 1
    assert '原帖仅含 1 张配图' in s_body['refresh_note']

