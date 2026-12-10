import json

import httpx
import pytest

from backend.app.integrations.chanjing import ChanjingError
from backend.app.integrations.chanjing_agent import AGENT_URL, ChanjingAgentClient
from backend.app import pixel_media
from backend.tests.test_pixel_media import env, short_draft


def test_agent_uses_official_headers_session_and_tools():
    observed = []

    def mock(request):
        assert str(request.url) == AGENT_URL
        assert request.headers['X-Chanjing-App-Id'] == 'fixture-id'
        assert request.headers['X-Chanjing-App-Secret'] == 'fixture-secret'
        if request.method == 'DELETE':
            assert request.headers['Mcp-Session-Id'] == 'fixture-session'
            observed.append('close')
            return httpx.Response(204)
        body = json.loads(request.content)
        method = body['method']
        observed.append(method)
        assert 'fixture-secret' not in request.content.decode()
        if method == 'initialize':
            assert 'Mcp-Session-Id' not in request.headers
            return httpx.Response(200, headers={'Mcp-Session-Id': 'fixture-session'},
                                  json={'jsonrpc': '2.0', 'id': body['id'],
                                        'result': {'protocolVersion': '2025-03-26'}})
        assert request.headers['Mcp-Session-Id'] == 'fixture-session'
        if method == 'notifications/initialized':
            return httpx.Response(202)
        assert body['params'] == {'name': 'get_audio_task_state', 'arguments': {'task_id': 'tts-123'}}
        message = json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': {'content': [
            {'type': 'text', 'text': json.dumps({'code': 0, 'trace_id': 'trace-1', 'data': {'status': 9}})},
        ]}})
        return httpx.Response(200, headers={'Content-Type': 'text/event-stream'},
                              text='event: message\ndata: ' + message + '\n\n')

    with ChanjingAgentClient('fixture-id', 'fixture-secret', transport=httpx.MockTransport(mock)) as service:
        data, metadata = service._call('POST', '/audio_task_state', json={'task_id': 'tts-123'})
    assert data == {'status': 9} and metadata['trace_id'] == 'trace-1'
    assert observed == ['initialize', 'notifications/initialized', 'tools/call', 'close']


def test_agent_shares_unified_framevideo_credentials(env, monkeypatch):
    from backend.app.integrations import chanjing

    _, client, _, users = env
    monkeypatch.setattr(chanjing, 'local_values', lambda: (None, None))
    direct_uri = '/api/settings/framevideo/check'
    agent_uri = '/api/settings/chanjing-agent/check'
    assert users['member'].post(agent_uri).status_code == 403
    assert client.post(direct_uri).status_code == 409
    assert client.post(agent_uri).status_code == 409

    settings = {
        'framevideo': {'enabled': True, 'app_id': 'shared-id', 'secret_key': 'shared-secret'},
        'chanjing_agent': {'enabled': True},
    }
    assert users['member'].put('/api/settings', json=settings).status_code == 403
    result = client.put('/api/settings', json=settings)
    assert result.status_code == 200
    assert result.json()['framevideo'] == {'enabled': True, 'app_id': 'shared-id', 'secret_key_configured': True}
    assert result.json()['chanjing_agent'] == {'enabled': True, 'app_id': 'shared-id', 'secret_key_configured': True}

    observed = []

    def check_direct(service):
        observed.append(('direct', service._app_id, service._secret))

    def check_agent(service):
        observed.append(('agent', service._app_id, service._secret))

    monkeypatch.setattr(chanjing.ChanjingClient, 'check_connection', check_direct)
    monkeypatch.setattr(ChanjingAgentClient, 'check_connection', check_agent)
    assert client.post(direct_uri).json() == {'ok': True}
    assert client.post(agent_uri).json() == {'ok': True}
    assert observed == [('direct', 'shared-id', 'shared-secret'), ('agent', 'shared-id', 'shared-secret')]

    assert client.put('/api/settings', json={'framevideo': {'secret_key': None}}).is_success
    assert client.post(direct_uri).status_code == 409
    assert client.post(agent_uri).status_code == 409


def test_agent_rejects_unsupported_tool_before_network():
    def unexpected(_):
        pytest.fail('Unsupported tools must fail locally')

    with ChanjingAgentClient('fixture-id', 'fixture-secret', transport=httpx.MockTransport(unexpected)) as service:
        with pytest.raises(ChanjingError):
            service._call('POST', '/delete_video', json={'id': '123'})


def test_agent_variant_runs_in_existing_worker_with_agent_credentials(env, monkeypatch):
    from backend.app.integrations import chanjing

    app, client, ip, _ = env
    draft = short_draft(client, ip)
    monkeypatch.setattr(chanjing, 'local_values', lambda: (None, None))
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    form = {'draft_id': draft['id'], 'version': draft['version'], 'scheme': 'framevideo',
            'variant': 'agent', 'voice': 'female'}
    endpoint = '/api/assets/pixel'
    assert client.post(endpoint, data=form).status_code == 409
    assert client.put('/api/settings', json={
        'framevideo': {'enabled': False, 'app_id': 'worker-shared', 'secret_key': 'worker-secret'},
        'chanjing_agent': {'enabled': True},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-test-audio'},
    }).is_success
    config = client.get(endpoint + '/config').json()
    variants = next(s for s in config['schemes'] if s['id'] == 'framevideo')['variants']
    assert len(variants) == 1 and variants[0]['id'] == 'presenter' and variants[0]['available']
    response = client.post(endpoint, data=form)
    assert response.status_code == 202

    def synth(work, payload, *_args, **_kwargs):
        assert payload['body'] == draft['body'] and payload['voice'] == 'female'
        (work / 'narration.wav').write_bytes(b'RIFFtest')
        return 3.0

    def accept_audio(service, narration, seconds, *, gender, work, **_kwargs):
        assert (service._app_id, service._secret) == ('worker-shared', 'worker-secret')
        assert narration.is_file() and seconds == 3.0 and gender == 'female'
        assert work.is_dir()

    def render(command, work, *_args, **_kwargs):
        if len(command) > 1 and str(command[1]).endswith('framevideo_compositor.py'):
            for filename, _ in pixel_media.OUTPUTS.values():
                (work / filename).write_bytes(b'fixture')
        else:
            (work / 'presenter.wav').write_bytes(b'RIFFpcm')

    monkeypatch.setattr(pixel_media, 'generate_minimax_narration', synth)
    monkeypatch.setattr(ChanjingAgentClient, 'acceptance_with_audio', accept_audio)
    monkeypatch.setattr(pixel_media, 'run_command', render)
    assert pixel_media.run_once(app)
    attach = client.post(f"{endpoint}/{response.json()['id']}/attach", json={'cover': 'portrait'})
    assert attach.is_success
