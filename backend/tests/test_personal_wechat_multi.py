"""Tests for multi-account personal WeChat settings, legacy migration, and MiniProgram config."""
from __future__ import annotations

import json
import httpx
from fastapi.testclient import TestClient

from backend.app.db import PlatformAccount, Record, uid
from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str) -> None:
    r = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert r.status_code == 200, r.text


def test_personal_wechat_multi_account_crud_migration_and_isolation(tmp_path, monkeypatch):
    app = create_app(tmp_path)

    def handler(req: httpx.Request) -> httpx.Response:
        if 'cgi-bin/stable_token' in str(req.url):
            body = json.loads(req.content.decode('utf-8'))
            return httpx.Response(200, json={'access_token': f"tok_{body.get('appid')}", 'expires_in': 7200})
        if 'cgi-bin/draft/count' in str(req.url):
            return httpx.Response(200, json={'total_count': 6})
        return httpx.Response(200, json={'errcode': 0})

    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr('backend.app.operations.wechat_draft.httpx.Client', mock_client)

    with TestClient(app) as admin, TestClient(app) as user_a, TestClient(app) as user_b:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '多公众号隔离组'}).json()
        assert admin.post('/api/users', json={
            'username': 'zhang_wx', 'password': 'Password123!', 'name': '张伟', 'role': 'leader', 'team_id': team['id'],
        }).status_code in (200, 201)
        assert admin.post('/api/users', json={
            'username': 'li_wx', 'password': 'Password456!', 'name': '李驰', 'role': 'leader', 'team_id': team['id'],
        }).status_code in (200, 201)

        _login(user_a, 'zhang_wx', 'Password123!')
        _login(user_b, 'li_wx', 'Password456!')
        me_a = user_a.get('/api/auth/me').json()

        # 1. Seed a legacy single-object record directly in DB -> GET auto-migrates cleanly
        with app.state.Session.begin() as db:
            db.add(Record(
                id=f"user-wechat-{me_a['id']}",
                kind='user_wechat_settings',
                owner_id=me_a['id'],
                payload={
                    'enabled': True,
                    'nickname': '森系奶爸',
                    'app_id': 'wx1111111111111111',
                    'app_secret_encrypted': app.state.secrets.encrypt('sec_legacy_1'),
                    'author': '张伟',
                    'enable_freepublish': False,
                    'need_open_comment': True,
                },
            ))

        view1 = user_a.get('/api/my/wechat-settings').json()
        assert view1['total_count'] == 1
        assert view1['enabled_count'] == 1
        assert view1['items'][0]['nickname'] == '森系奶爸'
        assert view1['items'][0]['is_default'] is True
        assert view1['nickname'] == '森系奶爸'  # legacy top-level mirror preserved
        first_id = view1['items'][0]['id']

        # 2. Add a second personal OA with linked MiniProgram and set as default
        add2 = user_a.post('/api/my/wechat-settings/items', json={
            'nickname': '家庭风险规划专栏',
            'app_id': 'wx2222222222222222',
            'app_secret': 'sec_second_2',
            'author': '张伟顾问',
            'enabled': True,
            'is_default': True,
            'enable_freepublish': True,
            'need_open_comment': True,
            'miniprograms': [
                {'app_id': 'wxmp9988776655', 'nickname': '保单体检助手', 'default_path': 'pages/check/index'},
            ],
        })
        assert add2.status_code == 201, add2.text
        v2 = add2.json()
        assert v2['total_count'] == 2
        assert v2['enabled_count'] == 2
        second = next(x for x in v2['items'] if x['app_id'] == 'wx2222222222222222')
        assert second['is_default'] is True
        assert second['account_id']
        assert second['miniprograms'][0]['app_id'] == 'wxmp9988776655'
        assert v2['default_id'] == second['id']

        # Duplicate AppID rejected with 409
        dup = user_a.post('/api/my/wechat-settings/items', json={
            'nickname': '重复号', 'app_id': 'wx2222222222222222', 'app_secret': 'xxx',
        })
        assert dup.status_code == 409

        # 3. Check connectivity on second item
        chk = user_a.post(f"/api/my/wechat-settings/items/{second['id']}/check", json={})
        assert chk.status_code == 200, chk.text
        assert chk.json()['draft_count'] == 6

        # 4. Schedule accounts list places default personal OA first
        sched_accs = user_a.get('/api/ops/schedule-accounts', params={'platform': '公众号'}).json()
        assert sched_accs and sched_accs[0]['id'] == second['account_id']
        assert sched_accs[0]['is_default_personal'] is True

        # 5. User B cannot see any of User A's accounts or items
        vb = user_b.get('/api/my/wechat-settings').json()
        assert vb['total_count'] == 0
        assert vb['items'] == []
        assert user_b.post(f"/api/my/wechat-settings/items/{second['id']}/default").status_code == 404

        # 6. Switch default back to first, disable second, then delete second
        sw = user_a.post(f"/api/my/wechat-settings/items/{first_id}/default")
        assert sw.status_code == 200
        assert sw.json()['default_id'] == first_id

        dis = user_a.put(f"/api/my/wechat-settings/items/{second['id']}", json={'enabled': False})
        assert dis.status_code == 200
        assert dis.json()['enabled_count'] == 1

        dres = user_a.delete(f"/api/my/wechat-settings/items/{second['id']}")
        assert dres.status_code == 200
        assert dres.json()['total_count'] == 1
        assert dres.json()['items'][0]['id'] == first_id

        # 7. Legacy node-synced GongZhongHao duplicate with same owner & nickname must NOT duplicate in /api/ops/accounts
        # First ensure first_id has its official-API PlatformAccount synced
        assert user_a.put(f'/api/my/wechat-settings/items/{first_id}', json={'nickname': '森系奶爸'}).status_code == 200
        with app.state.Session.begin() as db:
            db.add(PlatformAccount(
                id=uid(),
                node_id='legacy-node-1',
                owner_user_id=me_a['id'],
                bound_by=me_a['id'],
                vendor_uid='3634773861',
                platform='GongZhongHao',
                platform_name='公众号',
                nickname='森系奶爸',
                source='vcat',
                login_status='登录有效',
                account_status='active',
                active=True,
            ))
        ops_accs = user_a.get('/api/ops/accounts').json()
        wx_same_name = [a for a in ops_accs if a.get('platform') == 'GongZhongHao' and a.get('nickname') == '森系奶爸']
        assert len(wx_same_name) == 1
        assert wx_same_name[0]['vendor_uid'] == 'wx1111111111111111'
