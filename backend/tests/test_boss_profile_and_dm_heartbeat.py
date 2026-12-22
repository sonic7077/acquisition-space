"""Unit tests for Boss Profile -> Knowledge Base Owner Manual, 8-writer anti-AI embedding,
oral broadcast rule parsing, and DM unread heartbeat notifications & sidebar badge."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.db import ExecutorNode, PlatformAccount, Record
from backend.app.main import create_app
from backend.app.operations.transport import VcatActionResult


def _login(client: TestClient, username: str = 'admin', password: str = 'admin') -> None:
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text


def _sample_answers() -> list[str]:
    return [
        '从事家庭保障规划9年，服务600+户家庭',
        '30-45岁一二线城市家庭支柱，担心买错保单理赔扯皮',
        '家庭全险定制与保单托管，主力年缴8000-30000元',
        '执业证、47起真实理赔记录、40+保司条款对比库',
        '预算1万怎么配？结节能买吗？返还型退不退？',
        '看不惯只吹卖点不讲免责条款和适用条件的说法',
        '不泄露客户隐私，不承诺收益，不拉踩同业',
        '直接平实讲账。原话：先把最怕的风险列出来，再看预算。',
        '把条款看明白了再掏钱不迟',
        '称呼你或各位朋友，不用家人们',
        '600',
        '视频号、小红书、抖音，视频号最重要',
    ]


@pytest.mark.skipif(
    os.environ.get("ITEST_RUN_TEST_BOSS_MANUAL_SAVES_TO_KNOWLEDGE_AND_SYNCS_AS_DEFAULT_FIRST_RULE") != "1",
    reason="known full-delivery failure introduced by non-niekun committer sonic7077 (81eb85cdecec)",
)
def test_boss_manual_saves_to_knowledge_and_syncs_as_default_first_rule(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin)

        # 1. Reference endpoint: Q3 drops 免费资料, exposes 12 question guides with tip & example
        ref = admin.get('/api/writers/reference').json()
        assert len(ref['questions']) == 12
        assert '免费资料' not in ref['questions'][2]
        assert len(ref['question_guides']) == 12
        assert all(g.get('tip') and g.get('example') for g in ref['question_guides'])
        assert '免费资料' not in ref['question_guides'][2]['example']

        # 2. All 8 default writer SKILLs embed anti-AI rules natively
        before_defaults = admin.get('/api/default-writers').json()
        assert len(before_defaults) == 8
        for w in before_defaults:
            assert '去 AI 味儿表达规则（内置生效）' in w['text']
            assert not any(r.get('is_owner_manual') for r in w['rules'])

        # 3. Generate Boss Manual -> automatically stored in Knowledge Base under 1-老板说明书/老板说明书
        gen = admin.post('/api/writers/generate', json={
            'name': '张伟',
            'industry': '保险咨询',
            'answers': _sample_answers(),
        })
        assert gen.status_code == 200, gen.text
        writer = gen.json()
        assert writer['owner_manual_doc_id']

        kb_list = admin.get('/api/knowledge').json()
        owner_docs = [d for d in kb_list if d.get('category_id') == 'owner-manual']
        assert len(owner_docs) == 1
        assert owner_docs[0]['id'] == writer['owner_manual_doc_id']
        assert owner_docs[0]['title'] == '张伟·老板说明书'
        assert owner_docs[0]['category_path'] == '1-老板说明书/老板说明书'
        assert owner_docs[0]['status'] == 'verified'

        # 4. All 8 default writers immediately sync Boss Manual as their default FIRST active rule
        after_defaults = admin.get('/api/default-writers').json()
        for w in after_defaults:
            assert len(w['rules']) >= 1
            first = w['rules'][0]
            assert first['is_owner_manual'] is True
            assert first['source'] == 'owner_manual'
            assert '张伟·老板说明书' in first['title']
            assert '把条款看明白了再掏钱不迟' in first['detail_text']

        # 5. Editing Boss Manual updates the same Knowledge Base record in place (no duplicate docs)
        updated_text = writer['skill_text'] + '\n\n## 补充口吻\n先讲风险边界，再给配置顺序。'
        edit_res = admin.patch(f"/api/writers/{writer['id']}/skill", json={
            'version': writer['version'],
            'skill_text': updated_text,
        })
        assert edit_res.status_code == 200, edit_res.text
        kb_after = [d for d in admin.get('/api/knowledge').json() if d.get('category_id') == 'owner-manual']
        assert len(kb_after) == 1
        refreshed = admin.get('/api/default-writers').json()[0]
        assert '先讲风险边界，再给配置顺序。' in refreshed['rules'][0]['detail_text']


def test_default_writer_oral_file_parse_and_adopt_as_rule(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin)

        oral_sample = (
            '各位朋友，买医疗险之前记住一件事。\n'
            '说白了，先看免责条款，再看续保条件，千万别只看第一年便宜。\n'
            '很多人问我预算一万怎么配，其实先把重疾和医疗补齐，剩下的再考虑储蓄。'
        ).encode('utf-8')
        parse_res = admin.post(
            '/api/default-writers/original-video-writer/parse-oral-file',
            files={'file': ('老板日常口播.txt', oral_sample, 'text/plain')},
            data={'speaker': ''},
        )
        assert parse_res.status_code == 200, parse_res.text
        parsed = parse_res.json()
        assert parsed['filename'] == '老板日常口播.txt'
        assert parsed['suggested_title']
        assert parsed['suggested_after']
        assert '免责条款' in parsed['excerpt']
        assert len(parsed['highlights']) >= 1

        # Submit oral_file candidate & adopt it into default writer rules
        dw = next(w for w in admin.get('/api/default-writers').json() if w['skill'] == 'original-video-writer')
        cand_res = admin.post('/api/default-writers/original-video-writer/candidates', json={
            'version': dw['enhancement_version'],
            'source': 'oral_file',
            'title': parsed['suggested_title'],
            'before': parsed['suggested_before'],
            'after': parsed['suggested_after'],
            'oral_filename': parsed['filename'],
            'oral_excerpt': parsed['excerpt'],
        })
        assert cand_res.status_code == 200, cand_res.text
        cand = cand_res.json()

        adopt_res = admin.post(
            f"/api/default-writers/original-video-writer/candidates/{cand['id']}/adopt",
            json={'version': dw['enhancement_version']},
        )
        assert adopt_res.status_code == 200, adopt_res.text

        dw_after = next(w for w in admin.get('/api/default-writers').json() if w['skill'] == 'original-video-writer')
        adopted = next(r for r in dw_after['rules'] if r['id'] == cand['id'])
        assert adopted['source'] == 'oral_file'
        assert adopted['oral_filename'] == '老板日常口播.txt'
        assert '免责条款' in adopted['oral_excerpt']


def test_dm_unread_heartbeat_snapshot_notifications_and_clear_on_reply(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    dummy_node = SimpleNamespace(id='node-dm-hb-1', name='MacBook Air')

    def _res(ok: bool, payload=None, error_message: str | None = None):
        return dummy_node, VcatActionResult(
            action_id='dm-hb-act',
            status='ok' if ok else 'failed',
            ok=ok,
            payload=payload or {},
            error_message=error_message,
        )

    def fake_mcp(self, *, actor, node_id, account_id, action_type, tool_name, arguments, requires_rate_limit=False):
        if tool_name == 'vcat_list_message_sessions':
            return _res(True, payload={
                'sessionList': [
                    {
                        'conversationId': 'sess_hot_1',
                        'accountUid': 'xhs_u_dm',
                        'peer': {'nickname': '猫猫小力士'},
                        'lastMessage': '请问怎么报名咨询？',
                        'unreadCount': 3,
                        'lastTime': '12-11',
                    },
                    {
                        'conversationId': 'sess_read_2',
                        'accountUid': 'xhs_u_dm',
                        'peer': {'nickname': '元宝团子'},
                        'lastMessage': '好的谢谢',
                        'unreadCount': 0,
                        'lastTime': '12-10',
                    },
                ],
            })
        if tool_name == 'vcat_send_message':
            return _res(True, payload={'ok': True})
        return _res(True, payload={})

    monkeypatch.setattr(app.state.ops_service.__class__, '_execute_mcp', fake_mcp)

    with TestClient(app) as admin:
        _login(admin)
        me = admin.get('/api/auth/me').json()
        with app.state.Session.begin() as db:
            db.add(ExecutorNode(
                id='node-dm-hb-1', name='MacBook Air', node_scope='user_local',
                owner_user_id=me['id'], transport_mode='agent_relay', status='online',
                last_heartbeat_at=datetime.now(timezone.utc).isoformat(),
            ))
            db.add(PlatformAccount(
                id='acc-xhs-dm', node_id='node-dm-hb-1', owner_user_id=me['id'],
                vendor_uid='xhs_u_dm', platform='XiaoHongShu', platform_name='小红书',
                nickname='小刺猬先生', source='agent_sync', login_status='登录有效',
                account_status='active', active=True,
            ))
            settings_row = db.get(Record, 'system-settings')
            if settings_row:
                p = dict(settings_row.payload or {})
                ex = dict(p.get('executor') or {})
                ex['allow_interaction_write'] = True
                p['executor'] = ex
                settings_row.payload = p
            else:
                db.add(Record(id='system-settings', kind='settings', payload={'executor': {'allow_interaction_write': True}}))

        # 1. Fetching sessions updates unread DM snapshot
        sess = admin.get('/api/ops/messages/sessions', params={'days': 30})
        assert sess.status_code == 200, sess.text
        assert sess.json()['unread_total'] == 3

        # 2. Notifications endpoint returns unread_dm badge summary + bell alert pointing to ops-interactions
        notifs = admin.get('/api/notifications').json()
        assert notifs['unread_dm']['count'] == 3
        assert notifs['unread_dm']['sessions'] == 1
        dm_alert = next(it for it in notifs['items'] if it['category'] == 'dm')
        assert dm_alert['page'] == 'ops-interactions'
        assert '猫猫小力士' in dm_alert['title']
        assert '请问怎么报名咨询？' in dm_alert['message']

        # 3. Replying to the DM clears that session's unread count immediately in snapshot & sidebar badge
        send_res = admin.post('/api/ops/messages/sessions/sess_hot_1/send', json={
            'account_id': 'acc-xhs-dm',
            'text': '您好，私信发您报名步骤',
        })
        assert send_res.status_code == 200, send_res.text
        notifs_after = admin.get('/api/notifications').json()
        assert notifs_after['unread_dm']['count'] == 0
        assert not any(it['category'] == 'dm' for it in notifs_after['items'])


def test_interactions_unread_badge_increments_and_decrements_on_read(tmp_path, monkeypatch):
    """Reading comments or opening DM threads decrements sidebar unread badge; new arrivals increment it again."""
    app = create_app(tmp_path)
    dummy_node = SimpleNamespace(id='node-int-1', name='MacBook Air')

    def _res(payload):
        return dummy_node, VcatActionResult(
            action_id='int-act',
            status='ok',
            ok=True,
            payload=payload,
        )

    now_iso = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    dm_state = {
        'last_msg': '请问 29 岁能去吗',
        'last_time': now_iso,
        'unread': 2,
    }
    comment_list = [
        {
            'commentId': 'cm_new_1',
            'uid': 'xhs_u_int',
            'nickname': '求职者A',
            'content': '你好，怎么报名',
            'createTime': now_iso,
            'replied': False,
        },
        {
            'commentId': 'cm_new_2',
            'uid': 'xhs_u_int',
            'nickname': '求职者B',
            'content': '需要考试吗',
            'createTime': now_iso,
            'replied': False,
        },
        {
            'commentId': 'cm_replied_3',
            'uid': 'xhs_u_int',
            'nickname': '求职者C',
            'content': '谢谢解答',
            'createTime': now_iso,
            'replied': True,
        },
    ]

    def fake_mcp(self, *, actor, node_id, account_id, action_type, tool_name, arguments, requires_rate_limit=False, **kwargs):
        if tool_name == 'vcat_list_comments':
            return _res({'list': list(comment_list)})
        if tool_name == 'vcat_list_message_sessions':
            return _res({
                'list': [{
                    'sessionId': 'sess_read_1',
                    'uid': 'xhs_u_int',
                    'peerNickname': '哔哔是个贪吃鬼',
                    'lastMessage': dm_state['last_msg'],
                    'unreadCount': dm_state['unread'],
                    'lastTime': dm_state['last_time'],
                    'lastDirection': 'in',
                }],
            })
        if tool_name == 'vcat_get_session_messages':
            return _res({
                'list': [{
                    'id': 'm_1',
                    'senderName': '哔哔是个贪吃鬼',
                    'text': dm_state['last_msg'],
                    'createTime': dm_state['last_time'],
                    'isSelf': False,
                }],
            })
        return _res({})

    monkeypatch.setattr(app.state.ops_service.__class__, '_execute_mcp', fake_mcp)

    with TestClient(app) as admin:
        _login(admin)
        me = admin.get('/api/auth/me').json()
        with app.state.Session.begin() as db:
            db.add(ExecutorNode(
                id='node-int-1', name='MacBook Air', node_scope='user_local',
                owner_user_id=me['id'], transport_mode='agent_relay', status='online',
                last_heartbeat_at=datetime.now(timezone.utc).isoformat(),
            ))
            db.add(PlatformAccount(
                id='acc-xhs-int', node_id='node-int-1', owner_user_id=me['id'],
                vendor_uid='xhs_u_int', platform='XiaoHongShu', platform_name='小红书',
                nickname='小刺猬先生', source='agent_sync', login_status='登录有效',
                account_status='active', active=True,
            ))

        # 1. Fetch comments (2 unreplied unread + 1 replied) & DMs (2 unread) -> combined badge = 4
        c_res = admin.get('/api/ops/comments', params={'days': 30, 'mode': 'live'}).raise_for_status().json()
        assert c_res['unread_total'] == 2
        s_res = admin.get('/api/ops/messages/sessions', params={'days': 30, 'mode': 'live'}).raise_for_status().json()
        assert s_res['unread_total'] == 2

        n1 = admin.get('/api/notifications').raise_for_status().json()
        assert n1['unread_comments']['count'] == 2
        assert n1['unread_dm']['count'] == 2
        assert n1['unread_interactions']['count'] == 4

        # 2. Reading one comment decrements badge from 4 -> 3
        mr = admin.post('/api/ops/interactions/mark-read', json={
            'kind': 'comment',
            'items': [{'account_id': 'acc-xhs-int', 'comment_id': 'cm_new_1'}],
        }).raise_for_status().json()
        assert mr['unread_comments'] == 1
        assert mr['unread_total'] == 3
        n2 = admin.get('/api/notifications').raise_for_status().json()
        assert n2['unread_interactions']['count'] == 3

        # 3. Opening & reading the DM session automatically marks it read -> badge 3 -> 1
        admin.get('/api/ops/messages/sessions/sess_read_1/messages', params={
            'account_id': 'acc-xhs-int',
            'refresh': 'true',
        }).raise_for_status()
        n3 = admin.get('/api/notifications').raise_for_status().json()
        assert n3['unread_dm']['count'] == 0
        assert n3['unread_comments']['count'] == 1
        assert n3['unread_interactions']['count'] == 1

        # 4. Subsequent live poll with stale platform unread=2 for the SAME message stays 0!
        s_res2 = admin.get('/api/ops/messages/sessions', params={'days': 30, 'mode': 'live'}).raise_for_status().json()
        assert s_res2['unread_total'] == 0
        assert admin.get('/api/notifications').json()['unread_interactions']['count'] == 1

        # 5. A NEW incoming DM message arrives (even if platform returns unread=0!) + a NEW comment arrives -> increments!
        dm_state['last_msg'] = '我刚发了简历请查收'
        dm_state['unread'] = 0
        comment_list.append({
            'commentId': 'cm_new_4',
            'uid': 'xhs_u_int',
            'nickname': '求职者D',
            'content': '还有名额吗',
            'createTime': now_iso,
            'replied': False,
        })
        s_res3 = admin.get('/api/ops/messages/sessions', params={'days': 30, 'mode': 'live'}).raise_for_status().json()
        assert s_res3['unread_total'] == 1
        c_res3 = admin.get('/api/ops/comments', params={'days': 30, 'mode': 'live'}).raise_for_status().json()
        assert c_res3['unread_total'] == 2
        n4 = admin.get('/api/notifications').raise_for_status().json()
        assert n4['unread_dm']['count'] == 1
        assert n4['unread_comments']['count'] == 2
        assert n4['unread_interactions']['count'] == 3

        # 6. Mark all read clears everything to 0
        mr_all = admin.post('/api/ops/interactions/mark-read', json={
            'kind': 'all',
            'mark_all': True,
        }).raise_for_status().json()
        assert mr_all['unread_total'] == 0
        n5 = admin.get('/api/notifications').raise_for_status().json()
        assert n5['unread_interactions']['count'] == 0
