"""End-to-end tests for Path 1: Official WeChat Official Account REST API publishing."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json

from fastapi.testclient import TestClient
import httpx
from PIL import Image

from backend.app.db import PublishedPost, Record
from backend.app.main import create_app
from backend.app.publish_worker import run_once as run_publish_worker_once


def _login(client: TestClient, username: str, password: str):
    res = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert res.status_code == 200, res.text
    return res.json()


def _img_bytes(fmt: str = 'PNG', color=(32, 96, 180)) -> bytes:
    buf = BytesIO()
    Image.new('RGB', (400, 240), color).save(buf, format=fmt)
    return buf.getvalue()


def test_wechat_official_api_full_lifecycle(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    wx_calls: list[dict] = []
    wx_state = {
        'fail_ip': False,
        'publish_status': 1,  # 1=publishing, 0=published
        'uploadimg_seq': 0,
    }

    def handler(request: httpx.Request):
        url = str(request.url)
        wx_calls.append({'url': url, 'method': request.method, 'body': request.content[:4000]})
        if 'cgi-bin/stable_token' in url:
            if wx_state['fail_ip']:
                return httpx.Response(200, json={
                    'errcode': 40164,
                    'errmsg': 'invalid ip 82.157.63.101 ipv6 ::ffff:82.157.63.101, not in whitelist',
                })
            return httpx.Response(200, json={'access_token': 'SECRET_WX_TOK_888', 'expires_in': 7200})
        if 'cgi-bin/draft/count' in url:
            return httpx.Response(200, json={'total_count': 7})
        if 'cgi-bin/material/add_material' in url:
            return httpx.Response(200, json={'media_id': 'COVER_MEDIA_ID_01', 'url': 'https://mmbiz.qpic.cn/cover.png'})
        if 'cgi-bin/media/uploadimg' in url:
            wx_state['uploadimg_seq'] += 1
            return httpx.Response(200, json={'url': f'https://mmbiz.qpic.cn/body_{wx_state["uploadimg_seq"]}.png'})
        if 'cgi-bin/draft/add' in url:
            return httpx.Response(200, json={'media_id': 'DRAFT_MEDIA_ID_99'})
        if 'cgi-bin/freepublish/submit' in url:
            return httpx.Response(200, json={'errcode': 0, 'errmsg': 'ok', 'publish_id': 'PUB_ID_777'})
        if 'cgi-bin/freepublish/get' in url:
            if wx_state['publish_status'] == 0:
                return httpx.Response(200, json={
                    'publish_id': 'PUB_ID_777',
                    'publish_status': 0,
                    'article_id': 'ART_ID_555',
                    'article_detail': {
                        'count': 1,
                        'item': [{'idx': 1, 'article_url': 'https://mp.weixin.qq.com/s/wx_live_123'}],
                    },
                })
            return httpx.Response(200, json={'publish_id': 'PUB_ID_777', 'publish_status': 1})
        return httpx.Response(404)

    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr('backend.app.operations.wechat_draft.httpx.Client', mock_client)

    with TestClient(app) as admin, TestClient(app) as leader:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '公众号直发组'}).json()
        ip = admin.post('/api/ips', json={'name': '保险专栏IP', 'team_id': team['id']}).json()
        admin.post('/api/users', json={
            'username': 'wx_ops_leader', 'name': '张伟', 'password': 'LeaderPassword123!',
            'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        })

        # 1. Admin configures default WeChat Official Account API settings & checks connectivity
        put_res = admin.put('/api/settings', json={
            'wechat': {
                'enabled': True,
                'app_id': 'wx_sys_1234567890',
                'app_secret': 'sys_secret_xyz',
                'author': '张伟顾问',
                'enable_freepublish': True,
                'need_open_comment': True,
            },
        })
        assert put_res.status_code == 200, put_res.text
        saved_wx = put_res.json()['wechat']
        assert saved_wx['app_id'] == 'wx_sys_1234567890'
        assert saved_wx['app_secret_configured'] is True
        assert 'app_secret' not in saved_wx and 'app_secret_encrypted' not in saved_wx

        # Check IP whitelist friendly error when 40164 occurs
        wx_state['fail_ip'] = True
        bad_chk = admin.post('/api/settings/wechat/check', json={})
        assert bad_chk.status_code == 502
        assert '82.157.63.101' in bad_chk.json()['detail']
        assert '白名单' in bad_chk.json()['detail']
        wx_state['fail_ip'] = False

        ok_chk = admin.post('/api/settings/wechat/check', json={})
        assert ok_chk.status_code == 200
        assert ok_chk.json() == {'ok': True, 'draft_count': 7}

        # 2. Non-admin leader adds 2 WeChat accounts with ZERO local desktop nodes:
        #    (a) certified account with independent credentials
        #    (b) uncertified account inheriting system credentials
        _login(leader, 'wx_ops_leader', 'LeaderPassword123!')
        acc_cert = leader.post('/api/ops/accounts/wechat', json={
            'nickname': '张伟深度保险专栏',
            'app_id': 'wx_acc_9988776655',
            'app_secret': 'acc_secret_abc',
            'author': '张伟',
            'certified': True,
            'need_open_comment': True,
            'verify': True,
        })
        assert acc_cert.status_code == 200, acc_cert.text
        acc_cert_data = acc_cert.json()
        assert acc_cert_data['platform'] == 'GongZhongHao'
        assert acc_cert_data['availability_status'] == 'ready'
        assert acc_cert_data['login_status'] == 'API已连通'
        assert acc_cert_data['wechat_certified'] is True
        assert acc_cert_data['wechat_cred_source'] == 'account'
        assert 'acc_secret_abc' not in json.dumps(acc_cert_data)

        acc_uncert = leader.post('/api/ops/accounts/wechat', json={
            'nickname': '日常订阅小号',
            'app_id': '',
            'app_secret': '',
            'certified': False,
            'verify': True,
        })
        assert acc_uncert.status_code == 200, acc_uncert.text
        acc_uncert_data = acc_uncert.json()
        assert acc_uncert_data['wechat_cred_source'] == 'system'
        assert acc_uncert_data['wechat_certified'] is False
        assert acc_uncert_data['availability_status'] == 'ready'

        # Both appear in /api/ops/schedule-accounts?platform=公众号 with zero desktop nodes
        sched_accs = leader.get('/api/ops/schedule-accounts', params={'platform': '公众号'}).json()
        assert {a['id'] for a in sched_accs} == {acc_cert_data['id'], acc_uncert_data['id']}

        # 3. Create approved gzh-writer draft via real API with WebP cover + 2 PNG body images
        draft_res = leader.post('/api/drafts', json={
            'ip_id': ip['id'],
            'skill': 'gzh-writer',
            'title': '保险视频没人咨询的3个真相',
            'body': '一、只讲条款没人私信\n很多顾问把视频拍成了说明书。<script>bad()</script>\n\n二、给出沟通理由\n先讲真实纠结，再给低门槛自查清单。',
            'fact_status': 'none',
        })
        assert draft_res.status_code in (200, 201), draft_res.text
        draft_id = draft_res.json()['id']
        assert leader.post(f'/api/drafts/{draft_id}/approve', json={'version': 1}).status_code == 200

        assert leader.post(
            '/api/assets',
            data={'draft_id': draft_id, 'draft_version': '1', 'media_role': 'cover'},
            files={'file': ('wx-cover.webp', _img_bytes('WEBP'), 'image/webp')},
        ).status_code in (200, 201)
        for i in (1, 2):
            assert leader.post(
                '/api/assets',
                data={'draft_id': draft_id, 'draft_version': '1', 'media_role': 'image'},
                files={'file': (f'info-{i}.png', _img_bytes('PNG'), 'image/png')},
            ).status_code in (200, 201)

        # Uncertified account CANNOT select auto_publish
        reject_uncert = leader.post('/api/schedules', json={
            'draft_id': draft_id,
            'draft_version': 1,
            'platform': '公众号',
            'account_id': acc_uncert_data['id'],
            'mode': 'publish',
            'schedule_mode': 'auto_publish',
            'schedule_owner': 'server',
            'content_type': 'wechat_draft',
            'planned_at': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        })
        assert reject_uncert.status_code == 422, reject_uncert.text
        assert '已认证' in reject_uncert.json()['detail']

        # 4. Create immediate_draft schedule for certified account -> executes via worker -> uploads cover + 2 body imgs + rich HTML
        wx_calls.clear()
        sched_res = leader.post('/api/schedules', json={
            'draft_id': draft_id,
            'draft_version': 1,
            'platform': '公众号',
            'account_id': acc_cert_data['id'],
            'mode': 'draft',
            'schedule_mode': 'immediate_draft',
            'schedule_owner': 'server',
            'content_type': 'wechat_draft',
            'planned_at': datetime.now(timezone.utc).isoformat(),
            'platform_options': {
                'author': '张伟',
                'digest': '三步把科普流量转成精准咨询',
                'need_open_comment': True,
            },
        })
        assert sched_res.status_code in (200, 201), sched_res.text
        task_id = sched_res.json()['publish_task_id']
        assert run_publish_worker_once(app) is True

        tasks = leader.get('/api/ops/publish-tasks').json()
        task = next(t for t in tasks if t['id'] == task_id)
        assert task['state'] == 'DRAFT_PUSHED'
        assert task['vendor_draft_id'] == 'DRAFT_MEDIA_ID_99'
        assert task['wechat_certified'] is True
        assert '2 张正文插图' in (task['verification_detail'] or '')

        # Verify actual draft/add payload escaped XSS & embedded both body CDN images
        draft_add_call = next(c for c in wx_calls if 'cgi-bin/draft/add' in c['url'])
        draft_json = json.loads(draft_add_call['body'].decode('utf-8'))
        article = draft_json['articles'][0]
        assert article['thumb_media_id'] == 'COVER_MEDIA_ID_01'
        assert article['author'] == '张伟'
        assert article['need_open_comment'] == 1
        assert '&lt;script&gt;bad()&lt;/script&gt;' in article['content']
        assert 'https://mmbiz.qpic.cn/body_1.png' in article['content']
        assert 'https://mmbiz.qpic.cn/body_2.png' in article['content']

        # 5. Promote DRAFT_PUSHED -> formal freepublish/submit -> PUBLISHING -> reconcile -> PUBLISHED with article_url
        pub_res = leader.post(f'/api/ops/publish-tasks/{task_id}/publish-draft', json={'confirm': True})
        assert pub_res.status_code == 200, pub_res.text
        assert pub_res.json()['state'] == 'PUBLISHING'
        assert pub_res.json()['platform_post_id'] == 'PUB_ID_777'

        # Reconcile while still publishing -> stays PUBLISHING
        rec1 = leader.post(f'/api/ops/publish-tasks/{task_id}/reconcile', json={})
        assert rec1.status_code == 200
        assert rec1.json()['state'] == 'PUBLISHING'

        # Reconcile once WeChat completes publish -> becomes PUBLISHED with public URL + PublishedPost
        wx_state['publish_status'] = 0
        rec2 = leader.post(f'/api/ops/publish-tasks/{task_id}/reconcile', json={})
        assert rec2.status_code == 200, rec2.text
        assert rec2.json()['state'] == 'PUBLISHED'
        assert rec2.json()['evidence_url'] == 'https://mp.weixin.qq.com/s/wx_live_123'

        with app.state.Session() as db:
            post_row = db.query(PublishedPost).filter(PublishedPost.platform == 'GongZhongHao').first()
            assert post_row is not None
            assert post_row.url == 'https://mp.weixin.qq.com/s/wx_live_123'
            assert post_row.draft_id == draft_id
