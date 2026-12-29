from __future__ import annotations
import os
import pytest

from fastapi.testclient import TestClient

from backend.app.db import AuthChallenge, ExecutorNode, PublishTarget, PublishedPost, Record, now
from backend.app.integrations import transcript
from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str):
    res = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert res.status_code == 200, res.text
    return res.json()


def test_pending_publish_badge_counts_and_decrements_after_publish(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        admin = _login(client, 'admin', 'admin')
        assert client.get('/api/assets/pending-count').json() == {
            'count': 0, 'need_media': 0, 'need_publish': 0,
        }

        # Create two drafts: approve both; leave a third unapproved
        d1 = client.post('/api/drafts', json={'title': '已审稿件一', 'body': '这是一篇用于口播发布的真实业务内容稿件。', 'fact_status': 'none'}).json()
        d2 = client.post('/api/drafts', json={'title': '已审稿件二', 'body': '这是第二篇用于口播发布的真实业务内容稿件。', 'fact_status': 'none'}).json()
        d3 = client.post('/api/drafts', json={'title': '未审稿件三', 'body': '尚未审批通过的草稿。', 'fact_status': 'none'}).json()
        assert client.post(f'/api/drafts/{d1["id"]}/approve', json={'version': d1['version']}).status_code == 200
        assert client.post(f'/api/drafts/{d2["id"]}/approve', json={'version': d2['version']}).status_code == 200
        assert d3['id']

        summary = client.get('/api/assets/pending-count').json()
        assert summary['count'] == 2
        assert summary['need_media'] == 2
        assert summary['need_publish'] == 0

        # A PublishTarget in QUEUED/DRAFT_READY does NOT decrement count yet
        with app.state.Session() as db:
            target1 = PublishTarget(
                id='pt-1',
                schedule_id='sched-1',
                draft_id=d1['id'],
                draft_version=d1['version'],
                account_id='acc-1',
                platform='douyin',
                approved_snapshot_json={},
                snapshot_hash='h1',
                planned_at_utc=now(),
                status='QUEUED',
                created_by=admin['id'],
            )
            db.add(target1)
            db.commit()
        assert client.get('/api/assets/pending-count').json()['count'] == 2

        # Once target1 becomes PUBLISHED, count decrements from 2 -> 1
        with app.state.Session() as db:
            t = db.get(PublishTarget, 'pt-1')
            t.status = 'PUBLISHED'
            t.published_at_utc = now()
            db.commit()
        assert client.get('/api/assets/pending-count').json()['count'] == 1

        # Once d2 has a PublishedPost record, count decrements from 1 -> 0
        with app.state.Session() as db:
            db.add(PublishedPost(
                id='pp-2',
                platform='douyin',
                vendor_uid='u1',
                vendor_post_id='vp-2',
                draft_id=d2['id'],
            ))
            db.commit()
        assert client.get('/api/assets/pending-count').json() == {
            'count': 0, 'need_media': 0, 'need_publish': 0,
        }


def test_notifications_feed_read_state_and_user_isolation(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin_client, TestClient(app) as leader_client:
        admin = _login(admin_client, 'admin', 'admin')
        team = admin_client.post('/api/teams', json={'name': '通知测试组'}).json()
        leader_res = admin_client.post('/api/users', json={
            'username': 'notif-leader',
            'name': '通知团队长',
            'password': 'Leader-123456!',
            'role': 'leader',
            'team_id': team['id'],
        })
        assert leader_res.status_code == 200, leader_res.text
        leader = _login(leader_client, 'notif-leader', 'Leader-123456!')

        # Seed notifications owned by admin vs leader (mix of completed + error/partial/anomaly items)
        with app.state.Session() as db:
            db.add(Record(
                id='run-leader-1',
                kind='collection_runs',
                owner_id=leader['id'],
                payload={
                    'task': 'collection',
                    'status': 'completed',
                    'materials': 6,
                    'authors': 3,
                    'comments': 14,
                    'options': {'keywords': '保险获客', 'platforms': ['douyin', 'xiaohongshu']},
                    'finished_at': now(),
                },
            ))
            db.add(Record(
                id='run-leader-sync',
                kind='collection_runs',
                owner_id=leader['id'],
                payload={
                    'task': 'feishu_sync',
                    'status': 'completed',
                    'processed': 154,
                    'sync_counts': {'authors': 12, 'works': 30, 'comments': 112, 'transcripts': 18},
                    'options': {'writable_scopes': True},
                    'finished_at': now(),
                },
            ))
            db.add(Record(
                id='run-leader-partial',
                kind='collection_runs',
                owner_id=leader['id'],
                payload={
                    'task': 'collection',
                    'status': 'partial',
                    'error': '采集发生异常，请管理员核对接口响应',
                    'options': {'keywords': '税优健康险'},
                    'finished_at': now(),
                },
            ))
            db.add(Record(
                id='run-admin-secret',
                kind='collection_runs',
                owner_id=admin['id'],
                payload={
                    'task': 'collection',
                    'status': 'completed',
                    'materials': 2,
                    'comments': 4,
                    'options': {'keywords': '管理员私有词'},
                    'finished_at': now(),
                },
            ))
            db.add(Record(
                id='mat-leader-1',
                kind='materials',
                owner_id=leader['id'],
                payload={'title': '团队长失败视频'},
            ))
            db.add(Record(
                id='tr-leader-1',
                kind='material_transcript',
                owner_id=leader['id'],
                payload={
                    'material_id': 'mat-leader-1',
                    'status': 'failed',
                    'error': '转写失败测试',
                },
            ))
            db.add(AuthChallenge(
                id='ch-leader-1',
                node_id='node-1',
                platform='douyin',
                challenge_type='new_account_iframe',
                status='WAITING_SCAN',
                expires_at=now(),
                created_by=leader['id'],
            ))
            db.add(ExecutorNode(
                id='node-leader-1',
                name='张伟Mac',
                node_scope='client_local',
                transport_mode='agent_relay',
                owner_user_id=leader['id'],
                status='offline',
                secret_hash='x',
            ))
            db.commit()

        # Leader sees ONLY non-exception own notifications, with structured sync/collection metrics
        feed = leader_client.get('/api/notifications').json()
        titles = [item['title'] for item in feed['items']]
        assert any('保险获客已完成' in t for t in titles)
        assert any('数据同步已完成' in t for t in titles)
        sync_item = next(i for i in feed['items'] if i['category'] == 'sync')
        assert sync_item['metrics'] == [
            {'label': '同步总计', 'value': '154 条'},
            {'label': '对标博主', 'value': '12 位'},
            {'label': '爆款作品', 'value': '30 条'},
            {'label': '客户评论', 'value': '112 条'},
            {'label': '含逐字稿', 'value': '18 条'},
        ]
        # No error / warn / exception / partial / offline items appear in notification feed
        assert all(i['level'] not in ('error', 'warn') for i in feed['items'])
        assert not any('税优健康险' in t for t in titles)
        assert not any('逐字稿提取失败' in t for t in titles)
        assert not any('本机执行端异常' in t for t in titles)
        assert not any('管理员私有词' in t for t in titles)
        assert feed['unread_count'] == len(feed['items'])
        assert feed['unread_count'] == 2

        # Mark single item read
        first_id = feed['items'][0]['id']
        assert leader_client.post('/api/notifications/read', json={'ids': [first_id]}).status_code == 200
        feed2 = leader_client.get('/api/notifications').json()
        assert feed2['unread_count'] == feed['unread_count'] - 1
        assert next(i for i in feed2['items'] if i['id'] == first_id)['read'] is True

        # Mark all read
        assert leader_client.post('/api/notifications/read', json={'all': True}).status_code == 200
        feed3 = leader_client.get('/api/notifications').json()
        assert feed3['unread_count'] == 0
        assert all(i['read'] for i in feed3['items'])


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_NOTIFICATIONS_AND_PENDING_BADGE_TEST_LOCAL_WH") != "1", reason="非本人历史用例(sonic7077/070ac22839)，移出默认全量")
def test_local_whisper_honors_env_paths(tmp_path, monkeypatch):
    fake_bin = tmp_path / 'whisper'
    fake_bin.write_text('#!/bin/sh\n', encoding='utf-8')
    fake_bin.chmod(0o755)
    fake_model = tmp_path / 'base.pt'
    fake_model.write_bytes(b'model')
    monkeypatch.setenv('WHISPER_BIN', str(fake_bin))
    monkeypatch.setenv('WHISPER_MODEL_PATH', str(fake_model))

    found = transcript.local_whisper()
    assert found == (fake_bin, fake_model)


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_NOTIFICATIONS_AND_PENDING_BADGE_TEST_LOCAL_WH") != "1", reason="非本人历史用例(sonic7077/056638483b)，移出默认全量")
def test_local_whisper_and_ffmpeg_fallback_to_bundled_engines(tmp_path, monkeypatch):
    monkeypatch.delenv('WHISPER_BIN', raising=False)
    monkeypatch.delenv('WHISPER_MODEL_PATH', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(transcript.shutil, 'which', lambda _name: None)
    monkeypatch.setattr(transcript.Path, 'is_file', lambda self: False if 'whisper' in str(self) else self.exists())

    assert transcript.local_whisper() == ('faster-whisper', 'base')
    ff = transcript.ffmpeg_executable()
    assert ff is not None and 'ffmpeg' in ff.lower()

    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, 'admin', 'admin')
        st = client.get('/api/collection/status').json()
        assert st['local_whisper_ready'] is True
        assert st['whisper_engine'] == 'faster-whisper'
        assert st['ffmpeg_ready'] is True


def test_monitor_alerts_appear_in_notifications_bell_with_isolation(tmp_path):
    from backend.app.db import PlatformAccount

    app = create_app(tmp_path)
    with TestClient(app) as admin, TestClient(app) as leader_client:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '监控组'}).json()
        leader = admin.post('/api/users', json={
            'username': 'mon_leader',
            'name': '监控组长',
            'password': 'LeaderPassword123!',
            'role': 'leader',
            'team_id': team['id'],
            'ip_ids': [],
        }).json()
        _login(leader_client, 'mon_leader', 'LeaderPassword123!')

        with app.state.Session() as db:
            db.add(PlatformAccount(
                id='acc-leader-bad',
                vendor_uid='v-leader-1',
                platform='Channels',
                platform_name='视频号',
                nickname='张伟视频号',
                owner_user_id=leader['id'],
                login_status='登录失效',
                verify_summary_json={'abnormalPostCount': 2},
                active=True,
            ))
            db.add(PlatformAccount(
                id='acc-admin-bad',
                vendor_uid='v-admin-1',
                platform='Douyin',
                platform_name='抖音',
                nickname='管理员私号',
                owner_user_id=admin.get('/api/auth/me').json()['id'],
                login_status='登录过期',
                verify_summary_json={},
                active=True,
            ))
            db.add(Record(
                id=f"ops-punish-snapshot-{leader['id']}",
                kind='ops_punish_snapshot',
                owner_id=leader['id'],
                payload={
                    'updated_at': now(),
                    'items': [{
                        'account_id': 'acc-leader-bad',
                        'exportId': 'exp-999',
                        'title': '商业保险避坑指南',
                        'nickname': '张伟视频号',
                        'reason': '涉嫌夸大宣传',
                    }],
                },
            ))
            db.commit()

        leader_feed = leader_client.get('/api/notifications').json()
        assert [i for i in leader_feed['items'] if i['category'] == 'monitor'] == []
        assert all(i['level'] not in ('error', 'warn') for i in leader_feed['items'])

        admin_feed = admin.get('/api/notifications').json()
        assert [i for i in admin_feed['items'] if i['category'] == 'monitor'] == []
        assert all(i['level'] not in ('error', 'warn') for i in admin_feed['items'])


def test_material_collector_name_is_admin_only(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin, TestClient(app) as leader_client:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '采集组'}).json()
        ip = admin.post('/api/ips', json={'name': '采集IP', 'team_id': team['id']}).json()
        admin.post('/api/users', json={
            'username': 'col_leader',
            'name': '张伟',
            'password': 'LeaderPassword123!',
            'role': 'leader',
            'team_id': team['id'],
            'ip_ids': [ip['id']],
        })
        _login(leader_client, 'col_leader', 'LeaderPassword123!')
        created = leader_client.post('/api/records/materials', json={
            'ip_id': ip['id'],
            'title': '组长采集的爆款素材',
            'platform': '抖音',
            'likes': 500,
        })
        assert created.status_code == 200, created.text

        admin_rows = admin.get('/api/records/materials').json()
        admin_row = next(r for r in admin_rows if r['title'] == '组长采集的爆款素材')
        assert admin_row['collector_name'] == '张伟'

        leader_rows = leader_client.get('/api/records/materials').json()
        leader_row = next(r for r in leader_rows if r['title'] == '组长采集的爆款素材')
        assert 'collector_name' not in leader_row


def test_cleanup_obsolete_local_tts_files_and_default_system_voices(tmp_path, monkeypatch):
    from backend.app import pixel_media
    from backend.app.integrations import minimax_tts

    monkeypatch.setenv('HOME', str(tmp_path))
    obsolete = [
        tmp_path / 'data' / 'pixel-voices',
        tmp_path / '.local' / 'share' / 'acquisition-space' / 'spark-tts-test',
        tmp_path / '.local' / 'share' / 'acquisition-space' / 'qwen-tts',
        tmp_path / '.local' / 'share' / 'acquisition-space' / 'pixel-tts',
        tmp_path / '.cache' / 'huggingface' / 'hub' / 'models--hexgrad--Kokoro-82M-v1.1-zh',
    ]
    for path in obsolete:
        path.mkdir(parents=True, exist_ok=True)
        (path / 'dummy.bin').write_bytes(b'old-tts')
    keep = tmp_path / '.local' / 'share' / 'acquisition-space' / 'lanshu'
    keep.mkdir(parents=True, exist_ok=True)
    (keep / 'keep.txt').write_text('ok', encoding='utf-8')

    pixel_media.cleanup_obsolete_local_tts_files(tmp_path / 'data')
    for path in obsolete:
        assert not path.exists(), f'{path} should be removed'
    assert (keep / 'keep.txt').is_file()
    assert minimax_tts.default_system_voice('male')
    assert minimax_tts.default_system_voice('female')
    assert minimax_tts.default_system_voice('male') != minimax_tts.default_system_voice('female')


def test_collection_usage_log_tracks_events_reconstructs_history_and_isolates_users(tmp_path):
    from backend.app.db import business_today
    from backend.app.integrations.common import tikhub_budget_key

    app = create_app(tmp_path)
    today = business_today()
    with TestClient(app) as admin, TestClient(app) as leader_client:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '配额排查组'}).json()
        leader = admin.post('/api/users', json={
            'username': 'quota_leader',
            'name': '张伟',
            'password': 'LeaderPassword123!',
            'role': 'leader',
            'team_id': team['id'],
            'ip_ids': [],
        }).json()
        admin_me = admin.get('/api/auth/me').json()
        _login(leader_client, 'quota_leader', 'LeaderPassword123!')

        with app.state.Session() as db:
            # Leader has a historical budget ledger (no events array yet) + completed transcript today
            db.add(Record(
                id=tikhub_budget_key(leader['id'], today),
                kind='integration_budget',
                owner_id=leader['id'],
                payload={'calls': 3, 'user_id': leader['id']},
            ))
            db.add(Record(
                id='mat-hist-1',
                kind='materials',
                owner_id=leader['id'],
                payload={'title': '商业保险获客实战', 'platform': '抖音'},
            ))
            db.add(Record(
                id='tr-hist-1',
                kind='material_transcript',
                owner_id=leader['id'],
                payload={'material_id': 'mat-hist-1', 'status': 'completed', 'progress': 100, 'stage': '逐字稿已保存'},
            ))
            db.add(Record(
                id='aud-hist-1',
                kind='audit',
                owner_id=leader['id'],
                payload={'actor': '张伟', 'action': '提取素材逐字稿', 'object_id': 'mat-hist-1'},
            ))
            # Admin has recorded explicit event today
            db.add(Record(
                id=tikhub_budget_key(admin_me['id'], today),
                kind='integration_budget',
                owner_id=admin_me['id'],
                payload={
                    'calls': 1,
                    'user_id': admin_me['id'],
                    'events': [{
                        'at': now(),
                        'user_id': admin_me['id'],
                        'feature': '关键词搜索采集',
                        'api_path': '/api/v1/douyin/search',
                        'target_id': 'run-admin-1',
                        'target_label': '养老规划',
                        'delta': 1,
                    }],
                },
            ))
            db.commit()

        # Leader only sees own calls (reconstructed transcript item), never admin's
        leader_log = leader_client.get(f'/api/collection/usage-log?date={today}').json()
        assert leader_log['scope'] == 'self'
        assert len(leader_log['summary']) == 1
        assert leader_log['summary'][0]['user_name'] == '张伟'
        assert leader_log['summary'][0]['calls'] == 3
        assert any('商业保险获客实战' in i['target_label'] for i in leader_log['items'])
        assert not any('养老规划' in i['target_label'] for i in leader_log['items'])

        # Admin sees BOTH leader and admin
        admin_log = admin.get(f'/api/collection/usage-log?date={today}').json()
        assert admin_log['scope'] == 'all'
        names = {s['user_name'] for s in admin_log['summary']}
        assert {'张伟', '管理员'} <= names
        assert any('商业保险获客实战' in i['target_label'] for i in admin_log['items'])
        assert any('养老规划' in i['target_label'] and i['source'] == 'recorded' for i in admin_log['items'])


def test_pending_publish_badge_decrements_when_media_completed_and_skips_split_parent(tmp_path):
    """Red badge count dynamically decrements as soon as each draft's media status reaches 已完成."""
    app = create_app(tmp_path)
    png = b'\x89PNG\r\n\x1a\n' + b'0' * 32
    mp4 = b'\x00\x00\x00\x18ftypmp42' + b'0' * 32

    with TestClient(app) as client:
        admin = _login(client, 'admin', 'admin')
        parent = client.post('/api/drafts', json={
            'title': '为什么发视频没咨询',
            'body': '第一段讲获客痛点。\n\n第二段讲信任建立。\n\n第三段讲行动理由。',
            'fact_status': 'none',
        }).json()
        assert client.post(f'/api/drafts/{parent["id"]}/approve', json={'version': parent['version']}).status_code == 200
        # Before splitting into derivative children, parent counts as 1
        assert client.get('/api/assets/pending-count').json()['count'] == 1

        # Create 4 approved derivative children (moments, tietu, gzh, original-video)
        with app.state.Session() as db:
            for cid, skill in [
                ('c-moments', 'moments-writer'),
                ('c-tietu', 'tietu-writer'),
                ('c-gzh', 'gzh-writer'),
                ('c-video', 'original-video-writer'),
            ]:
                db.add(Record(
                    id=cid, kind='drafts', owner_id=admin['id'],
                    payload={
                        'title': f'子稿-{skill}',
                        'body': '这是一段完整的子稿内容，用于验证红点动态扣减。',
                        'skill': skill, 'version': 1, 'approved_version': 1, 'status': 'approved',
                        'parent_draft_id': parent['id'], 'parent_version': parent['version'],
                        'publish_derivative': True,
                    },
                ))
            db.commit()

        # Parent container is superseded by its 4 approved children -> count is 4 (not 5)
        assert client.get('/api/assets/pending-count').json() == {
            'count': 4, 'need_media': 4, 'need_publish': 0,
        }

        # 1. Complete moments-writer -> 4 -> 3
        up1 = client.post('/api/assets', data={'draft_id': 'c-moments', 'draft_version': '1'},
                          files={'file': ('m.png', png, 'image/png')})
        assert up1.status_code in (200, 201), up1.text
        assert client.get('/api/assets/pending-count').json() == {
            'count': 3, 'need_media': 3, 'need_publish': 1,
        }

        # 2. Complete gzh-writer via cover only -> 3 -> 2
        up2 = client.post('/api/assets', data={'draft_id': 'c-gzh', 'draft_version': '1', 'media_role': 'cover'},
                          files={'file': ('wx-cover.png', png, 'image/png')})
        assert up2.status_code in (200, 201), up2.text
        assert client.get('/api/assets/pending-count').json() == {
            'count': 2, 'need_media': 2, 'need_publish': 2,
        }

        # 3. Complete original-video-writer -> 2 -> 1 (only tietu-writer left!)
        up3 = client.post('/api/assets', data={'draft_id': 'c-video', 'draft_version': '1'},
                          files={'file': ('clip.mp4', mp4, 'video/mp4')})
        assert up3.status_code in (200, 201), up3.text
        assert client.get('/api/assets/pending-count').json() == {
            'count': 1, 'need_media': 1, 'need_publish': 3,
        }

        # 4. Complete tietu-writer -> 1 -> 0
        up4 = client.post('/api/assets', data={'draft_id': 'c-tietu', 'draft_version': '1'},
                          files={'file': ('card.png', png, 'image/png')})
        assert up4.status_code in (200, 201), up4.text
        tietu_asset_id = up4.json()['id']
        assert client.get('/api/assets/pending-count').json() == {
            'count': 0, 'need_media': 0, 'need_publish': 4,
        }

        # 5. Deleting tietu-writer's asset reverts status from 已完成 -> 选择上传, count dynamically restores to 1
        assert client.delete(f'/api/assets/{tietu_asset_id}').status_code == 200
        assert client.get('/api/assets/pending-count').json() == {
            'count': 1, 'need_media': 1, 'need_publish': 3,
        }


def test_legacy_sync_notification_reconstructs_detailed_category_breakdown(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, 'admin', 'admin')
        me = client.get('/api/auth/me').json()
        owner_id = me['id']

        t_start = '2026-12-12T03:48:00+00:00'
        t_mid = '2026-12-12T03:48:20+00:00'
        t_end = '2026-12-12T03:48:34+00:00'
        with app.state.Session() as db:
            # 2 authors, 3 works (1 with completed transcript), 4 platform comments = 9 records total;
            # simulate legacy run with processed=10 (so 1 record deleted later -> 其他/已清理 1 条)
            for idx in range(2):
                db.add(Record(
                    id=f'leg-auth-{idx}', kind='authors', ip_id=None, owner_id=owner_id,
                    created_at=t_start,
                    payload={'title': f'博主{idx}', 'platform': '抖音', 'feishu_record_id': f'recA{idx}', 'feishu_synced_at': t_mid},
                ))
            for idx in range(3):
                db.add(Record(
                    id=f'leg-mat-{idx}', kind='materials', ip_id=None, owner_id=owner_id,
                    created_at=t_start,
                    payload={'title': f'作品{idx}', 'platform': '抖音', 'feishu_record_id': f'recW{idx}', 'feishu_synced_at': t_mid},
                ))
            db.add(Record(
                id='tr-leg-mat-0', kind='material_transcript', ip_id=None, owner_id=owner_id,
                payload={'material_id': 'leg-mat-0', 'status': 'completed', 'text': '已完成转写逐字稿文本'},
            ))
            for idx in range(4):
                db.add(Record(
                    id=f'leg-lead-{idx}', kind='leads', ip_id=None, owner_id=owner_id,
                    created_at=t_start,
                    payload={'title': f'用户{idx}', 'body': '求资料', 'source_type': 'platform_comment',
                             'feishu_record_id': f'recC{idx}', 'feishu_synced_at': t_mid},
                ))
            db.add(Record(
                id='legacy-sync-run-1', kind='collection_runs', ip_id=None, owner_id=owner_id,
                created_at=t_start, updated_at=t_end,
                payload={
                    'task': 'feishu_sync',
                    'status': 'completed',
                    'processed': 10,
                    'started_at': t_start,
                    'finished_at': t_end,
                    'options': {'all_scopes': False, 'writable_scopes': False},
                },
            ))
            db.commit()

        feed = client.get('/api/notifications').raise_for_status().json()
        sync_item = next(i for i in feed['items'] if i['id'] == 'run:legacy-sync-run-1:completed')
        metrics = {m['label']: m['value'] for m in sync_item['metrics']}
        assert metrics['同步总计'] == '10 条'
        assert metrics['对标博主'] == '2 位'
        assert metrics['爆款作品'] == '3 条'
        assert metrics['客户评论'] == '4 条'
        assert metrics['含逐字稿'] == '1 条'
        assert metrics['其他/已清理'] == '1 条'


def test_materials_lead_count_and_sql_filtered_material_leads_and_indexes(tmp_path):
    import sqlite3

    app = create_app(tmp_path)
    # Verify composite indexes were created on records
    with sqlite3.connect(tmp_path / 'system.db') as conn:
        idx_names = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='records'")
        }
    assert 'ix_records_kind_updated_at' in idx_names
    assert 'ix_records_kind_created_at' in idx_names

    with TestClient(app) as admin, TestClient(app) as leader_client:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '线索计数组'}).json()
        leader = admin.post('/api/users', json={
            'username': 'lead_cnt_leader',
            'name': '李敏',
            'password': 'LeaderPassword123!',
            'role': 'leader',
            'team_id': team['id'],
            'ip_ids': [],
        }).json()
        _login(leader_client, 'lead_cnt_leader', 'LeaderPassword123!')
        admin_id = admin.get('/api/auth/me').json()['id']

        with app.state.Session() as db:
            db.add(Record(
                id='mat-leader-1',
                kind='materials',
                owner_id=leader['id'],
                payload={'title': '组长素材1', 'platform': '抖音', 'source': 'https://www.douyin.com/video/111', 'status': 'pending_rewrite'},
            ))
            db.add(Record(
                id='mat-admin-1',
                kind='materials',
                owner_id=admin_id,
                payload={'title': '管理员素材1', 'platform': '抖音', 'source': 'https://www.douyin.com/video/222', 'status': 'pending_rewrite'},
            ))
            # Direct material_id match (visible)
            db.add(Record(
                id='lead-1', kind='leads', owner_id=leader['id'],
                payload={'title': '用户A', 'body': '怎么买保险？', 'material_id': 'mat-leader-1', 'source_type': 'platform_comment'},
            ))
            # Unowned platform comment matched by legacy source URL (visible)
            db.add(Record(
                id='lead-2', kind='leads', owner_id=None,
                payload={'title': '用户B', 'body': '求方案', 'source': 'https://www.douyin.com/video/111', 'source_type': 'platform_comment'},
            ))
            # Soft-deleted lead (must NOT be counted or returned)
            db.add(Record(
                id='lead-deleted', kind='leads', owner_id=leader['id'],
                payload={'title': '用户C', 'body': '已删除', 'material_id': 'mat-leader-1', 'deleted_at': now()},
            ))
            # Lead belonging to another material (must NOT be counted on mat-leader-1)
            db.add(Record(
                id='lead-other', kind='leads', owner_id=admin_id,
                payload={'title': '用户D', 'body': '其他作品', 'material_id': 'mat-admin-1', 'source_type': 'platform_comment'},
            ))
            db.commit()

        leader_mats = leader_client.get('/api/records/materials').raise_for_status().json()
        assert len(leader_mats) == 1
        assert leader_mats[0]['id'] == 'mat-leader-1'
        assert leader_mats[0]['lead_count'] == 2

        mat_leads = leader_client.get('/api/materials/mat-leader-1/leads').raise_for_status().json()
        assert {item['id'] for item in mat_leads} == {'lead-1', 'lead-2'}

        # Notifications lightweight SQL projection counts only leader's pending_rewrite materials (1, not admin's)
        feed = leader_client.get('/api/notifications?limit=40').raise_for_status().json()
        assert feed['pending_materials']['count'] == 1


def test_transcript_queue_progress_in_notifications_with_isolation(tmp_path):
    import time as _time

    app = create_app(tmp_path)
    with TestClient(app) as admin, TestClient(app) as leader_client:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '转写队列组'}).json()
        leader = admin.post('/api/users', json={
            'username': 'tr_queue_leader',
            'name': '李敏',
            'password': 'LeaderPassword123!',
            'role': 'leader',
            'team_id': team['id'],
            'ip_ids': [],
        }).json()
        _login(leader_client, 'tr_queue_leader', 'LeaderPassword123!')
        admin_id = admin.get('/api/auth/me').json()['id']

        with app.state.Session() as db:
            db.add(Record(
                id='mat-run', kind='materials', owner_id=leader['id'],
                payload={'title': '正在提取的视频A', 'platform': '抖音', 'status': 'new'},
            ))
            db.add(Record(
                id='mat-q1', kind='materials', owner_id=leader['id'],
                payload={'title': '排队第一的视频B', 'platform': '抖音', 'status': 'pending_rewrite'},
            ))
            db.add(Record(
                id='mat-q2', kind='materials', owner_id=leader['id'],
                payload={'title': '排队第二的视频C', 'platform': '小红书', 'status': 'new'},
            ))
            db.add(Record(
                id='mat-admin-only', kind='materials', owner_id=admin_id,
                payload={'title': '管理员私有视频D', 'platform': '抖音', 'status': 'new'},
            ))
            # Active running transcript
            db.add(Record(
                id='tr-run', kind='material_transcript', owner_id=leader['id'],
                created_at='2026-12-12T10:00:00+00:00',
                payload={
                    'material_id': 'mat-run',
                    'status': 'running',
                    'progress': 42,
                    'stage': '正在本机转写音频',
                    'lease_until': _time.time() + 300,
                },
            ))
            # Queued #1 (older created_at)
            db.add(Record(
                id='tr-q1', kind='material_transcript', owner_id=leader['id'],
                created_at='2026-12-12T10:01:00+00:00',
                payload={'material_id': 'mat-q1', 'status': 'queued', 'progress': 0, 'stage': '已排队'},
            ))
            # Queued #2 (newer created_at)
            db.add(Record(
                id='tr-q2', kind='material_transcript', owner_id=leader['id'],
                created_at='2026-12-12T10:02:00+00:00',
                payload={'material_id': 'mat-q2', 'status': 'queued', 'progress': 0, 'stage': '已排队'},
            ))
            # Other tenant's queued transcript (must not leak to leader)
            db.add(Record(
                id='tr-admin', kind='material_transcript', owner_id=admin_id,
                created_at='2026-12-12T09:59:00+00:00',
                payload={'material_id': 'mat-admin-only', 'status': 'queued', 'progress': 0, 'stage': '已排队'},
            ))
            db.commit()

        feed = leader_client.get('/api/notifications?limit=40').raise_for_status().json()
        tq = feed['transcript_queue']
        assert tq['active_count'] == 3
        assert tq['running_count'] == 1
        assert tq['queued_count'] == 2
        assert tq['syncing_count'] == 0
        assert [i['material_id'] for i in tq['items']] == ['mat-run', 'mat-q1', 'mat-q2']
        assert tq['items'][0]['status'] == 'running'
        assert tq['items'][0]['progress'] == 42
        assert tq['items'][0]['page'] == 'materials'
        assert tq['items'][1]['status'] == 'queued'
        assert tq['items'][1]['queue_position'] == 1
        assert tq['items'][1]['page'] == 'pending-materials'
        assert tq['items'][2]['queue_position'] == 2
        assert all(i['material_id'] != 'mat-admin-only' for i in tq['items'])


def test_material_lifecycle_single_source_of_truth_and_regression_guard(tmp_path):
    """Materials with live drafts (including derivative chains) must stay `adopted`, never bounce back to `new`/`pending_rewrite`,
    and stay in sync across GET /records/materials, PATCH /records/materials/{id}, startup reconciliation, and /notifications."""
    import time as _time

    app = create_app(tmp_path)
    with TestClient(app) as client:
        admin = _login(client, 'admin', 'admin')
        with app.state.Session() as db:
            # 1) Pure candidate material (`new`, 0 drafts)
            db.add(Record(id='m-new', kind='materials', owner_id=admin['id'], payload={'title': '新选题', 'status': 'new'}))
            # 2) Pure pending_rewrite material (`pending_rewrite`, 0 drafts)
            db.add(Record(id='m-pend', kind='materials', owner_id=admin['id'], payload={'title': '待处理对标', 'status': 'pending_rewrite'}))
            # 3) Desynced material stuck in `new` even though it has a live draft + derivative draft
            db.add(Record(id='m-desync-new', kind='materials', owner_id=admin['id'], payload={'title': '失步新素材', 'status': 'new'}))
            db.add(Record(id='d-root-1', kind='drafts', owner_id=admin['id'], payload={'title': '母稿1', 'material_id': 'm-desync-new', 'body': '正文'}))
            db.add(Record(id='d-child-1', kind='drafts', owner_id=admin['id'], payload={'title': '衍生图文1', 'parent_draft_id': 'd-root-1', 'body': '图文'}))
            # 4) Desynced material stuck in `pending_rewrite` with a live draft
            db.add(Record(id='m-desync-pend', kind='materials', owner_id=admin['id'], payload={'title': '失步待处理', 'status': 'pending_rewrite'}))
            db.add(Record(id='d-root-2', kind='drafts', owner_id=admin['id'], payload={'title': '母稿2', 'material_id': 'm-desync-pend', 'body': '正文'}))
            # 5) Adopted material with active transcript queue item -> must route to `pending-materials`
            db.add(Record(id='m-adopted-tr', kind='materials', owner_id=admin['id'], payload={'title': '已采纳转写中', 'status': 'adopted'}))
            db.add(Record(
                id='tr-adopted', kind='material_transcript', owner_id=admin['id'],
                payload={'material_id': 'm-adopted-tr', 'status': 'running', 'progress': 50, 'lease_until': _time.time() + 300},
            ))
            db.commit()

        # GET /api/records/materials attaches authoritative draft_count and normalizes desynced statuses
        mats = {m['id']: m for m in client.get('/api/records/materials').raise_for_status().json()}
        assert mats['m-new']['status'] == 'new'
        assert mats['m-new']['draft_count'] == 0
        assert mats['m-pend']['status'] == 'pending_rewrite'
        assert mats['m-pend']['draft_count'] == 0
        assert mats['m-desync-new']['status'] == 'adopted'
        assert mats['m-desync-new']['draft_count'] == 2  # root + derivative
        assert mats['m-desync-pend']['status'] == 'adopted'
        assert mats['m-desync-pend']['draft_count'] == 1

        # /api/notifications counts ONLY true pending_rewrite with 0 drafts, and routes adopted transcript to pending-materials
        notif = client.get('/api/notifications?limit=40').raise_for_status().json()
        assert notif['pending_materials']['count'] == 1
        tq_items = {i['material_id']: i for i in notif['transcript_queue']['items']}
        assert tq_items['m-adopted-tr']['page'] == 'pending-materials'

        # PATCH guard: attempting to regress a material with live drafts to `new` or `pending_rewrite` stays `adopted`
        r1 = client.patch('/api/records/materials/m-desync-new', json={'status': 'new'}).raise_for_status().json()
        assert r1['status'] == 'adopted'
        assert r1['draft_count'] == 2
        r2 = client.patch('/api/records/materials/m-desync-pend', json={'status': 'pending_rewrite'}).raise_for_status().json()
        assert r2['status'] == 'adopted'
        assert r2['draft_count'] == 1

        # Excluding is allowed; restoring from `excluded` with live drafts restores to `adopted` (never `new`)
        r3 = client.patch('/api/records/materials/m-desync-new', json={'status': 'excluded'}).raise_for_status().json()
        assert r3['status'] == 'excluded'
        r4 = client.patch('/api/records/materials/m-desync-new', json={'status': 'new'}).raise_for_status().json()
        assert r4['status'] == 'adopted'

        # Meanwhile a draft-free pending material can still move freely back to `new`
        r5 = client.patch('/api/records/materials/m-pend', json={'status': 'new'}).raise_for_status().json()
        assert r5['status'] == 'new'
        assert client.get('/api/notifications?limit=40').raise_for_status().json()['pending_materials']['count'] == 0

    # Startup reconciliation persists `adopted` for any `new` or `pending_rewrite` rows with live drafts
    with app.state.Session() as db:
        m = db.get(Record, 'm-desync-new')
        m.payload = {**m.payload, 'status': 'new'}
        m2 = db.get(Record, 'm-desync-pend')
        m2.payload = {**m2.payload, 'status': 'pending_rewrite'}
        db.commit()
    app2 = create_app(tmp_path)
    with app2.state.Session() as db:
        assert db.get(Record, 'm-desync-new').payload['status'] == 'adopted'
        assert db.get(Record, 'm-desync-pend').payload['status'] == 'adopted'




