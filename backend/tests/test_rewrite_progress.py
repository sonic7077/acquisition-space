"""Tests for rewrite progress milestones and latest-job recovery endpoint."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from fastapi.testclient import TestClient
import pytest

from backend.app.main import create_app
from backend.app.worker import run_once


@pytest.fixture()
def env(tmp_path):
    app = create_app(tmp_path)
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    team = c.post('/api/teams', json={'name': '改编进度测试组'}).json()
    ip = c.post('/api/ips', json={'name': '改编进度IP', 'team_id': team['id']}).json()
    answers = ['顾问', '家庭客户', '咨询服务', '持证顾问', '怎么配置', '不承诺收益', '无', '直说判断', '无', '你', '', '公众号']
    w = c.post('/api/writers', json={'ip_id': ip['id'], 'name': '测试专属写手', 'answers': answers, 'skill': 'gzh-writer'}).json()
    w = c.post(f"/api/writers/{w['id']}/compile", json={'version': w['version']}).json()
    w = c.post(f"/api/writers/{w['id']}/activate", json={'version': w['version']}).json()
    draft = c.post('/api/drafts', json={
        'ip_id': ip['id'],
        'title': '康乐一生特药金限制',
        'body': '先说核心限制，化疗放疗按30%，免疫靶向按50%，看条款清单。',
        'skill': 'original-video-writer',
        'fact_status': 'none',
    }).json()
    return app, c, ip, team, w, draft


def test_rewrite_submit_returns_initial_progress_and_latest_job_recovers(env):
    app, c, _ip, _team, writer, draft = env

    class MockLLM(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get('Content-Length', 0))
            self.rfile.read(length)
            payload = {
                'choices': [{
                    'message': {
                        'content': json.dumps({
                            'title': '康乐一生特药金四处限制全解',
                            'cover': '四处限制',
                            'body': '康乐一生2026癌症特药金有四处限制，需要逐条核对清单与额度规则。',
                            'publish_copy': '买重疾险前先看懂特药金限制。',
                            'tags': ['重疾险', '特药金'],
                            'comment_insights': '',
                            'fact_check': '条款以正式合同为准',
                        }, ensure_ascii=False),
                    },
                }],
            }
            raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, fmt, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), MockLLM)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert c.put('/api/settings', json={
            'model': {
                'base_url': f'http://127.0.0.1:{port}/v1',
                'model': 'mock-rewrite-model',
                'api_key': 'mock-key',
                'enabled': True,
            },
        }).status_code == 200

        # Before submit: no active or recent rewrite job
        empty = c.get(f"/api/drafts/{draft['id']}/rewrite/latest-job")
        assert empty.status_code == 200
        assert empty.json()['active_job'] is None
        assert empty.json()['recent_job'] is None

        # Submit rewrite job -> returns queued progress & stage
        req_body = {
            'writer_id': writer['id'],
            'writer_version': writer['version'],
            'version': draft['version'],
            'skill': 'gzh-writer',
            'reference': '',
            'transcript_confirmed': False,
            'comment_ids': [],
            'instructions': '改写成公众号长文',
            'request_id': 'req-progress-test-1',
        }
        sub = c.post(f"/api/drafts/{draft['id']}/rewrite", json=req_body)
        assert sub.status_code == 200, sub.text
        job = sub.json()
        assert job['status'] == 'queued'
        assert job['progress'] == 5
        assert '排队' in job['stage']
        assert job['skill'] == 'gzh-writer'

        # Reopening dialog finds the active job
        active = c.get(f"/api/drafts/{draft['id']}/rewrite/latest-job").json()
        assert active['active_job']['id'] == job['id']
        assert active['active_job']['progress'] == 5
        assert active['recent_job'] is None

        # Run worker -> completes at 100% and creates candidate draft
        assert run_once(app) is True
        done_job = c.get(f"/api/jobs/{job['id']}").json()
        assert done_job['status'] == 'completed'
        assert done_job['progress'] == 100
        assert done_job['draft_id']

        # Latest-job now returns it under recent_job with draft_id
        after = c.get(f"/api/drafts/{draft['id']}/rewrite/latest-job").json()
        assert after['active_job'] is None
        assert after['recent_job']['id'] == job['id']
        assert after['recent_job']['status'] == 'completed'
        assert after['recent_job']['draft_id'] == done_job['draft_id']
    finally:
        server.shutdown()
        server.server_close()
