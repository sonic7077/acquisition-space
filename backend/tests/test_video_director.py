"""Tests for resilient streaming & proxy/retry handling in AI video director."""
import json

import httpx

from backend.app import net_proxy, video_director
from backend.tests.test_writer_profiles import env


def test_director_llm_retries_transient_502_and_proxy_error_with_streaming(env, monkeypatch):
    app, client, _, _ = env
    assert client.put('/api/settings', json={'model': {
        'enabled': True,
        'base_url': 'https://api.apikey.fan/v1',
        'model': 'deepseek-flash',
        'api_key': 'sk-dir',
    }}).is_success

    monkeypatch.setattr(net_proxy, 'system_proxy_url', lambda _url='': 'http://127.0.0.1:1082')
    used_proxies: list[str | None] = []
    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        seen_payloads.append(body)
        attempt = len(seen_payloads)
        if attempt == 1:
            raise httpx.ProxyError('503 Service Unavailable', request=request)
        if attempt == 2:
            return httpx.Response(502, text='Bad Gateway', request=request)
        return httpx.Response(200, json={
            'choices': [{
                'finish_reason': 'stop',
                'message': {
                    'content': json.dumps({
                        'chapters': [{'title': '先保核心缺口', 'start': 0.0}],
                        'recap_points': [{'title': '先配大病住院', 'text': '先把高额住院缺口补齐'}],
                        'beats': [{
                            'start': 0.0,
                            'end': 6.0,
                            'layout': 'hero',
                            'headline': '给爸妈买险，先算住院缺口',
                            'subline': '先把百万医疗和防癌医疗理清楚',
                            'keywords': ['住院缺口'],
                            'cue': '住院缺口',
                            'motif': 'shield',
                            'stamp': '核心',
                            'scene_bg': 'study',
                            'text': '给爸妈买保险先看住院缺口。',
                        }],
                    }, ensure_ascii=False),
                },
            }],
        }, request=request)

    mock_transport = httpx.MockTransport(handler)
    orig_client = video_director.httpx.Client

    def tracking_client(*a, **kw):
        used_proxies.append(kw.get('proxy'))
        kw.pop('proxy', None)
        return orig_client(*a, **{**kw, 'transport': mock_transport})

    monkeypatch.setattr(video_director.httpx, 'Client', tracking_client)

    sb = video_director.direct_storyboard(
        app,
        title='给爸妈买险，先算住院缺口',
        body='给爸妈买保险先看住院缺口，优先保大病住院和外购药。',
        captions=[[0.0, 6.0, '给爸妈买保险先看住院缺口。']],
        scheme='lanshu',
        variant='notebook',
        quality='ai',
    )

    assert sb['source'] == 'ai_storyboard'
    assert len(seen_payloads) == 3
    assert used_proxies == ['http://127.0.0.1:1082', None, 'http://127.0.0.1:1082']
    # DeepSeek reasoning model on api.apikey.fan disables hidden thinking & enables SSE stream
    assert all(p.get('thinking') == {'type': 'disabled'} for p in seen_payloads)
    assert all(p.get('stream') is True for p in seen_payloads)


def test_director_llm_does_not_disable_thinking_for_non_reasoning_gpt_models(env, monkeypatch):
    app, client, _, _ = env
    assert client.put('/api/settings', json={'model': {
        'enabled': True,
        'base_url': 'https://api.apikey.fan/v1',
        'model': 'gpt-6.2-sol',
        'api_key': 'sk-dir',
    }}).is_success

    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content.decode('utf-8')))
        return httpx.Response(200, json={
            'choices': [{
                'finish_reason': 'stop',
                'message': {
                    'content': '# 给爸妈买险\n## 一、先算缺口\n### 医保报销边界\n- 社保内封顶与自费药\n## 二、优先配医疗\n- 保证续保优先\n',
                },
            }],
        }, request=request)

    app.state.integration_transport = httpx.MockTransport(handler)
    md = video_director.direct_markmap_outline(
        app,
        title='给爸妈买险',
        body='先算住院缺口再选百万医疗或防癌医疗。',
        captions=[[0.0, 5.0, '先算住院缺口再选百万医疗。']],
    )
    assert md is not None and '给爸妈买险' in md
    assert len(seen_payloads) == 1
    assert 'thinking' not in seen_payloads[0]
    assert seen_payloads[0].get('stream') is True
