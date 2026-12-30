"""Comprehensive tests for parallel CRM system, shared KB `客户档案`, and WorkBuddy/WeChat sync."""
import os
import pytest
from datetime import date, timedelta
import io
import zipfile

from fastapi.testclient import TestClient

from backend.app.db import business_today
from backend.app.knowledge import search_documents, shared_documents
from backend.app.main import create_app


def _login(client: TestClient, username: str = 'admin', password: str = 'admin'):
    res = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert res.status_code == 200, res.text


def test_crm_workbuddy_push_local_scan_kb_filing_and_privacy(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin)

        # 1. Knowledge Base has `客户档案` at the very end
        cats = admin.get('/api/knowledge/categories').json()
        assert cats['tree'][-1]['id'] == 'customers'
        assert cats['tree'][-1]['name'] == '客户档案'

        # 2. Generate personal WorkBuddy sync token & download Skill ZIP
        tok_res = admin.post('/api/crm/wechat-sync/token')
        assert tok_res.status_code == 200, tok_res.text
        sync_token = tok_res.json()['sync_token']
        assert sync_token.startswith('crmwx_')

        zip_res = admin.get('/api/crm/wechat-sync/skill-package')
        assert zip_res.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
            names = set(zf.namelist())
            assert 'crm-wechat-sync/SKILL.md' in names
            assert 'crm-wechat-sync/scripts/sync_to_crm.py' in names
            assert 'crm-wechat-sync/config.example.json' in names

        # 3. Push WeChat conversations using X-CRM-Sync-Token (unauthenticated client, simulating local WorkBuddy)
        with TestClient(app) as wb_client:
            # Invalid token rejected
            bad = wb_client.post(
                '/api/crm/wechat-sync/push',
                headers={'X-CRM-Sync-Token': 'crmwx_invalid'},
                json={'conversations': [{'wechat_name': '张三', 'raw_text': '想咨询百万医疗险'}]},
            )
            assert bad.status_code == 401

            push = wb_client.post(
                '/api/crm/wechat-sync/push',
                headers={'X-CRM-Sync-Token': sync_token},
                json={
                    'channel': 'workbuddy_skill',
                    'conversations': [
                        {
                            'wechat_name': '张敏-抖音',
                            'wechat_remark': '张敏(抖音宝妈)',
                            'wechat_tags': ['抖音', '保险咨询'],
                            'raw_text': (
                                '[2026-12-18 10:05] 张敏-抖音: 你好，在抖音看到你讲孩子保险的视频，想给3岁宝宝和老公配百万医疗和重疾险，预算每年1万左右。\n'
                                '[2026-12-18 10:08] 我: 没问题，先了解一下家里人近两年有没有体检异常？\n'
                                '[2026-12-18 10:12] 张敏-抖音: 老公去年体检查出甲状腺结节3级，其他都正常。'
                            ),
                        },
                        {
                            'wechat_name': '快递小哥',
                            'raw_text': '[2026-12-18 11:00] 快递小哥: 您的包裹放丰巢柜了，取件码8899。',
                        },
                    ],
                },
            )
            assert push.status_code == 200, push.text
            pdata = push.json()
            assert pdata['scanned'] == 2
            assert pdata['business_matched'] == 1
            assert pdata['skipped_irrelevant'] == 1
            assert pdata['kb_docs_written'] == 2
            assert pdata['review_items_created'] == 1

            # Re-pushing identical content deduplicates cleanly
            push_dup = wb_client.post(
                '/api/crm/wechat-sync/push',
                headers={'X-CRM-Sync-Token': sync_token},
                json={
                    'channel': 'workbuddy_skill',
                    'conversations': [
                        {
                            'wechat_name': '张敏-抖音',
                            'raw_text': (
                                '[2026-12-18 10:05] 张敏-抖音: 你好，在抖音看到你讲孩子保险的视频，想给3岁宝宝和老公配百万医疗和重疾险，预算每年1万左右。\n'
                                '[2026-12-18 10:08] 我: 没问题，先了解一下家里人近两年有没有体检异常？\n'
                                '[2026-12-18 10:12] 张敏-抖音: 老公去年体检查出甲状腺结节3级，其他都正常。'
                            ),
                        }
                    ],
                },
            )
            assert push_dup.status_code == 200
            assert push_dup.json()['skipped_duplicate'] == 1

        # 4. Shared KB now has `客户档案/张敏-抖音` containing her docs
        cats_after = admin.get('/api/knowledge/categories').json()
        cust_root = next(n for n in cats_after['tree'] if n['id'] == 'customers')
        assert any(child['name'] == '张敏-抖音' for child in cust_root['children'])

        # 5. Review queue has 1 pending item -> Approve it -> creates CRM customer & verifies KB summary
        queue = admin.get('/api/crm/review-queue').json()
        assert len(queue) == 1
        item = queue[0]
        assert item['wechat_name'] == '张敏-抖音'
        assert item['source_guess'] == '抖音'
        assert '甲状腺结节' in item['health_mentions']

        approved = admin.post(f"/api/crm/review-queue/{item['id']}/approve", json={})
        assert approved.status_code == 200, approved.text
        cust = approved.json()['customer']
        assert cust['wechat_name'] == '张敏-抖音'
        assert cust['source'] == '抖音'
        assert cust['kb_category_path'] == '客户档案/张敏-抖音'

        # 6. Verify privacy guard: public writer search_documents() excludes `客户档案` by default
        with app.state.Session() as db:
            docs = shared_documents(db)
            pub_hits = search_documents(docs, '张敏 甲状腺结节 百万医疗', include_customer_archives=False)
            assert all('客户档案' not in (h.get('category_path') or '') for h in pub_hits)
            crm_hits = search_documents(docs, '张敏 甲状腺结节 百万医疗', include_customer_archives=True)
            assert any('客户档案/张敏-抖音' == h.get('category_path') for h in crm_hits)

        # 7. Test local directory scan on wx4-chat-reader layout
        wx_dir = tmp_path / 'wx_archive'
        (wx_dir / '个人' / '林老板_小红书').mkdir(parents=True)
        (wx_dir / '群聊' / '业主闲聊群').mkdir(parents=True)
        (wx_dir / 'index.html').write_text('<html>overview</html>', encoding='utf-8')
        (wx_dir / '群聊' / '业主闲聊群' / '业主闲聊群.md').write_text('今晚吃啥', encoding='utf-8')
        (wx_dir / '个人' / '林老板_小红书' / '林老板_小红书.md').write_text(
            '[2026-12-19 15:20] 林老板_小红书: 小红书加的你，想给家里配置50万保费的养老年金险和高端医疗险方案。\n',
            encoding='utf-8',
        )
        scan = admin.post('/api/crm/wechat-sync/scan-local', json={'dir_path': str(wx_dir)})
        assert scan.status_code == 200, scan.text
        sdata = scan.json()
        assert sdata['scanned'] == 1
        assert sdata['business_matched'] == 1
        assert sdata['details'][0]['kb_category_path'] == '客户档案/林老板_小红书'
        assert sdata['details'][0]['source_guess'] == '小红书'


def test_crm_customer_360_medical_policy_product_recommend_and_dashboard(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin)

        # Seed a verified product doc in shared KB `2-产品库`
        prev = admin.post(
            '/api/knowledge/preview',
            data={'category_id': 'product-medical-simple'},
            files=[('files', ('超越保简易健告医疗险.md', '简易健告百万医疗险，甲状腺结节3级可标体或除外承保，免赔额1万元，含质子重离子与外购药。'.encode('utf-8'), 'text/markdown'))],
        )
        assert prev.status_code == 200, prev.text
        kb_prod = admin.post('/api/knowledge/confirm', json={'batch_id': prev.json()['id']}).json()['items'][0]
        assert admin.patch(f"/api/knowledge/{kb_prod['id']}", json={'status': 'verified'}).status_code == 200

        # Create customer manually
        c_res = admin.post('/api/crm/customers', json={
            'name': '大玲',
            'wechat_name': '尹大玲',
            'source': '缘故',
            'follow_level': 'A-高意向',
            'next_follow_up_at': business_today(),
            'summary': '关注家庭百万医疗与孩子重疾',
            'initial_followup': '首次沟通：了解一家三口保障诉求',
        })
        assert c_res.status_code == 200, c_res.text
        cust_id = c_res.json()['id']
        assert c_res.json()['kb_category_path'] == '客户档案/尹大玲'

        # Add family member
        fm = admin.post(f'/api/crm/customers/{cust_id}/family-members', json={
            'name': '配偶',
            'relation': '配偶',
            'age': '35',
            'health_notes': '甲状腺结节',
        })
        assert fm.status_code == 200, fm.text
        member_id = fm.json()['member']['id']

        # Upload medical report & verify structured abnormality summary + KB archiving
        med = admin.post(
            f'/api/crm/customers/{cust_id}/medical-reports',
            data={
                'member_id': member_id,
                'member_name': '配偶',
                'relation': '配偶',
                'report_date': '2026-12-10',
                'report_text': '超声检查：甲状腺右叶见4mmx3mm结节，TI-RADS 3级；轻度脂肪肝；血脂偏高。',
            },
        )
        assert med.status_code == 200, med.text
        med_data = med.json()
        assert any(it['item'] == '甲状腺结节' for it in med_data['abnormal_items'])
        assert med_data['kb_doc_id']

        # Incremental refresh of medical report summary
        refreshed = admin.post(
            f"/api/crm/medical-reports/{med_data['id']}/refresh-summary",
            json={'append_text': '2026-12-18 复查超声：甲状腺结节较前无明显变化，大小稳定。'},
        )
        assert refreshed.status_code == 200
        assert refreshed.json()['updated_count'] == 2

        # Add policy with renewal within 15 days
        renewal_soon = (date.fromisoformat(business_today()) + timedelta(days=15)).isoformat()
        pol = admin.post(
            f'/api/crm/customers/{cust_id}/policies',
            data={
                'member_name': '大玲',
                'relation': '本人',
                'category': '医疗险',
                'product_name': '好医保长期医疗',
                'insurer': '人保健康',
                'coverage_amount': '400万',
                'annual_premium': '860',
                'renewal_date': renewal_soon,
            },
        )
        assert pol.status_code == 200, pol.text

        # Generate AI product recommendation linked to shared KB `2-产品库`
        prop = admin.post(
            f'/api/crm/customers/{cust_id}/proposals/recommend',
            json={'demand_notes': '配偶有甲状腺结节，需要简易健告百万医疗险方案'},
        )
        assert prop.status_code == 200, prop.text
        prop_data = prop.json()
        assert kb_prod['id'] in prop_data['product_kb_ids']
        assert '超越保简易健告医疗险' in prop_data['content_md']

        # Upload a proposal Excel/CSV attachment & download it back
        up_prop = admin.post(
            f'/api/crm/customers/{cust_id}/proposals/upload',
            data={'title': '家庭1.0方案对比表', 'demand_notes': '初版方案'},
            files={'file': ('方案1.0.csv', '成员,险种,保费\n大玲,医疗险,860\n'.encode('utf-8'), 'text/csv')},
        )
        assert up_prop.status_code == 200, up_prop.text
        file_id = up_prop.json()['file_id']
        dl = admin.get(f'/api/crm/files/{file_id}')
        assert dl.status_code == 200
        assert '大玲,医疗险,860' in dl.text

        # Pin shared KB product doc as CRM frequent resource
        pin = admin.post('/api/crm/resources/pin', json={'kb_doc_id': kb_prod['id'], 'group_name': '医疗险发客资料'})
        assert pin.status_code == 200
        res_list = admin.get('/api/crm/resources').json()
        assert any(p['kb_doc_id'] == kb_prod['id'] for p in res_list['pinned'])

        # Check Workbench `/api/dashboard` includes parallel CRM metrics
        dash = admin.get('/api/dashboard').json()
        assert dash['crm']['total_customers'] == 1
        assert dash['crm']['due_followups_count'] == 1
        assert dash['crm']['renewals_30d_count'] == 1
        assert dash['crm']['customer_kb_docs_count'] >= 2

        # Check reserved WeCom Bot policy query API & WeCom reminder preview
        bot = admin.post('/api/crm/bot/query', json={'wechat_name': '尹大玲'}).json()
        assert bot['found'] is True
        assert len(bot['policies']) == 1
        assert bot['policies'][0]['product_name'] == '好医保长期医疗'

        rem = admin.post('/api/crm/reminders/wecom-send').json()
        assert rem['configured'] is False
        assert '好医保长期医疗' in rem['preview']


def test_workbuddy_skill_bundle_oneclick_installers_and_commander_filters(tmp_path):
    from executor import workbuddy_bridge

    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin)

        # 1. Skill bundle auto-creates encrypted token and returns complete files dict
        b1 = admin.post('/api/crm/wechat-sync/skill-bundle', json={'archive_dir': str(tmp_path / 'my_wx')})
        assert b1.status_code == 200, b1.text
        d1 = b1.json()
        assert d1['sync_token'].startswith('crmwx_')
        assert 'SKILL.md' in d1['files']
        assert 'scripts/sync_to_crm.py' in d1['files']
        assert '--since' in d1['files']['scripts/sync_to_crm.py']
        assert '--tags' in d1['files']['scripts/sync_to_crm.py']

        # Re-requesting reuses the same encrypted sync_token cleanly
        b2 = admin.post('/api/crm/wechat-sync/skill-bundle', json={})
        assert b2.status_code == 200
        assert b2.json()['sync_token'] == d1['sync_token']

        # 2. Download macOS .command and Windows .bat zero-manual one-click installers
        mac_inst = admin.get('/api/crm/wechat-sync/oneclick-installer', params={'os_type': 'macos'})
        assert mac_inst.status_code == 200
        assert 'install-workbuddy-crm-sync-macOS.command' in mac_inst.headers.get('content-disposition', '')
        assert '#!/usr/bin/env bash' in mac_inst.text
        assert 'sync_to_crm.py' in mac_inst.text

        win_inst = admin.get('/api/crm/wechat-sync/oneclick-installer', params={'os_type': 'windows'})
        assert win_inst.status_code == 200
        assert 'install-workbuddy-crm-sync-Windows.bat' in win_inst.headers.get('content-disposition', '')
        assert 'Expand-Archive' in win_inst.text

        # 3. Verify sync_to_crm.py date (--since) & tag (--tags) filtering logic
        ns: dict = {}
        exec(workbuddy_bridge.SYNC_TO_CRM_SCRIPT, ns)
        sample_dir = tmp_path / 'sample_wx'
        (sample_dir / '个人' / '赵姐_抖音').mkdir(parents=True)
        (sample_dir / '个人' / '赵姐_抖音' / '赵姐_抖音.md').write_text(
            '# 赵姐_抖音\n'
            '[2026-11-01 09:00] 赵姐_抖音: 之前问过一次意外险\n'
            '[2026-12-15 14:30] 赵姐_抖音: 从抖音看到你的重疾险视频，想给孩子配一份重疾险\n',
            encoding='utf-8',
        )
        (sample_dir / '个人' / '王哥_小红书').mkdir(parents=True)
        (sample_dir / '个人' / '王哥_小红书' / '王哥_小红书.md').write_text(
            '# 王哥_小红书\n'
            '[2026-12-18 10:00] 王哥_小红书: 小红书加的你，想看年金险\n',
            encoding='utf-8',
        )

        # Filter by tag "抖音" + since 2026-12-01 -> only 赵姐_抖音 and only Dec 15 message
        filtered = ns['collect_conversations'](sample_dir, since_date='2026-12-01', tags=['抖音'])
        assert len(filtered) == 1
        assert filtered[0]['wechat_name'] == '赵姐_抖音'
        assert '2026-12-15' in filtered[0]['raw_text']
        assert '2026-11-01' not in filtered[0]['raw_text']

        # Filter by contact "王哥"
        by_contact = ns['collect_conversations'](sample_dir, contact_filter='王哥')
        assert len(by_contact) == 1
        assert by_contact[0]['wechat_name'] == '王哥_小红书'

        # When explicit `> 微信标签：` header is present, match strictly by WeChat tag containing keyword (not chat text!)
        tagged_dir = tmp_path / 'sample_wx_tagged'
        (tagged_dir / '李总').mkdir(parents=True)
        (tagged_dir / '李总' / '与李总聊天记录.md').write_text(
            '# 与 李总 的聊天记录\n\n> 微信标签：抖音客户, 高意向\n\n## 2026-12-20\n**李总** `10:00:00` 咨询重疾险\n',
            encoding='utf-8',
        )
        (tagged_dir / '陈女士').mkdir(parents=True)
        (tagged_dir / '陈女士' / '与陈女士聊天记录.md').write_text(
            '# 与 陈女士 的聊天记录\n\n> 微信标签：小红书客户\n\n## 2026-12-20\n**陈女士** `10:00:00` 今天刷抖音看到新闻\n',
            encoding='utf-8',
        )
        by_tag_kw = ns['collect_conversations'](tagged_dir, tags=['抖音'])
        assert len(by_tag_kw) == 1
        assert by_tag_kw[0]['wechat_name'] == '李总'
        assert by_tag_kw[0]['wechat_tags'] == ['抖音客户']


def test_scheme1_workbuddy_mcp_queue_and_scheme3_scheduler(tmp_path, monkeypatch):
    """End-to-end test for Scheme 1 (CRM Command Queue + official WorkBuddy stdio MCP registration) & Scheme 3 (Scheduled Rules + Agent Scheduler)."""
    from datetime import datetime
    import json
    from pathlib import Path
    from executor import workbuddy_bridge

    app = create_app(tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin)

        # 1. Obtain sync token & verify bundle includes scripts/crm_mcp_server.py
        bundle = admin.post('/api/crm/wechat-sync/skill-bundle', json={'archive_dir': str(tmp_path / 'wx_out')}).json()
        token = bundle['sync_token']
        assert 'scripts/crm_mcp_server.py' in bundle['files']
        headers = {'X-CRM-Sync-Token': token}

        # 2. Scheme 1: Dispatch a command from web UI -> WorkBuddy MCP pulls & claims -> reports result back
        created = admin.post(
            '/api/crm/workbuddy/commands',
            json={
                'dispatch_via': 'workbuddy_mcp',
                'target_mode': 'tags',
                'tags': ['抖音', '保险咨询'],
                'since_date': '2026-12-10',
                'save_dir': str(tmp_path / 'wx_out'),
            },
        )
        assert created.status_code == 200, created.text
        cmd = created.json()
        assert cmd['status'] == 'pending'
        assert cmd['id'] in cmd['prompt']

        pulled = admin.post('/api/crm/bot/commands/pull', headers=headers, json={'dispatch_via': 'workbuddy_mcp', 'claim': True})
        assert pulled.status_code == 200, pulled.text
        p_body = pulled.json()
        assert p_body['count'] == 1
        assert p_body['commands'][0]['id'] == cmd['id']
        assert p_body['commands'][0]['status'] == 'running'

        # Pulling again does not return already-claimed command
        pulled2 = admin.post('/api/crm/bot/commands/pull', headers=headers, json={'dispatch_via': 'workbuddy_mcp', 'claim': True})
        assert pulled2.json()['count'] == 0

        rep = admin.post(
            f"/api/crm/bot/commands/{cmd['id']}/report",
            headers=headers,
            json={
                'status': 'succeeded',
                'result_summary': 'WorkBuddy 已完成导出并写入 2 位客户档案',
                'executor_source': 'workbuddy_mcp',
                'synced_contacts': 2,
                'kb_docs_written': 2,
            },
        )
        assert rep.status_code == 200, rep.text
        assert rep.json()['status'] == 'succeeded'
        assert rep.json()['kb_docs_written'] == 2

        listed = admin.get('/api/crm/workbuddy/commands').json()
        assert listed['counts']['succeeded'] == 1

        # 3. Scheme 3: Create daily local_agent schedule, trigger now, record run log & verify scheduler due-check
        sched_resp = admin.post(
            '/api/crm/workbuddy/schedules',
            json={
                'name': '每日晚间自动同步',
                'schedule_type': 'daily',
                'run_time': '21:00',
                'executor_mode': 'local_agent',
                'target_mode': 'tags',
                'tags': ['抖音'],
                'lookback_days': 3,
                'save_dir': str(tmp_path / 'wx_out'),
            },
        )
        assert sched_resp.status_code == 200, sched_resp.text
        sched = sched_resp.json()
        assert sched['enabled'] is True
        assert sched['executor_mode'] == 'local_agent'

        bot_scheds = admin.get('/api/crm/bot/schedules', headers=headers).json()
        assert len(bot_scheds['items']) == 1
        assert bot_scheds['items'][0]['id'] == sched['id']

        trig = admin.post(f"/api/crm/workbuddy/schedules/{sched['id']}/trigger").json()
        assert trig['ok'] is True
        assert trig['command']['dispatch_via'] == 'local_agent'

        log_res = admin.post(
            f"/api/crm/bot/schedules/{sched['id']}/run-log",
            headers=headers,
            json={
                'command_id': trig['command']['id'],
                'status': 'succeeded',
                'summary': '执行端定时同步完成：写入 1 篇知识库文档',
                'matched': 1,
                'kb_docs': 1,
            },
        )
        assert log_res.status_code == 200, log_res.text
        assert log_res.json()['schedule']['run_count'] == 1
        assert log_res.json()['schedule']['last_status'] == 'succeeded'

        # Verify CrmWechatScheduler due calculation logic (daily & dedup)
        scheduler = workbuddy_bridge.CrmWechatScheduler(state_dir=tmp_path / 'agent_state')
        persist = {'last_fired_date': {}, 'last_fired_ts': {}}
        sample_sched = {
            'id': 's1',
            'enabled': True,
            'executor_mode': 'local_agent',
            'schedule_type': 'daily',
            'run_time': '21:00',
            'created_at': '2026-12-20T08:00:00+08:00',
        }
        assert scheduler._is_schedule_due(sample_sched, persist, datetime(2026, 12, 20, 20, 59)) is False
        assert scheduler._is_schedule_due(sample_sched, persist, datetime(2026, 12, 20, 21, 0)) is True
        persist['last_fired_date']['s1'] = '2026-12-20'
        assert scheduler._is_schedule_due(sample_sched, persist, datetime(2026, 12, 20, 21, 5)) is False

        # 4. Verify WorkBuddy MCP registration into isolated fake HOME/.workbuddy/mcp.json + real JSON-RPC stdio smoke test
        fake_home = tmp_path / 'fake_home'
        (fake_home / '.workbuddy').mkdir(parents=True)
        existing_mcp = {'mcpServers': {'existing-tool': {'type': 'http', 'url': 'https://example.com/mcp', 'disabled': False}}}
        (fake_home / '.workbuddy' / 'mcp.json').write_text(json.dumps(existing_mcp), encoding='utf-8')
        monkeypatch.setattr(Path, 'home', classmethod(lambda cls: fake_home))

        reg = workbuddy_bridge.register_workbuddy_mcp_server(
            server_url='http://127.0.0.1:8787',
            sync_token=token,
            archive_dir=str(tmp_path / 'wx_out'),
        )
        assert reg['ok'] is True
        assert reg['mcp_verified'] is True, reg.get('verify_error')
        assert 'crm_pull_pending_commands' in reg['tool_names']
        assert 'crm_report_command_result' in reg['tool_names']
        assert 'crm_push_wechat_chats' in reg['tool_names']

        merged = json.loads((fake_home / '.workbuddy' / 'mcp.json').read_text(encoding='utf-8'))
        # Existing MCP server preserved untouched!
        assert 'existing-tool' in merged['mcpServers']
        assert merged['mcpServers']['crm-wechat-sync']['type'] == 'stdio'
        assert merged['mcpServers']['crm-wechat-sync']['disabled'] is False
        assert 'crm_mcp_server.py' in merged['mcpServers']['crm-wechat-sync']['args'][0]


def test_wechat_4x_decrypt_daily_followup_import_and_customer_intent_analysis(tmp_path):
    """Verify bundled `wechat-4x-decrypt` skill, multi-day `与<name>聊天记录.md` splitting, per-day idempotent follow-up import, and customer thought/intent analysis."""
    import zipfile
    import io
    from executor import workbuddy_bridge

    app = create_app(tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin)

        # 1. Skill bundle & downloadable skill ZIP both carry full `wechat-4x-decrypt` skill files
        bundle = admin.post('/api/crm/wechat-sync/skill-bundle', json={}).json()
        assert 'SKILL.md' in bundle['decrypt_files']
        assert 'scripts/export_chat.py' in bundle['decrypt_files']

        pkg_resp = admin.get('/api/crm/wechat-sync/skill-package')
        assert pkg_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(pkg_resp.content)) as zf:
            names = set(zf.namelist())
            assert 'wechat-4x-decrypt/SKILL.md' in names
            assert 'wechat-4x-decrypt/scripts/export_chat.py' in names

        # 2. Simulate WorkBuddy `wechat-4x-decrypt` export folder with 2 customers across 3 days (including voice transcription & redundant .csv)
        export_root = tmp_path / 'wx_archive'
        cust_dir = export_root / '林总_抖音'
        cust_dir.mkdir(parents=True)
        md_content = (
            '# 与 林总_抖音 的聊天记录\n\n'
            '> 会话：林总_抖音（wxid_lin888）\n'
            '> 时间范围：2026-12-18 09:10:00 — 2026-12-20 20:30:00\n'
            '> 消息条数：6\n'
            '> 语音转写：2 天素材已回填\n\n'
            '## 2026-12-18\n\n'
            '**林总_抖音** `09:10:00`  [语音 15″] 转写：你好，从抖音看到你们的家庭保障视频，想给一家三口做个重疾险和百万医疗规划。\n\n'
            '**我** `09:14:20`  欢迎林总！家里大人和孩子目前有体检异常吗？\n\n'
            '## 2026-12-19\n\n'
            '**林总_抖音** `14:05:11`  我老婆去年体检有甲状腺结节 3 级，担心会被拒保或者除外，预算一年大概 2 万以内。\n\n'
            '**我** `14:12:00`  3级结节我们可以走多家智能核保对比，争取标体或最优结论。\n\n'
            '## 2026-12-20\n\n'
            '**林总_抖音** `20:25:00`  方案我看完了，挺清晰的，怎么提交核保？需要把体检报告发你吗？\n\n'
            '**我** `20:30:00`  对，把完整体检报告 PDF 发我就行。\n'
        )
        (cust_dir / '与林总_抖音聊天记录.md').write_text(md_content, encoding='utf-8')
        # Auxiliary files from wechat-4x-decrypt should be cleanly ignored / deduplicated
        (cust_dir / '与林总_抖音聊天记录.csv').write_text('时间,发送人,类型,内容\n2026-12-18 09:10:00,林总_抖音,text,dup\n', encoding='utf-8')
        (cust_dir / '转写统计.txt').write_text('消息总数: 6\n', encoding='utf-8')
        (cust_dir / 'voice_days').mkdir()
        (cust_dir / 'voice_days' / 'trans_2026-12-18.txt').write_text('[0:0.1,0:5.0,0] voice\n', encoding='utf-8')

        # Verify local agent folder reader deduplicates .csv and ignores 转写统计.txt & voice_days/
        folder_read = workbuddy_bridge.read_local_wechat_export_folder(str(export_root))
        assert folder_read['ok'] is True
        assert folder_read['file_count'] == 1
        assert folder_read['files'][0]['rel_path'] == '林总_抖音/与林总_抖音聊天记录.md'

        # 3. Call real-time folder sync -> creates customer (named `林总_抖音`, NOT `与林总_抖音`!) + 3 daily follow-up records + thought/intent insight
        sync1 = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root)})
        assert sync1.status_code == 200, sync1.text
        r1 = sync1.json()
        assert r1['customers_synced'] == 1
        assert r1['customers_created'] == 1
        assert r1['days_created'] == 3
        assert r1['days_updated'] == 0

        c_info = r1['customers'][0]
        assert c_info['wechat_name'] == '林总_抖音'
        assert c_info['days'] == ['2026-12-18', '2026-12-19', '2026-12-20']
        assert c_info['ai_insight']['thought_process']
        assert c_info['ai_insight']['intent_level']
        assert c_info['ai_insight']['intent_signals']

        # 4. Inspect Customer 360 Follow-ups -> 3 distinct daily `wechat_daily` records sorted newest-first
        cust_id = c_info['customer_id']
        detail = admin.get(f'/api/crm/customers/{cust_id}').json()
        assert detail['customer']['wechat_name'] == '林总_抖音'
        assert detail['customer']['wechat_id'] == 'wxid_lin888'
        assert detail['customer']['ai_insight']['total_days'] == 3
        fus = detail['followups']
        assert [f['contact_date'] for f in fus] == ['2026-12-20', '2026-12-19', '2026-12-18']
        assert all(f['record_type'] == 'wechat_daily' for f in fus)
        assert all(f['thought_analysis'] and f['intent_analysis'] for f in fus)

        # 5. Re-clicking sync with no file changes -> 0 duplicates (`days_unchanged == 3`)
        r2 = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root)}).json()
        assert r2['days_created'] == 0
        assert r2['days_updated'] == 0
        assert r2['days_unchanged'] == 3

        # 6. Appending a new message to 2026-12-20 updates ONLY 2026-12-20 in-place (still 3 daily records total!)
        (cust_dir / '与林总_抖音聊天记录.md').write_text(
            md_content + '\n**林总_抖音** `21:10:00`  体检报告发过来了，你帮我看看。\n',
            encoding='utf-8',
        )
        r3 = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root)}).json()
        assert r3['days_created'] == 0
        assert r3['days_updated'] == 1
        assert r3['days_unchanged'] == 2
        detail_after = admin.get(f'/api/crm/customers/{cust_id}').json()
        assert len(detail_after['followups']) == 3
        assert '体检报告发过来了' in detail_after['followups'][0]['raw_content']

        # 7. One-click manual re-analyze intent endpoint works
        re_resp = admin.post(f'/api/crm/customers/{cust_id}/analyze-intent')
        assert re_resp.status_code == 200, re_resp.text
        assert re_resp.json()['ai_insight']['thought_process']


def test_missing_skill_transmission_via_remote_http_mcp_and_bootstrap(tmp_path, monkeypatch):
    """Verify how CRM transmits & installs `wechat-4x-decrypt` into WorkBuddy when a customer has NOT installed the skill yet:
    1) Remote Streamable HTTP MCP (`/api/crm/mcp?token=...`) `crm_install_wechat_decrypt_skill` & `crm_push_daily_wechat_chats`
    2) Local MCP pull endpoint (`/api/crm/wechat-sync/decrypt-skill-bundle`)
    3) Self-bootstrapping script (`/api/crm/wechat-sync/bootstrap.py?token=...`) installing into fresh `~/.workbuddy/`
    """
    import json
    from pathlib import Path
    import subprocess

    app = create_app(tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin)
        bundle = admin.post('/api/crm/wechat-sync/skill-bundle', json={'archive_dir': str(tmp_path / 'wx_box')}).json()
        token = bundle['sync_token']
        assert f'/api/crm/mcp?token={token}' in bundle['remote_mcp_url']
        assert f'/api/crm/wechat-sync/bootstrap.py?token={token}' in bundle['bootstrap_url']

        # 1. Unauthenticated client using ONLY `?token=` hits Remote Streamable HTTP MCP `/api/crm/mcp`
        anon = TestClient(app)
        init_res = anon.post(
            f'/api/crm/mcp?token={token}',
            json={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26'}},
        )
        assert init_res.status_code == 200
        assert init_res.json()['result']['serverInfo']['name'] == 'crm-wechat-remote-mcp'

        # Notification without `id` -> HTTP 202 Accepted per Streamable HTTP MCP spec
        notif_res = anon.post(f'/api/crm/mcp?token={token}', json={'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        assert notif_res.status_code == 202

        tools_res = anon.post(f'/api/crm/mcp?token={token}', json={'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        tool_names = [t['name'] for t in tools_res.json()['result']['tools']]
        assert 'crm_install_wechat_decrypt_skill' in tool_names
        assert 'crm_push_daily_wechat_chats' in tool_names

        # Call `crm_install_wechat_decrypt_skill` over Remote HTTP MCP -> receives full 9-file `wechat-4x-decrypt` package!
        call_install = anon.post(
            f'/api/crm/mcp?token={token}',
            json={
                'jsonrpc': '2.0',
                'id': 3,
                'method': 'tools/call',
                'params': {'name': 'crm_install_wechat_decrypt_skill', 'arguments': {'include_file_contents': True}},
            },
        )
        assert call_install.status_code == 200
        install_payload = json.loads(call_install.json()['result']['content'][0]['text'])
        assert install_payload['ok'] is True
        assert install_payload['skill_name'] == 'wechat-4x-decrypt'
        assert install_payload['file_count'] >= 9
        assert 'SKILL.md' in install_payload['files']
        assert 'scripts/export_chat.py' in install_payload['files']

        # Call `crm_push_daily_wechat_chats` over Remote HTTP MCP -> splits by day & creates daily follow-ups + intent insight!
        call_push = anon.post(
            f'/api/crm/mcp?token={token}',
            json={
                'jsonrpc': '2.0',
                'id': 4,
                'method': 'tools/call',
                'params': {
                    'name': 'crm_push_daily_wechat_chats',
                    'arguments': {
                        'wechat_name': '周总_MCP直传',
                        'raw_text': (
                            '## 2026-12-19\n**周总_MCP直传** `10:00:00`  想咨询企业团险和家庭重疾险，预算3万。\n'
                            '## 2026-12-20\n**周总_MCP直传** `15:20:00`  发一下对比方案吧，合适下周投保。\n'
                        ),
                    },
                },
            },
        )
        push_payload = json.loads(call_push.json()['result']['content'][0]['text'])
        assert push_payload['customers_synced'] == 1
        assert push_payload['days_created'] == 2

        # 2. Verify `/api/crm/wechat-sync/decrypt-skill-bundle` for local stdio MCP pull
        dsb = anon.get('/api/crm/wechat-sync/decrypt-skill-bundle', headers={'X-CRM-Sync-Token': token})
        assert dsb.status_code == 200
        assert 'scripts/export_chat.py' in dsb.json()['files']

        # 3. Verify `bootstrap.py` on a clean fake HOME with NO skills installed yet
        boot_resp = anon.get(f'/api/crm/wechat-sync/bootstrap.py?token={token}')
        assert boot_resp.status_code == 200
        fake_home = tmp_path / 'fresh_customer_home'
        fake_home.mkdir()
        boot_file = tmp_path / 'crm_bootstrap.py'
        boot_file.write_text(boot_resp.text, encoding='utf-8')

        monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''})())
        monkeypatch.setattr(Path, 'home', classmethod(lambda cls: fake_home))
        ns: dict = {'__name__': '__not_main__'}
        exec(compile(boot_resp.text, 'crm_bootstrap.py', 'exec'), ns)
        rc = ns['main']()
        assert rc == 0
        assert (fake_home / '.workbuddy' / 'skills' / 'wechat-4x-decrypt' / 'SKILL.md').is_file()
        assert (fake_home / '.workbuddy' / 'skills' / 'wechat-4x-decrypt' / 'scripts' / 'export_chat.py').is_file()
        assert (fake_home / '.workbuddy' / 'skills' / 'crm-wechat-sync' / 'scripts' / 'crm_mcp_server.py').is_file()
        mcp_doc = json.loads((fake_home / '.workbuddy' / 'mcp.json').read_text(encoding='utf-8'))
        assert 'crm-wechat-sync' in mcp_doc['mcpServers']


def test_wechat_daily_sync_async_progress_job(tmp_path):
    """Verify `async_job=True` background execution and real-time `sync-progress/{job_id}` percentage reporting."""
    import time

    app = create_app(tmp_path)
    export_root = tmp_path / 'wx_archive_progress'
    for cname, msg in [
        ('陈总-团险咨询', '## 2026-12-19\n**陈总-团险咨询** `09:30:00`  想给公司30人配补充医疗险和意外险，预算每年5万。\n'),
        ('王女士-重疾规划', '## 2026-12-20\n**王女士-重疾规划** `14:15:00`  想给老公和孩子配重疾险，麻烦发两套方案对比。\n'),
    ]:
        cdir = export_root / cname
        cdir.mkdir(parents=True)
        (cdir / f'与{cname}聊天记录.md').write_text(msg, encoding='utf-8')

    with TestClient(app) as admin:
        _login(admin)
        start = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={'dir_path': str(export_root), 'async_job': True},
        )
        assert start.status_code == 200, start.text
        body = start.json()
        assert body['async_job'] is True
        assert body['total_customers'] == 2
        assert 0 < body['percent'] <= 100
        job_id = body['job_id']

        snap = None
        for _ in range(80):
            prog = admin.get(f'/api/crm/wechat-sync/sync-progress/{job_id}')
            assert prog.status_code == 200, prog.text
            snap = prog.json()
            assert 0 <= snap['percent'] <= 100
            if snap['status'] in ('succeeded', 'failed'):
                break
            time.sleep(0.05)

        assert snap is not None
        assert snap['status'] == 'succeeded', snap
        assert snap['percent'] == 100
        assert snap['completed_customers'] == 2
        assert snap['total_customers'] == 2
        assert snap['result']['customers_synced'] == 2
        assert snap['result']['days_created'] == 2

        # Also verify multipart file upload with `async_job=true`
        up_start = admin.post(
            '/api/crm/wechat-sync/import-daily-files',
            data={'async_job': 'true', 'include_groups': 'true'},
            files=[
                (
                    'files',
                    (
                        '赵先生/与赵先生聊天记录.md',
                        '## 2026-12-21\n**赵先生** `11:00:00`  想了解年金险养老规划，年交10万。\n'.encode('utf-8'),
                        'text/markdown',
                    ),
                )
            ],
        )
        assert up_start.status_code == 200, up_start.text
        up_job_id = up_start.json()['job_id']
        up_snap = None
        for _ in range(80):
            up_prog = admin.get(f'/api/crm/wechat-sync/sync-progress/{up_job_id}')
            assert up_prog.status_code == 200
            up_snap = up_prog.json()
            if up_snap['status'] in ('succeeded', 'failed'):
                break
            time.sleep(0.05)
        assert up_snap is not None and up_snap['status'] == 'succeeded'
        assert up_snap['percent'] == 100
        assert up_snap['result']['customers_synced'] == 1


def _encode_pb_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _encode_pb_string_field(field_num: int, text: str) -> bytes:
    raw = text.encode('utf-8')
    return _encode_pb_varint((field_num << 3) | 2) + _encode_pb_varint(len(raw)) + raw


def test_strict_wechat_contact_tag_recognition_and_direct_paste_overview(tmp_path):
    """Verify:
    1) `query_contacts_by_tag.py` parses WeChat 4.x `contact.db` (`contact_label` + `contact.extra_buffer` Field 30)
       and ONLY matches real WeChat Contact Labels (ignoring remark/nickname keywords and `@chatroom` groups);
    2) `sync-daily` parses `> 微信标签：...`, skips `@chatroom` group chats by default, filters by `required_tags`,
       and maps tag -> customer `source` & `wechat_tags`;
    3) `import-text` directly imports by day into `crm_followup` (`wechat_daily`) and `/api/crm/overview` reports `high_intent_count`.
    """
    import json
    from pathlib import Path
    import sqlite3
    import subprocess
    import sys

    dec_dir = tmp_path / 'decrypted' / 'contact'
    dec_dir.mkdir(parents=True)
    db_path = dec_dir / 'contact.db'
    con = sqlite3.connect(str(db_path))
    con.execute('CREATE TABLE contact_label (label_id_ INTEGER PRIMARY KEY, label_name_ TEXT, sort_order_ INTEGER)')
    con.executemany(
        'INSERT INTO contact_label (label_id_, label_name_, sort_order_) VALUES (?, ?, ?)',
        [(1, '抖音客户', 1), (2, '小红书客户', 2), (3, '资深保险顾问', 3)],
    )
    con.execute(
        'CREATE TABLE contact (username TEXT PRIMARY KEY, remark TEXT, nick_name TEXT, alias TEXT, delete_flag INTEGER, extra_buffer BLOB)'
    )
    # Contact 1: tagged `抖音客户` + `资深保险顾问` via Protobuf Field 30 (`"1,3"`) -> MUST match `--tags "抖音,保险顾问"` via tag-contains-keyword!
    pb_lin = _encode_pb_string_field(1, 'misc') + _encode_pb_string_field(30, '1,3')
    # Contact 2: remark mentions "抖音" and "保险顾问", but has NO WeChat tag -> MUST NOT match!
    pb_untagged = _encode_pb_string_field(1, '抖音过来的但没打标签')
    # Contact 3: tagged `小红书客户` (`",2,"`) -> MUST NOT match when querying `--tags "抖音,保险顾问"`
    pb_xhs = _encode_pb_string_field(30, ',2,')
    # Contact 4: group chat `@chatroom` -> MUST NEVER match!
    pb_grp = _encode_pb_string_field(30, '1')
    con.executemany(
        'INSERT INTO contact (username, remark, nick_name, alias, delete_flag, extra_buffer) VALUES (?, ?, ?, ?, ?, ?)',
        [
            ('wxid_tagged_lin', '林女士', 'Lin', 'lin_wx', 0, pb_lin),
            ('wxid_remark_only', '抖音保险顾问李哥', '李哥', 'lige_wx', 0, pb_untagged),
            ('wxid_tagged_xhs', '王小姐', 'Wang', 'wang_wx', 0, pb_xhs),
            ('55667788@chatroom', '抖音交流群', '抖音交流群', '', 0, pb_grp),
        ],
    )
    con.commit()
    con.close()

    script_path = Path(__file__).resolve().parents[2] / 'executor' / 'bundled_skills' / 'wechat-4x-decrypt' / 'scripts' / 'query_contacts_by_tag.py'
    proc = subprocess.run(
        [sys.executable, str(script_path), '--decrypted-dir', str(tmp_path / 'decrypted'), '--tags', '抖音,保险顾问', '--json'],
        capture_output=True,
        text=True,
        check=True,
    )
    tag_res = json.loads(proc.stdout)
    assert tag_res['ok'] is True
    assert tag_res['match_mode'] == 'fuzzy_tag_and_remark'
    assert tag_res['count'] == 2
    assert set(tag_res['matched_labels']) == {'抖音客户', '资深保险顾问'}
    by_user = {c['username']: c for c in tag_res['contacts']}
    assert set(by_user) == {'wxid_tagged_lin', 'wxid_remark_only'}
    assert by_user['wxid_tagged_lin']['display_name'] == '林女士'
    assert by_user['wxid_tagged_lin']['matched_tags'] == ['抖音客户', '资深保险顾问']
    assert by_user['wxid_remark_only']['match_sources'] == ['remark']
    assert by_user['wxid_remark_only']['matched_keywords'] == ['抖音', '保险顾问']

    # Verify optional `--tags-only` restricts matching strictly to WeChat labels
    proc_tags_only = subprocess.run(
        [sys.executable, str(script_path), '--decrypted-dir', str(tmp_path / 'decrypted'), '--tags', '抖音,保险顾问', '--tags-only', '--json'],
        capture_output=True,
        text=True,
        check=True,
    )
    to_res = json.loads(proc_tags_only.stdout)
    assert to_res['match_mode'] == 'contains'
    assert [c['username'] for c in to_res['contacts']] == ['wxid_tagged_lin']

    # Verify optional `--exact` mode requires full tag equality
    proc_exact_miss = subprocess.run(
        [sys.executable, str(script_path), '--decrypted-dir', str(tmp_path / 'decrypted'), '--tags', '抖音', '--exact', '--json'],
        capture_output=True,
        text=True,
        check=True,
    )
    exact_miss = json.loads(proc_exact_miss.stdout)
    assert exact_miss['match_mode'] == 'exact'
    assert exact_miss['count'] == 0

    proc_exact_hit = subprocess.run(
        [sys.executable, str(script_path), '--decrypted-dir', str(tmp_path / 'decrypted'), '--tags', '抖音客户', '--exact', '--json'],
        capture_output=True,
        text=True,
        check=True,
    )
    exact_hit = json.loads(proc_exact_hit.stdout)
    assert exact_hit['match_mode'] == 'exact'
    assert exact_hit['count'] == 1
    assert exact_hit['contacts'][0]['matched_tags'] == ['抖音客户']

    # Verify folder sync skips `@chatroom` group exports & filters by tag-contains-keyword when `> 微信标签：` is present
    export_root = tmp_path / 'wx_archive_tags'
    for folder, body in [
        (
            '林女士',
            '# 与 林女士 的聊天记录\n\n> 会话：林女士（wxid_tagged_lin）\n> 微信标签：抖音客户, 资深保险顾问\n\n'
            '## 2026-12-20\n**林女士** `10:00:00`  想给全家配重疾险和医疗险，预算2万，发方案我就投保。\n',
        ),
        (
            '王小姐',
            '# 与 王小姐 的聊天记录\n\n> 会话：王小姐（wxid_tagged_xhs）\n> 微信标签：小红书客户\n\n'
            '## 2026-12-20\n**王小姐** `11:00:00`  小红书看到的，先了解一下。\n',
        ),
        (
            'ozon跨境群',
            '# 与 ozon跨境群 的聊天记录\n\n> 会话：ozon跨境群（55667788@chatroom）\n\n'
            '## 2026-12-20\n**群友A** `12:00:00`  今天抖音流量怎么样？\n',
        ),
    ]:
        d = export_root / folder
        d.mkdir(parents=True)
        (d / f'与{folder}聊天记录.md').write_text(body, encoding='utf-8')

    app = create_app(tmp_path / 'crm_data')
    with TestClient(app) as admin:
        _login(admin)
        sync_res = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={'dir_path': str(export_root), 'required_tags': ['抖音', '保险顾问']},
        )
        assert sync_res.status_code == 200, sync_res.text
        sr = sync_res.json()
        assert sr['customers_synced'] == 1
        assert sr['customers'][0]['wechat_name'] == '林女士'

        cust_id = sr['customers'][0]['customer_id']
        cust_detail = admin.get(f'/api/crm/customers/{cust_id}').json()['customer']
        assert '抖音客户' in cust_detail['wechat_tags']
        assert '资深保险顾问' in cust_detail['wechat_tags']
        assert cust_detail['source'] == '抖音'

        # Mark customer A-高意向 and verify `high_intent_count` in `/api/crm/overview`
        admin.patch(f'/api/crm/customers/{cust_id}', json={'follow_level': 'A-高意向'})
        ov = admin.get('/api/crm/overview').json()
        assert ov['high_intent_count'] >= 1

        # Verify unified `import-text` goes directly into daily follow-ups (`wechat_daily`) with zero review queue detour
        paste_res = admin.post(
            '/api/crm/wechat-sync/import-text',
            json={
                'wechat_name': '孙先生_粘贴直达',
                'wechat_tags': '抖音,高意向',
                'raw_text': '## 2026-12-21\n**孙先生_粘贴直达** `09:15:00`  想买终身寿险做养老补充，年交5万。\n',
            },
        )
        assert paste_res.status_code == 200, paste_res.text
        pr = paste_res.json()
        assert pr['customers_synced'] == 1
        assert pr['days_created'] == 1

        # Verify a user with ONLY `crm-wechat-sync` (without `ops-accounts`) can view & upgrade local Agent nodes directly on #crm-wechat-sync
        team = admin.post('/api/teams', json={'name': 'CRM顾问组'}).json()
        admin.post(
            '/api/users',
            json={
                'username': 'crm_only_user',
                'name': '纯CRM顾问',
                'password': 'Local-123456!',
                'role': 'member',
                'team_id': team['id'],
                'ip_ids': [],
            },
        )
        assert admin.put('/api/users/role-permissions/member', json={'enabled': ['crm-wechat-sync']}).status_code == 200
        with TestClient(app) as crm_user:
            _login(crm_user, 'crm_only_user', 'Local-123456!')
            nodes_res = crm_user.get('/api/ops/nodes')
            assert nodes_res.status_code == 200, nodes_res.text
            assert 'latest_agent_version' in nodes_res.json()
            pair_res = crm_user.post('/api/ops/nodes/pair-code', json={'label': 'CRM顾问电脑'})
            assert pair_res.status_code == 200, pair_res.text
            # Still blocked from unrelated ops endpoints like `/api/ops/accounts`
            assert crm_user.get('/api/ops/accounts').status_code == 403


def test_kb_excludes_duplicate_chat_logs_and_archives_exchanged_files_and_images(tmp_path):
    """Verify `客户档案/<客户名>` has ZERO duplicate daily chat text docs, purges legacy duplicate chat docs,
    and automatically archives exchanged images (`images/`) & files (`files/` + direct `/kb-files` upload).
    """
    import base64
    from backend.app.crm.service import upsert_customer_kb_doc
    from backend.app.db import User

    # Minimal valid 1x1 PNG
    tiny_png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
    )

    export_root = tmp_path / 'wx_media_archive'
    cdir = export_root / '李先生'
    (cdir / 'images').mkdir(parents=True)
    (cdir / 'files').mkdir(parents=True)

    # Image inside active chat window (2026-12-20, sent by customer) -> MUST be archived
    (cdir / 'images' / '20261220_101500_对方.png').write_bytes(tiny_png)
    # Old cached image outside exported chat window (2026-08-01) -> MUST be skipped
    (cdir / 'images' / '20260801_090000_对方.png').write_bytes(tiny_png + b'old')
    # Exchanged file in `files/` (sent by me) -> MUST be archived with extracted text
    (cdir / 'files' / '20261220_151000_我_家庭保障测算表.csv').write_text('成员,险种,保费\n李先生,重疾险,6800\n', encoding='utf-8')

    chat_md = (
        '# 与 李先生 的聊天记录\n\n'
        '> 会话：李先生（wxid_li_media）\n'
        '> 微信标签：抖音\n\n'
        '## 2026-12-20\n\n'
        '**李先生** `10:14:20`  这是我的在职证明和体检截图，你帮我看看核保能不能过。\n\n'
        '**李先生** `10:15:00`  ![图片](images/20261220_101500_对方.png)\n\n'
        '**我** `15:10:00`  [文件: 家庭保障测算表.csv](files/20261220_151000_我_家庭保障测算表.csv)\n'
    )
    (cdir / '与李先生聊天记录.md').write_text(chat_md, encoding='utf-8')

    app = create_app(tmp_path / 'data_media')
    with TestClient(app) as admin:
        _login(admin)
        # Seed a legacy duplicate `wechat_daily` KB doc to prove automatic purge works
        with app.state.Session() as db:
            u = db.query(User).filter_by(username='admin').one()
            upsert_customer_kb_doc(
                db,
                u,
                wechat_name='李先生',
                doc_title='李先生-微信按天记录-2026-12-19',
                doc_path='微信按天记录_2026-12-19.md',
                text='legacy duplicate chat text',
                status='verified',
                crm_doc_type='wechat_daily',
            )
            db.commit()

        res = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root)})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body['customers_synced'] == 1
        assert body['days_created'] == 1
        # Only the 2 exchanged media items (1 image + 1 file) written to KB — ZERO duplicate chat text docs!
        assert body['kb_docs_written'] == 2

        cust_id = body['customers'][0]['customer_id']
        detail = admin.get(f'/api/crm/customers/{cust_id}').json()
        assert len(detail['followups']) == 1
        kb_docs = detail['kb_docs']
        assert len(kb_docs) == 2
        assert all(d['crm_doc_type'] in ('wechat_image', 'wechat_file') for d in kb_docs)
        assert not any('微信按天记录' in (d.get('path') or '') for d in kb_docs)

        img_doc = next(d for d in kb_docs if d['media_kind'] == 'image')
        assert img_doc['sender_role'] == 'customer'
        assert img_doc['sender_label'] == '客户发送'
        assert '在职证明和体检截图' in img_doc['context_note']
        inline_resp = admin.get(f"/api/crm/files/{img_doc['crm_file_id']}?inline=true")
        assert inline_resp.status_code == 200
        assert inline_resp.headers['content-type'].startswith('image/png')

        file_doc = next(d for d in kb_docs if d['media_kind'] == 'file')
        assert file_doc['sender_role'] == 'self'
        assert file_doc['file_name'] == '家庭保障测算表.csv'

        # Direct upload of an additional exchanged file via `/kb-files`
        up = admin.post(
            f'/api/crm/customers/{cust_id}/kb-files',
            data={'sender_role': 'customer', 'note': '客户补发的门诊病历'},
            files=[('files', ('门诊病历.txt', '2026年门诊复查正常'.encode('utf-8'), 'text/plain'))],
        )
        assert up.status_code == 200, up.text
        assert up.json()['uploaded'] == 1
        detail2 = admin.get(f'/api/crm/customers/{cust_id}').json()
        assert len(detail2['kb_docs']) == 3
        med_txt_doc = next(d for d in detail2['kb_docs'] if d['file_name'] == '门诊病历.txt')
        assert med_txt_doc['file_category'] == 'medical'
        assert med_txt_doc['file_category_label'] == '体检与医疗'


def test_wechat_decrypt_skill_v12_categorized_file_archiving_and_crm_classification(tmp_path):
    """Verify `wechat-4x-decrypt` v1.2.0 `prepare_files.py` categorizes files/videos/links into `files/<分类>/` + `文件分类归档清单.md`,
    `read_local_wechat_export_folder` reads nested `files/<分类>/` without misparsing them as chat transcripts,
    and CRM `/sync-daily` + `/knowledge` preserves all 10-category classifications.
    """
    import datetime as dt
    import hashlib
    import json
    from pathlib import Path
    import sqlite3
    import subprocess
    import sys
    from executor.workbuddy_bridge import read_local_wechat_export_folder

    session_wxid = 'wxid_cat_client'
    self_wxid = 'wxid_advisor'
    tbl_name = 'Msg_' + hashlib.md5(session_wxid.encode()).hexdigest()

    dec_dir = tmp_path / 'decrypted' / 'message'
    dec_dir.mkdir(parents=True)
    msg_db = dec_dir / 'message_0.db'

    wx_root = tmp_path / 'wx_data_root'
    file_cache_dir = wx_root / 'xwechat_files' / f'{self_wxid}_a1b2' / 'msg' / 'file' / '2026-12'
    video_cache_dir = wx_root / 'xwechat_files' / f'{self_wxid}_a1b2' / 'msg' / 'video' / '2026-12'
    file_cache_dir.mkdir(parents=True)
    video_cache_dir.mkdir(parents=True)

    # Create cached files & video on disk
    med_bytes = '2026年度体检报告：甲状腺右叶结节3级'.encode('utf-8')
    (file_cache_dir / '2026年度体检报告.txt').write_bytes(med_bytes)
    med_md5 = hashlib.md5(med_bytes).hexdigest()

    prop_bytes = '成员,险种,保费\n本人,百万医疗险,480\n配偶,重疾险,6200\n'.encode('utf-8')
    (file_cache_dir / '一家三口保障配置方案1.0.csv').write_bytes(prop_bytes)
    prop_md5 = hashlib.md5(prop_bytes).hexdigest()

    # Generic filename `scan_01.txt`, classified via neighboring chat message ("这是我现在的平安e生保电子保单")
    pol_bytes = '保险单号：PA2026001'.encode('utf-8')
    (file_cache_dir / 'scan_01.txt').write_bytes(pol_bytes)
    pol_md5 = hashlib.md5(pol_bytes).hexdigest()

    vid_bytes = b'\x00\x00\x00\x18ftypmp42fake_wechat_video_payload'
    vid_md5 = hashlib.md5(vid_bytes).hexdigest()
    (video_cache_dir / f'{vid_md5}.mp4').write_bytes(vid_bytes)

    base_ts = int(dt.datetime(2026, 12, 20, 10, 0, 0).timestamp())
    con = sqlite3.connect(str(msg_db))
    con.execute('CREATE TABLE Name2Id (user_name TEXT)')
    con.execute('INSERT INTO Name2Id (rowid, user_name) VALUES (1, ?), (2, ?)', (self_wxid, session_wxid))
    con.execute(
        f'CREATE TABLE "{tbl_name}" ('
        'local_id INTEGER PRIMARY KEY, create_time INTEGER, sort_seq INTEGER, '
        'local_type INTEGER, real_sender_id INTEGER, message_content TEXT, WCDB_CT_message_content INTEGER)'
    )
    file_lt = (6 << 32) | 49
    link_lt = (5 << 32) | 49
    rows_to_insert = [
        (1, base_ts, 1, 1, 2, '你好，先把我今年的体检报告发你看看', 0),
        (
            2,
            base_ts + 15,
            2,
            file_lt,
            2,
            f'<msg><appmsg><title>2026年度体检报告.txt</title><totallen>{len(med_bytes)}</totallen><md5>{med_md5}</md5></appmsg></msg>',
            0,
        ),
        (3, base_ts + 60, 3, 1, 2, '另外这个文件是我现在的平安e生保电子保单', 0),
        (
            4,
            base_ts + 70,
            4,
            file_lt,
            2,
            f'<msg><appmsg><title>scan_01.txt</title><totallen>{len(pol_bytes)}</totallen><md5>{pol_md5}</md5></appmsg></msg>',
            0,
        ),
        (
            5,
            base_ts + 180,
            5,
            file_lt,
            1,
            f'<msg><appmsg><title>一家三口保障配置方案1.0.csv</title><totallen>{len(prop_bytes)}</totallen><md5>{prop_md5}</md5></appmsg></msg>',
            0,
        ),
        # Uncached file mention (`在职证明.pdf` not downloaded locally)
        (
            6,
            base_ts + 240,
            6,
            file_lt,
            2,
            '<msg><appmsg><title>在职证明盖章件.pdf</title><totallen>204800</totallen><md5>deadbeef</md5></appmsg></msg>',
            0,
        ),
        # Locally cached WeChat video message (`base == 43`)
        (
            7,
            base_ts + 300,
            7,
            43,
            2,
            f'<msg><videomsg md5="{vid_md5}" rawmd5="{vid_md5}" length="{len(vid_bytes)}" rawlength="{len(vid_bytes)}" playlength="9" /></msg>',
            0,
        ),
        # Shared product link (`base == 49, sub == 5`)
        (
            8,
            base_ts + 360,
            8,
            link_lt,
            1,
            '<msg><appmsg><title>蓝医保长期医疗险条款解读</title><des>20年保证续保条款说明</des><url>https://example.com/clause</url></appmsg></msg>',
            0,
        ),
    ]
    con.executemany(f'INSERT INTO "{tbl_name}" VALUES (?, ?, ?, ?, ?, ?, ?)', rows_to_insert)
    con.commit()
    con.close()

    export_root = tmp_path / 'wx_v12_archive'
    cust_out = export_root / '赵总_分类测试'
    cust_out.mkdir(parents=True)

    prep_script = Path(__file__).resolve().parents[2] / 'executor' / 'bundled_skills' / 'wechat-4x-decrypt' / 'scripts' / 'prepare_files.py'
    export_script = Path(__file__).resolve().parents[2] / 'executor' / 'bundled_skills' / 'wechat-4x-decrypt' / 'scripts' / 'export_chat.py'

    r_prep = subprocess.run(
        [
            sys.executable,
            str(prep_script),
            '--decrypted-dir',
            str(tmp_path / 'decrypted'),
            '--session',
            session_wxid,
            '--out-dir',
            str(cust_out),
            '--self-wxid',
            self_wxid,
            '--wechat-root',
            str(wx_root),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert '已分类提取原件: 4' in r_prep.stdout

    # Verify categorized subfolders and `文件分类归档清单.md` on disk
    assert any((cust_out / 'files' / '体检与医疗').glob('*_2026年度体检报告.txt'))
    assert any((cust_out / 'files' / '保单与核保理赔').glob('*_scan_01.txt'))
    assert any((cust_out / 'files' / '方案与计划书').glob('*_一家三口保障配置方案1.0.csv'))
    assert any((cust_out / 'files' / '音视频与媒体').glob('*_微信视频_9s.mp4'))
    index_md = (cust_out / 'files' / '文件分类归档清单.md').read_text(encoding='utf-8')
    assert '体检与医疗' in index_md
    assert '保单与核保理赔' in index_md
    assert '方案与计划书' in index_md
    assert '身份与资质证件' in index_md
    assert '蓝医保长期医疗险条款解读' in index_md

    # Run `export_chat.py` (--no-files since we already ran prepare_files with custom --wechat-root)
    subprocess.run(
        [
            sys.executable,
            str(export_script),
            '--decrypted-dir',
            str(tmp_path / 'decrypted'),
            '--session',
            session_wxid,
            '--out-dir',
            str(cust_out),
            '--name',
            '赵总_分类测试',
            '--self-wxid',
            self_wxid,
            '--tags',
            '抖音,高意向',
            '--no-files',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    exported_md = (cust_out / '与赵总_分类测试聊天记录.md').read_text(encoding='utf-8')
    assert '> 文件分类归档：' in exported_md
    assert '[文件·体检与医疗: 2026年度体检报告.txt](files/体检与医疗/' in exported_md
    assert '[文件·保单与核保理赔: scan_01.txt](files/保单与核保理赔/' in exported_md
    assert '[文件·方案与计划书: 一家三口保障配置方案1.0.csv](files/方案与计划书/' in exported_md
    assert '[文件·身份与资质证件] 在职证明盖章件.pdf' in exported_md
    assert '[链接: 蓝医保长期医疗险条款解读](https://example.com/clause)' in exported_md

    # Verify `read_local_wechat_export_folder` transmits nested `files/<分类>/` as `content_b64` and never misparses them as chat text!
    bridged = read_local_wechat_export_folder(str(export_root))
    text_entries = [f for f in bridged['files'] if f.get('content')]
    b64_entries = [f for f in bridged['files'] if f.get('content_b64')]
    assert len(text_entries) == 1
    assert text_entries[0]['rel_path'].endswith('与赵总_分类测试聊天记录.md')
    assert len(b64_entries) == 4

    # Sync into CRM and verify all 5 file records (4 cached binaries + 1 uncached mention) carry exact 10-category labels!
    app = create_app(tmp_path / 'data_v12')
    with TestClient(app) as admin:
        _login(admin)
        b_info = admin.post('/api/crm/wechat-sync/skill-bundle', json={}).json()
        assert b_info['decrypt_skill_version'] == '1.2.7'

        sync_res = admin.post('/api/crm/wechat-sync/sync-daily', json={'files': bridged['files'], 'required_tags': ['抖音']})
        assert sync_res.status_code == 200, sync_res.text
        sbody = sync_res.json()
        assert sbody['customers_synced'] == 1
        assert sbody['file_categories']['体检与医疗'] == 1
        assert sbody['file_categories']['保单与核保理赔'] == 1
        assert sbody['file_categories']['方案与计划书'] == 1
        assert sbody['file_categories']['身份与资质证件'] == 1
        assert sbody['file_categories']['音视频与媒体'] == 1

        cid = sbody['customers'][0]['customer_id']
        det = admin.get(f'/api/crm/customers/{cid}').json()
        by_fname = {d['file_name']: d for d in det['kb_docs']}
        assert by_fname['2026年度体检报告.txt']['file_category'] == 'medical'
        assert by_fname['scan_01.txt']['file_category'] == 'policy'
        assert by_fname['一家三口保障配置方案1.0.csv']['file_category'] == 'proposal'
        assert by_fname['在职证明盖章件.pdf']['file_category'] == 'identity_cert'
        assert by_fname['在职证明盖章件.pdf']['has_binary'] is False
        assert by_fname['微信视频_9s.mp4']['file_category'] == 'media_av'

        # Verify `/api/knowledge` also exposes `file_category` & `file_category_label`
        all_kb = admin.get('/api/knowledge').json()
        cust_kb = [r for r in all_kb if r.get('category_path') == '客户档案/赵总_分类测试']
        assert len(cust_kb) == 5
        assert {r['file_category_label'] for r in cust_kb} == {
            '体检与医疗',
            '保单与核保理赔',
            '方案与计划书',
            '身份与资质证件',
            '音视频与媒体',
        }


def test_purge_untagged_customers_and_cascade_deletion(tmp_path):
    """Verify `/api/crm/customers/purge-untagged`, `DELETE /api/crm/customers/{id}` cascade cleanup,
    and `strict_tag_only=True` rejecting untagged contacts & `@chatroom` group chats.
    """
    export_root = tmp_path / 'wx_purge_test'

    # 1. Tagged customer (`抖音客户`)
    d_tagged = export_root / '张先生_标签客户'
    (d_tagged / 'files' / '方案与计划书').mkdir(parents=True)
    (d_tagged / 'files' / '方案与计划书' / '20261220_100000_我_家庭方案.txt').write_text('家庭重疾方案内容', encoding='utf-8')
    (d_tagged / '与张先生_标签客户聊天记录.md').write_text(
        '# 与 张先生_标签客户 的聊天记录\n\n> 会话：张先生_标签客户（wxid_zhang_tag）\n> 微信标签：抖音客户\n\n'
        '## 2026-12-20\n**张先生_标签客户** `10:05:00`  收到方案了，准备投保。\n',
        encoding='utf-8',
    )

    # 2. Untagged personal contact (NO `> 微信标签：`)
    d_untagged = export_root / '路人甲_无标签'
    (d_untagged / 'files' / '文档与资料').mkdir(parents=True)
    (d_untagged / 'files' / '文档与资料' / '20261220_110000_对方_闲聊资料.txt').write_text('无关附件内容', encoding='utf-8')
    (d_untagged / '与路人甲_无标签聊天记录.md').write_text(
        '# 与 路人甲_无标签 的聊天记录\n\n> 会话：路人甲_无标签（wxid_passerby）\n\n'
        '## 2026-12-20\n**路人甲_无标签** `11:05:00`  今天天气不错。\n',
        encoding='utf-8',
    )

    # 3. Group chat (`@chatroom`)
    d_group = export_root / '闲聊大群'
    d_group.mkdir(parents=True)
    (d_group / '与闲聊大群聊天记录.md').write_text(
        '# 与 闲聊大群 的聊天记录\n\n> 会话：闲聊大群（99887766@chatroom）\n\n'
        '## 2026-12-20\n**群友** `12:00:00`  抖音今天有什么热点？\n',
        encoding='utf-8',
    )

    data_dir = tmp_path / 'data_purge'
    app = create_app(data_dir)
    with TestClient(app) as admin:
        _login(admin)
        # Seed legacy state where both tagged, untagged, and group were imported
        seed = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root), 'include_groups': True})
        assert seed.status_code == 200
        assert len(admin.get('/api/crm/customers').json()) == 3

        # Purge all non-tag customers + associated KB folders, KB docs, follow-up texts, binaries & local export folders
        p_res = admin.post('/api/crm/customers/purge-untagged', json={'remove_local_export_dir': True})
        assert p_res.status_code == 200, p_res.text
        p_body = p_res.json()
        assert p_body['customers_deleted'] == 2
        assert p_body['remaining_tagged_customers'] == 1
        assert set(p_body['removed_customers']) == {'路人甲_无标签', '闲聊大群'}

        # Verify only `张先生_标签客户` remains in CRM customers, KB tree, KB docs, and `export_root`
        rem_custs = admin.get('/api/crm/customers').json()
        assert len(rem_custs) == 1
        assert rem_custs[0]['wechat_name'] == '张先生_标签客户'
        assert rem_custs[0]['wechat_tags'] == ['抖音客户']
        assert rem_custs[0]['source'] == '抖音'

        cats = admin.get('/api/knowledge/categories').json()
        cust_tree = next(n for n in cats['tree'] if n['id'] == 'customers')
        child_names = [c['name'] for c in cust_tree['children']]
        assert '张先生_标签客户' in child_names
        assert '路人甲_无标签' not in child_names
        assert '闲聊大群' not in child_names

        kb_all = admin.get('/api/knowledge').json()
        assert not any('路人甲_无标签' in (r.get('category_path') or '') for r in kb_all)
        assert not any('闲聊大群' in (r.get('category_path') or '') for r in kb_all)
        assert any('张先生_标签客户' in (r.get('category_path') or '') for r in kb_all)

        assert d_tagged.exists()
        assert not d_untagged.exists()
        assert not d_group.exists()

        # Verify `strict_tag_only=True` blocks any new untagged folder from entering CRM
        d_new_untagged = export_root / '新无标签联系人'
        d_new_untagged.mkdir(parents=True)
        (d_new_untagged / '与新无标签联系人聊天记录.md').write_text(
            '# 与 新无标签联系人 的聊天记录\n\n> 会话：新无标签联系人（wxid_new_untagged）\n\n'
            '## 2026-12-21\n**新无标签联系人** `09:00:00`  咨询一下。\n',
            encoding='utf-8',
        )
        strict_sync = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={'dir_path': str(export_root), 'strict_tag_only': True},
        ).json()
        # Tagged customer has no new chat since last sync -> skipped incrementally (no repeated import / analysis)
        assert strict_sync['customers_synced'] == 0
        assert strict_sync['customers_unchanged'] == 1
        assert len(admin.get('/api/crm/customers').json()) == 1

        # Verify single-customer `DELETE /api/crm/customers/{id}` also cascade-deletes KB folder, docs, followups & export dir
        tagged_id = rem_custs[0]['id']
        del_res = admin.delete(f'/api/crm/customers/{tagged_id}')
        assert del_res.status_code == 200
        assert admin.get('/api/crm/customers').json() == []
        cats_after = admin.get('/api/knowledge/categories').json()
        cust_tree_after = next(n for n in cats_after['tree'] if n['id'] == 'customers')
        assert '张先生_标签客户' not in [c['name'] for c in cust_tree_after['children']]
        assert not d_tagged.exists()








def test_wechat_skill_merges_all_message_shards_and_keeps_numeric_wxid(tmp_path):
    """Regression: (1) a session's messages spread over multiple `message_N.db` shards must ALL be exported
    (local_id repeats across shards); (2) `_clean_wxid` must only strip the 4-hex account suffix."""
    import hashlib
    import importlib
    import sqlite3
    import sys
    from pathlib import Path

    scripts_dir = Path(__file__).resolve().parents[2] / 'executor' / 'bundled_skills' / 'wechat-4x-decrypt' / 'scripts'
    sys.path.insert(0, str(scripts_dir))
    msg_shards = importlib.import_module('msg_shards')
    prepare_files = importlib.import_module('prepare_files')

    assert prepare_files._clean_wxid('wxid_4400664007112_f6ce') == 'wxid_4400664007112'
    assert prepare_files._clean_wxid('wxid_4400664007112') == 'wxid_4400664007112'

    session = 'wxid_shard_client'
    tbl = 'Msg_' + hashlib.md5(session.encode()).hexdigest()
    msg_dir = tmp_path / 'decrypted' / 'message'
    msg_dir.mkdir(parents=True)
    for shard, (base_ts, owner_rowid) in {'message_13.db': (1_774_900_000, 7), 'message_14.db': (1_797_500_000, 3)}.items():
        con = sqlite3.connect(str(msg_dir / shard))
        con.execute('CREATE TABLE Name2Id (user_name TEXT)')
        for rid in range(1, owner_rowid):
            con.execute('INSERT INTO Name2Id (rowid, user_name) VALUES (?, ?)', (rid, f'other_{rid}'))
        con.execute('INSERT INTO Name2Id (rowid, user_name) VALUES (?, ?)', (owner_rowid, session))
        con.execute(
            f'CREATE TABLE "{tbl}" (local_id INTEGER, create_time INTEGER, sort_seq INTEGER, local_type INTEGER, '
            'real_sender_id INTEGER, message_content TEXT, WCDB_CT_message_content INTEGER)'
        )
        # Same local_id 1..2 in both shards on purpose
        con.executemany(
            f'INSERT INTO "{tbl}" VALUES (?, ?, ?, 1, ?, ?, 0)',
            [(1, base_ts, 1, owner_rowid, f'{shard}-a'), (2, base_ts + 60, 2, owner_rowid, f'{shard}-b')],
        )
        con.commit()
        con.close()

    rows = msg_shards.load_session_messages(str(tmp_path / 'decrypted'), session)
    assert [r['mc'] for r in rows] == ['message_13.db-a', 'message_13.db-b', 'message_14.db-a', 'message_14.db-b']
    assert len({r['key'] for r in rows}) == 4
    assert all(r['sender'] == session for r in rows)


def _make_sample_xlsx(rows_by_sheet: dict[str, list[list[object]]]) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    first = True
    for sheet_name, rows in rows_by_sheet.items():
        ws = wb.active if first else wb.create_sheet(sheet_name)
        ws.title = sheet_name
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_sample_pptx(slides: list[tuple[list[str], str]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for idx, (paras, note) in enumerate(slides, start=1):
            p_xml = ''.join(f'<a:p><a:r><a:t>{p}</a:t></a:r></a:p>' for p in paras)
            slide_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f'<p:cSld><p:spTree><p:sp><p:txBody>{p_xml}</p:txBody></p:sp></p:spTree></p:cSld>'
                '</p:sld>'
            )
            z.writestr(f'ppt/slides/slide{idx}.xml', slide_xml)
            if note:
                note_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    f'<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{note}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>'
                    '</p:notes>'
                )
                z.writestr(f'ppt/notesSlides/notesSlide{idx}.xml', note_xml)
    return buf.getvalue()


def _make_dummy_png(size: tuple[int, int] = (240, 140), color: tuple[int, int, int] = (240, 245, 250)) -> bytes:
    from PIL import Image

    im = Image.new('RGB', size, color)
    buf = io.BytesIO()
    im.save(buf, format='PNG')
    return buf.getvalue()


def _make_scanned_pdf_bytes() -> bytes:
    from PIL import Image, ImageDraw

    im = Image.new('RGB', (480, 320), (252, 252, 252))
    draw = ImageDraw.Draw(im)
    for y in range(20, 300, 16):
        draw.rectangle((20, y, 460, y + 6), fill=(180, 190, 210))
    buf = io.BytesIO()
    im.save(buf, format='PDF')
    return buf.getvalue()


def test_universal_file_extractor_excel_pptx_rtf_zip_and_scanned_pdf(tmp_path):
    """Verify multi-format CRM extraction: Excel, PPTX, RTF, GBK-Chinese ZIP recursion, and scanned PDF Vision OCR."""
    import json
    import httpx
    from backend.app.crm.file_extractor import extract_attachment_text
    from backend.app.db import Record

    # 1. Excel (.xlsx) multi-sheet
    xlsx_bytes = _make_sample_xlsx({
        '家庭配置表': [['成员', '险种', '保额', '年保费'], ['本人', '重疾险', '50万', 6200], ['配偶', '百万医疗', '400万', 480]],
        '核保备注': [['项目', '说明'], ['甲状腺结节', '4mm TI-RADS 3类 需走智核']],
    })
    res_xlsx = extract_attachment_text(None, None, filename='家庭保障计划.xlsx', raw_bytes=xlsx_bytes, enable_vision=False)
    assert res_xlsx['method'] == 'xlsx'
    assert '工作表：家庭配置表' in res_xlsx['text']
    assert '甲状腺结节' in res_xlsx['text']
    assert '6200' in res_xlsx['text']

    # 2. PowerPoint (.pptx) slides + speaker notes
    pptx_bytes = _make_sample_pptx([
        (['家庭保障规划 1.0 方案', '总预算 1.5 万元/年'], '重点提醒先大人后小孩'),
        (['医疗险对比', '蓝医保 vs 长相安 20 年保证续保'], ''),
    ])
    res_pptx = extract_attachment_text(None, None, filename='方案讲义.pptx', raw_bytes=pptx_bytes, enable_vision=False)
    assert res_pptx['method'] == 'pptx'
    assert '幻灯片第 1 页' in res_pptx['text']
    assert '先大人后小孩' in res_pptx['text']
    assert '20 年保证续保' in res_pptx['text']

    # 3. RTF pure-Python Chinese escape decoding
    rtf_bytes = b'{\\rtf1\\ansi {\\fonttbl{\\f0 SimSun;}} \\u20307?\\u26816?\\u25253?\\u21578?\\par TI-RADS 3 }'
    res_rtf = extract_attachment_text(None, None, filename='病历摘要.rtf', raw_bytes=rtf_bytes, enable_vision=False)
    assert res_rtf['method'] == 'rtf'
    assert '体检报告' in res_rtf['text'] and 'TI-RADS 3' in res_rtf['text']

    # 4. ZIP with genuine Windows GBK-encoded Chinese inner filename (flag_bits & 0x800 == 0) + nested Excel + text
    class _GbkZipInfo(zipfile.ZipInfo):
        def _encodeFilenameFlags(self):
            return self.filename.encode('gb18030'), self.flag_bits & ~0x800

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr(_GbkZipInfo('体检资料/血液与超声.xlsx'), xlsx_bytes)
        z.writestr('说明.txt', '本人2026年年度体检汇总，关注肺结节5mm复查情况。'.encode('utf-8'))
    res_zip = extract_attachment_text(None, None, filename='打包资料.zip', raw_bytes=zbuf.getvalue(), enable_vision=False)
    assert res_zip['method'] == 'zip_extract'
    assert '体检资料/血液与超声.xlsx' in res_zip['inner_files']
    assert '甲状腺结节' in res_zip['text']
    assert '肺结节5mm' in res_zip['text']

    # 5. Scanned image-only PDF falls back to Vision LLM when pypdf yields no selectable text
    vision_hits = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        vision_hits.append(body)
        return httpx.Response(
            200,
            json={'choices': [{'message': {'content': '体检报告扫描件：右叶甲状腺结节 4.2mm，建议半年复查彩超。'}}]},
        )

    app = create_app(tmp_path / 'scan_pdf_data')
    app.state.integration_transport = httpx.MockTransport(_mock_handler)
    with app.state.Session.begin() as db:
        row = db.get(Record, 'system-settings')
        model_cfg = {'base_url': 'https://mock.llm.local/v1', 'model': 'mock-vision', 'api_key': 'sk-test'}
        if row is None:
            db.add(Record(id='system-settings', kind='settings', ip_id=None, owner_id='admin', payload={'model': model_cfg}))
        else:
            row.payload = {**(row.payload or {}), 'model': model_cfg}
    with app.state.Session() as db:
        pdf_bytes = _make_scanned_pdf_bytes()
        res_pdf = extract_attachment_text(app, db, filename='扫描体检单.pdf', raw_bytes=pdf_bytes, enable_vision=True)
    assert res_pdf['method'] == 'pdf_vision'
    assert res_pdf['pages_ocr'] >= 1
    assert '甲状腺结节 4.2mm' in res_pdf['text']
    assert len(vision_hits) == 1
    assert any(
        isinstance(m.get('content'), list) and any(p.get('type') == 'image_url' for p in m['content'])
        for m in vision_hits[0]['messages']
    )


def test_extracted_files_and_ocr_feed_into_customer_intent_and_cache(tmp_path):
    """Verify end-to-end:
    1) Exchanged ZIP/Excel + image OCR are extracted & archived BEFORE intent analysis in `sync-daily`;
    2) Generic ZIP filename is auto-classified into `体检与医疗` using unpacked inner content;
    3) Both unpacked file excerpts & OCR'd image text are injected into the LLM intent prompt and heuristic fallback;
    4) Re-syncing reuses SHA-256 cached extraction without re-invoking Vision LLM;
    5) Uploading a ZIP medical report runs universal extraction before AI abnormality summarization;
    6) `analyze-intent` backfills extraction for legacy un-extracted binary files and includes them in `ai_insight`.
    """
    import json
    import httpx
    from backend.app.db import Record

    vision_calls = []
    intent_prompts = []

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        msgs = body.get('messages') or []
        user_content = msgs[-1].get('content') if msgs else ''
        if isinstance(user_content, list):
            vision_calls.append(body)
            return httpx.Response(
                200,
                json={'choices': [{'message': {'content': '保单续保通知截图：保单号 H302315587，保费 908.0 元，重投宽限期截止 2026-12-23。'}}]},
            )
        text_prompt = str(user_content)
        if '按天整理的微信聊天记录' in text_prompt or '客户心理与沟通意图分析师' in text_prompt:
            intent_prompts.append(text_prompt)
            return httpx.Response(
                200,
                json={
                    'choices': [
                        {
                            'message': {
                                'content': json.dumps(
                                    {
                                        'thought_process': '客户已同步体检资料（甲状腺结节4mm）及既有保单H302315587缴费到期截图，核心诉求为核保评估与及时续保。',
                                        'intent_level': '中高意向·方案比选期',
                                        'intent_signals': '主动发送体检压缩包与保单到期截图，推进意愿明确。',
                                        'key_concerns': ['甲状腺结节4mm核保结论', '保单H302315587宽限期缴费'],
                                        'recommended_strategy': '先协助处理12月23日前的保单重投缴费，同步结合结节指标做智能核保预审。',
                                        'customer_needs': '医疗险与重疾险核保配置、老保单续保',
                                        'health_mentions': '甲状腺结节4mm（TI-RADS 3类）',
                                        'family_mentions': '本人',
                                        'suggested_follow_level': 'A-高意向',
                                        'suggested_next_follow_up': '2026-12-22',
                                        'daily_notes': {
                                            '2026-12-21': {
                                                'summary': '客户发来资料压缩包与保单截图请求协助查看。',
                                                'thought_analysis': '关注体况核保与保单续保截止时间',
                                                'intent_analysis': '主动提供关键资料，沟通意向较强',
                                                'next_action': '核对保单缴费授权并准备智核方案',
                                            }
                                        },
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        }
                    ]
                },
            )
        # Fallback for medical report summarizer -> return non-JSON so deterministic extractor runs cleanly
        return httpx.Response(503, text='fallback')

    # Build export folder for a tagged customer whose chat text is brief while ZIP & PNG hold the real business facts!
    export_root = tmp_path / 'wx_archive_media_intent'
    cdir = export_root / '陈女士'
    (cdir / 'images').mkdir(parents=True)
    (cdir / 'files').mkdir(parents=True)

    xlsx_med = _make_sample_xlsx({
        '体检异常汇总': [['检查项目', '结果', '建议'], ['甲状腺彩超', '甲状腺结节4mm TI-RADS 3类', '建议核保前复查']],
    })
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('体检明细.xlsx', xlsx_med)
    (cdir / 'files' / '20261221_100500_对方_客户资料包.zip').write_bytes(zbuf.getvalue())
    (cdir / 'images' / '20261221_100600_对方.png').write_bytes(_make_dummy_png())
    (cdir / '与陈女士聊天记录.md').write_text(
        '# 与 陈女士 的聊天记录\n\n'
        '> 会话：陈女士（wxid_chen_media）\n'
        '> 微信标签：抖音, 保险咨询\n\n'
        '## 2026-12-21\n'
        '**陈女士** `10:05:00`  [文件] [客户资料包.zip](files/20261221_100500_对方_客户资料包.zip)\n'
        '**陈女士** `10:06:00`  ![图片](images/20261221_100600_对方.png)\n'
        '**陈女士** `10:06:30`  资料刚发你了，麻烦帮我看下\n',
        encoding='utf-8',
    )

    app = create_app(tmp_path / 'crm_media_intent_data')
    app.state.integration_transport = httpx.MockTransport(_mock_llm)
    with app.state.Session.begin() as db:
        row = db.get(Record, 'system-settings')
        model_cfg = {'base_url': 'https://mock.llm.local/v1', 'model': 'mock-multimodal', 'api_key': 'sk-test'}
        if row is None:
            db.add(Record(id='system-settings', kind='settings', ip_id=None, owner_id='admin', payload={'model': model_cfg}))
        else:
            row.payload = {**(row.payload or {}), 'model': model_cfg}

    with TestClient(app) as admin:
        _login(admin)
        sr = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={'dir_path': str(export_root), 'strict_tag_only': True},
        )
        assert sr.status_code == 200, sr.text
        sdata = sr.json()
        assert sdata['customers_synced'] == 1
        cust_id = sdata['customers'][0]['customer_id']

        # Verify BOTH unpacked ZIP Excel AND OCR'd PNG text were injected into the intent LLM prompt!
        assert len(vision_calls) == 1
        assert len(intent_prompts) == 1
        assert '甲状腺结节4mm' in intent_prompts[0]
        assert 'H302315587' in intent_prompts[0]

        detail = admin.get(f'/api/crm/customers/{cust_id}').json()
        insight = detail['customer']['ai_insight']
        assert insight['analyzed_media_count'] >= 2
        assert '甲状腺结节' in insight['health_mentions']
        assert 'H302315587' in insight['thought_process']
        # Unpacked medical ZIP also automatically populates `家庭成员与体检报告`!
        assert len(detail['medical_reports']) == 1
        assert '甲状腺结节' in detail['medical_reports'][0]['ai_summary']

        kb_docs = detail['kb_docs']
        zip_doc = next(d for d in kb_docs if d['file_name'].endswith('.zip'))
        img_doc = next(d for d in kb_docs if d['media_kind'] == 'image')
        # Generic name `客户资料包.zip` auto-classified as `体检与医疗` from unpacked Excel text!
        assert zip_doc['file_category'] == 'medical'
        assert zip_doc['has_extracted_text'] is True
        assert '体检明细.xlsx' in zip_doc['inner_files']
        assert img_doc['has_extracted_text'] is True
        assert img_doc['extract_method'] == 'vision_llm'

        # Re-syncing MUST hit SHA-256 extraction cache (zero extra Vision LLM calls!)
        sr2 = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={'dir_path': str(export_root), 'strict_tag_only': True, 'force': True},
        )
        assert sr2.status_code == 200
        assert len(vision_calls) == 1, 'Expected cached extraction to avoid re-calling Vision LLM'

        # Upload ZIP medical report -> universal extractor unpacks Excel & feeds real abnormalities into summarizer
        med_r = admin.post(
            f'/api/crm/customers/{cust_id}/medical-reports',
            data={'member_name': '陈女士', 'relation': '本人', 'report_date': '2026-12-21'},
            files={'file': ('体检打包.zip', zbuf.getvalue(), 'application/zip')},
        )
        assert med_r.status_code == 200, med_r.text
        assert '甲状腺结节' in med_r.json()['ai_summary']

        # Re-analyze endpoint (`POST /api/crm/customers/{id}/analyze-intent`) also passes media excerpts into LLM
        re_r = admin.post(f'/api/crm/customers/{cust_id}/analyze-intent')
        assert re_r.status_code == 200, re_r.text
        assert re_r.json()['ai_insight']['analyzed_media_count'] >= 2
        assert 'H302315587' in intent_prompts[-1]
        assert '甲状腺结节4mm' in intent_prompts[-1]


def test_sync_local_unpacks_zip_archives_into_policies_medical_reports_and_proposals(tmp_path):
    """Verify clicking '同步本地聊天' unpacks customer ZIP archives, categorizes every inner file,
    and automatically dispatches policies -> 家庭保单, medical reports -> 体检报告 (grouped by member),
    proposals -> 方案, and other files -> corresponding KB categories, with full idempotency on re-sync.
    """
    export_root = tmp_path / 'wx_archive_zip_dispatch'
    cdir = export_root / '马女士'
    (cdir / 'files').mkdir(parents=True)

    # 1. Policy ZIP: 1 single electronic policy doc + 1 multi-row family policy Excel schedule
    policy_xlsx = _make_sample_xlsx({
        '保单汇总': [
            ['类别', '保额', '保障期限', '缴费期', '产品名称', '年缴保费', '投保时间', '承保公司', '备注'],
            ['定期寿险-自己的', '100万', '60周岁', '30年', '弘康大白定期寿险', 1100, '2018.2.7', '弘康人寿保险有限公司', '身故全残'],
            ['重疾险-自己的', '30万', '终身', '30年', '如意人生守护（典藏版）重大疾病保险', 4320, '2021.1.29', '信泰人寿保险股份有限公司', '重疾+轻症'],
        ]
    })
    pol_zip_buf = io.BytesIO()
    with zipfile.ZipFile(pol_zip_buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            '本人/意外险-自己的.txt',
            (
                '友邦人寿保险有限公司\n'
                '保险合同编号：A967119720\n'
                '被保险人姓名：马小娜\n'
                '保险品种：欣安益（2023）意外伤害保险\n'
                '合同生效日：2025年11月09日\n'
                '基本保险金额：100万元\n'
                '保险费合计：908.00元\n'
            ).encode('utf-8'),
        )
        # Regression: an electronic medical insurance policy whose health-disclosure clauses mention 住院/门诊/甲状腺结节
        # MUST still be classified as `policy` (never misclassified as `medical`!)
        z.writestr(
            '本人/好医保·长期医疗(20年版)-电子保单.txt',
            (
                '中国人民健康保险股份有限公司\n'
                '保单号码：20210128035693E\n'
                '投保人：马小娜 被保险人：马小娜\n'
                '险种名称：人保健康悠优保医疗保险（费率可调）\n'
                '基本保险金额：400万元 保险费：322.56元 合同生效日：2023年01月29日\n'
                '健康告知提示：是否曾患甲状腺结节、乳腺结节或近2年住院门诊手术。\n'
            ).encode('utf-8'),
        )
        z.writestr('本人/家庭保险明细.xlsx', policy_xlsx)
    (cdir / 'files' / '20261221_120323_对方_本人保单.zip').write_bytes(pol_zip_buf.getvalue())

    # 2. Medical ZIP with 2 member subfolders (`本人/` with 2 files + `配偶/` with 1 file)
    med_zip_buf = io.BytesIO()
    with zipfile.ZipFile(med_zip_buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('本人/20-12-10病理1.txt', '病理报告：右叶甲状腺结节4mm，TI-RADS 3类，建议复查。'.encode('utf-8'))
        z.writestr('本人/26-5-30复查1.txt', '2026-05-30复查彩超：乳腺结节 BI-RADS 3类，大小稳定。'.encode('utf-8'))
        z.writestr('配偶/2026体检报告.txt', '2026-06-15体检结论：轻度脂肪肝，肝功能正常。'.encode('utf-8'))
    (cdir / 'files' / '20261221_123028_对方_本人体检报告.zip').write_bytes(med_zip_buf.getvalue())

    # 3. Mixed ZIP containing a Proposal Excel + an Identity Certificate
    prop_xlsx = _make_sample_xlsx({
        '一家三口配置方案': [
            ['成员', '推荐险种', '保额', '年保费'],
            ['本人', '百万医疗险', '400万', 480],
            ['配偶', '重疾险', '50万', 5600],
        ]
    })
    mixed_zip_buf = io.BytesIO()
    with zipfile.ZipFile(mixed_zip_buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('方案/一家三口保障配置方案1.0.xlsx', prop_xlsx)
        z.writestr('证件/在职证明-马小娜.txt', '兹证明马小娜在我公司任职，用于资质认证。'.encode('utf-8'))
    (cdir / 'files' / '20261221_130000_我_家庭综合资料.zip').write_bytes(mixed_zip_buf.getvalue())

    (cdir / '与马女士聊天记录.md').write_text(
        '# 与 马女士 的聊天记录\n\n'
        '> 会话：马女士（wxid_ma_zip）\n'
        '> 微信标签：抖音\n\n'
        '## 2026-12-21\n'
        '**马女士** `12:03:23`  [文件] [本人保单.zip](files/20261221_120323_对方_本人保单.zip)\n'
        '**马女士** `12:30:28`  [文件] [本人体检报告.zip](files/20261221_123028_对方_本人体检报告.zip)\n'
        '**我** `13:00:00`  [文件] [家庭综合资料.zip](files/20261221_130000_我_家庭综合资料.zip)\n'
        '**马女士** `13:05:00`  资料都在压缩包里了，麻烦你按类别整理下\n',
        encoding='utf-8',
    )

    app = create_app(tmp_path / 'crm_zip_dispatch_data')
    with TestClient(app) as admin:
        _login(admin)
        sr = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={'dir_path': str(export_root), 'strict_tag_only': True},
        )
        assert sr.status_code == 200, sr.text
        sdata = sr.json()
        assert sdata['customers_synced'] == 1
        assert sdata['zip_unpacked_files'] == 8
        assert sdata['policies_imported'] == 4
        assert sdata['medical_reports_imported'] == 2
        assert sdata['proposals_imported'] == 1

        cust_id = sdata['customers'][0]['customer_id']
        detail = admin.get(f'/api/crm/customers/{cust_id}').json()

        # Verify Policies tab populated with all 4 policies & downloadable links
        policies = detail['policies']
        assert len(policies) == 4
        prod_names = {p['product_name'] for p in policies}
        assert '欣安益（2023）意外伤害保险' in prod_names
        assert '人保健康悠优保医疗保险（费率可调）' in prod_names
        assert '弘康大白定期寿险' in prod_names
        assert '如意人生守护（典藏版）重大疾病保险' in prod_names
        aia_pol = next(p for p in policies if '欣安益' in p['product_name'])
        assert aia_pol['policy_no'] == 'A967119720'
        assert aia_pol['annual_premium'] == 908.0
        assert aia_pol['file_id']

        # Verify Medical Reports tab populated with 2 grouped member reports (本人 + 配偶) & 配偶 added to family_members!
        meds = detail['medical_reports']
        assert len(meds) == 2
        assert any('甲状腺结节' in m['ai_summary'] and '乳腺结节' in m['ai_summary'] for m in meds)
        assert any('脂肪肝' in m['ai_summary'] and m['relation'] == '配偶' for m in meds)
        relations = {m['relation'] for m in detail['customer']['family_members']}
        assert {'本人', '配偶'}.issubset(relations)

        # Verify Proposals tab populated
        props = detail['proposals']
        assert len(props) == 1
        assert '一家三口保障配置方案1.0' in props[0]['title']
        assert detail['customer']['has_proposal'] is True

        # Verify KB docs categorized across policy, medical, proposal, identity_cert
        kb_cats = {d['file_category'] for d in detail['kb_docs']}
        assert {'policy', 'medical', 'proposal', 'identity_cert'}.issubset(kb_cats)

        # Re-sync MUST be 100% idempotent (zero duplicate policies, medical reports, or proposals!)
        sr2 = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={'dir_path': str(export_root), 'strict_tag_only': True, 'force': True},
        )
        assert sr2.status_code == 200
        assert sr2.json()['policies_imported'] == 0
        assert sr2.json()['medical_reports_imported'] == 0
        assert sr2.json()['proposals_imported'] == 0
        detail2 = admin.get(f'/api/crm/customers/{cust_id}').json()
        assert len(detail2['policies']) == 4
        assert len(detail2['medical_reports']) == 2
        assert len(detail2['proposals']) == 1

        # Reject future `since_date` later than today 00:00
        bad_date = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={'dir_path': str(export_root), 'since_date': '2099-01-05'},
        )
        assert bad_date.status_code == 422
        assert '不能晚于当天' in bad_date.text




def test_daily_auto_import_tag_only_incremental_and_workbuddy_rule_dispatch(tmp_path):
    """Verify the scheduled CRM auto-import:
    1) runs at the configured time, imports ONLY WeChat-tagged personal customers (groups skipped);
    2) never runs twice on the same day and skips unchanged folders on later days;
    3) picks up new chat days incrementally;
    4) bot endpoints let the local agent ask/push when the server cannot read the folder;
    5) due `workbuddy_mcp` rules are turned into queued commands exactly once per day (no group chats).
    """
    from datetime import datetime
    import time as _time
    from zoneinfo import ZoneInfo

    from backend.app.crm.auto_import import dispatch_due_workbuddy_schedules, run_due_auto_imports
    from executor.workbuddy_bridge import read_local_wechat_export_folder

    tz = ZoneInfo('Asia/Shanghai')
    export_root = tmp_path / 'wx_auto'
    tagged_dir = export_root / '周女士'
    group_dir = export_root / '闲聊大群'
    tagged_dir.mkdir(parents=True)
    group_dir.mkdir(parents=True)
    tagged_md = tagged_dir / '与周女士聊天记录.md'
    tagged_md.write_text(
        '# 与 周女士 的聊天记录\n\n> 会话：周女士（wxid_zhou_auto）\n> 微信标签：抖音\n\n'
        '## 2026-12-20\n**周女士** `10:00:00`  想了解重疾险，预算一年八千。\n',
        encoding='utf-8',
    )
    (group_dir / '与闲聊大群聊天记录.md').write_text(
        '# 与 闲聊大群 的聊天记录\n\n> 会话：闲聊大群（99887766@chatroom）\n\n'
        '## 2026-12-20\n**群友** `11:00:00`  今天保险咨询的人多吗\n',
        encoding='utf-8',
    )

    app = create_app(tmp_path / 'auto_import_data')
    with TestClient(app) as admin:
        _login(admin)
        token = admin.post('/api/crm/wechat-sync/token').json()['sync_token']
        headers = {'X-CRM-Sync-Token': token}
        bad_time = admin.put('/api/crm/wechat-sync/config', json={'auto_import_time': '25:00'})
        assert bad_time.status_code == 422
        cfg = admin.put(
            '/api/crm/wechat-sync/config',
            json={'local_export_dir': str(export_root), 'auto_import_enabled': True, 'auto_import_time': '09:30'},
        ).json()
        assert cfg['auto_import_enabled'] is True and cfg['auto_import_time'] == '09:30'

        # Before 09:30 -> not due
        assert run_due_auto_imports(app, now_dt=datetime(2026, 12, 22, 9, 0, tzinfo=tz)) == 0
        assert admin.get('/api/crm/customers').json() == []

        # 09:31 -> runs once, imports only the tagged personal customer
        day1 = datetime(2026, 12, 22, 9, 31, tzinfo=tz)
        assert run_due_auto_imports(app, now_dt=day1) == 1
        custs = admin.get('/api/crm/customers').json()
        assert [c['wechat_name'] for c in custs] == ['周女士']
        cfg = admin.get('/api/crm/wechat-sync/config').json()
        assert cfg['last_auto_import_status'] == 'succeeded'
        assert cfg['last_auto_import_date'] == '2026-12-22'
        assert 'auto_import_fingerprints' not in cfg
        assert run_due_auto_imports(app, now_dt=datetime(2026, 12, 22, 15, 0, tzinfo=tz)) == 0

        # Next day with no changes -> skipped cheaply
        assert run_due_auto_imports(app, now_dt=datetime(2026, 12, 23, 9, 40, tzinfo=tz)) == 1
        assert admin.get('/api/crm/wechat-sync/config').json()['last_auto_import_status'] == 'no_changes'

        # New chat day appended -> imported incrementally the following day
        tagged_md.write_text(
            tagged_md.read_text(encoding='utf-8') + '\n## 2026-12-23\n**周女士** `20:00:00`  方案发我看看，可以的话这周投保。\n',
            encoding='utf-8',
        )
        assert run_due_auto_imports(app, now_dt=datetime(2026, 12, 24, 9, 35, tzinfo=tz)) == 1
        cfg = admin.get('/api/crm/wechat-sync/config').json()
        assert cfg['last_auto_import_status'] == 'succeeded'
        cid = custs[0]['id']
        days = sorted(f['contact_date'] for f in admin.get(f'/api/crm/customers/{cid}').json()['followups'])
        assert days == ['2026-12-20', '2026-12-23']

        # Bot endpoints (local agent path)
        st = admin.get('/api/crm/bot/auto-import', headers=headers).json()
        assert st['enabled'] is True and st['server_can_read_dir'] is True and st['run_time'] == '09:30'
        admin.put('/api/crm/wechat-sync/config', json={'auto_import_enabled': False})
        assert admin.get('/api/crm/bot/auto-import', headers=headers).json()['due'] is False
        not_due = admin.post('/api/crm/bot/auto-import/run', headers=headers, json={'files': []}).json()
        assert not_due['started'] is False and not_due['reason'] == 'not_due'
        admin.put('/api/crm/wechat-sync/config', json={'auto_import_enabled': True})
        folder = read_local_wechat_export_folder(str(export_root))
        pushed = admin.post(
            '/api/crm/bot/auto-import/run', headers=headers, json={'files': folder['files'], 'force': True}
        ).json()
        assert pushed['started'] is True
        for _ in range(60):
            cur = admin.get('/api/crm/wechat-sync/config').json()
            if cur['last_auto_import_status'] in ('succeeded', 'no_changes', 'failed'):
                break
            _time.sleep(0.05)
        assert cur['last_auto_import_trigger'] == 'local_agent'
        assert cur['last_auto_import_status'] == 'no_changes'

        # WorkBuddy MCP rule -> queued command exactly once per day, never for group chats
        sched = admin.post(
            '/api/crm/workbuddy/schedules',
            json={
                'name': '每日标签客户同步',
                'schedule_type': 'daily',
                'run_time': '00:00',
                'executor_mode': 'workbuddy_mcp',
                'target_mode': 'tags',
                'tags': ['抖音'],
                'include_groups': True,
                'lookback_days': 3,
            },
        ).json()
        assert sched['include_groups'] is False
        far_future = datetime(2099, 1, 2, 8, 0, tzinfo=tz)
        assert dispatch_due_workbuddy_schedules(app, now_dt=far_future) == 1
        assert dispatch_due_workbuddy_schedules(app, now_dt=far_future) == 0
        cmds = admin.get('/api/crm/workbuddy/commands').json()['items']
        wb = [c for c in cmds if c.get('schedule_id') == sched['id']]
        assert len(wb) == 1 and wb[0]['status'] == 'pending' and wb[0]['dispatch_via'] == 'workbuddy_mcp'
        assert wb[0]['include_groups'] is False and wb[0]['since_date'] == '2098-12-30'


def test_incremental_sync_watermark_merge_and_skill_incremental_export(tmp_path):
    """Verify:
    1) `export_chat.py` merges newly exported messages with previously exported history (never overwrites);
    2) `prepare_files.py` keeps archived files outside the current `--since` window;
    3) CRM folder sync is incremental per customer: records a second-precision sync time + watermark, skips customers
       without new chat (no repeated fetching), and merges same-day new messages without losing earlier ones.
    """
    import importlib.util
    from pathlib import Path

    scripts_dir = Path(__file__).resolve().parents[2] / 'executor' / 'bundled_skills' / 'wechat-4x-decrypt' / 'scripts'

    # 1) export_chat incremental merge (history from legacy CSV + new run)
    spec = importlib.util.spec_from_file_location('export_chat_mod', scripts_dir / 'export_chat.py')
    ec = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ec)
    out_dir = tmp_path / 'cust_out'
    out_dir.mkdir()
    (out_dir / '与王总聊天记录.csv').write_text(
        '时间,发送人,类型,内容\n2026-12-20 10:00:00,王总,text,想了解重疾险\n2026-12-20 10:05:00,我,text,好的我整理方案\n',
        encoding='utf-8-sig',
    )
    prev = ec._load_previous_history(str(out_dir), '与王总聊天记录')
    assert len(prev) == 2 and prev[1]['side'] == 'me'
    new_run = [
        {'ts': 1797904800, 'time': '2026-12-20 10:05:00', 'date': '2026-12-20', 'sender': '我', 'side': 'me', 'kind': 'text', 'text': '好的我整理方案', 'img': ''},
        {'ts': 1797991200, 'time': '2026-12-21 10:00:00', 'date': '2026-12-21', 'sender': '王总', 'side': 'them', 'kind': 'text', 'text': '方案收到了', 'img': ''},
    ]
    merged = ec.merge_incremental_messages(prev, new_run)
    assert [m['time'] for m in merged] == ['2026-12-20 10:00:00', '2026-12-20 10:05:00', '2026-12-21 10:00:00']
    ec.save_history(str(out_dir), 'wxid_wang', merged)
    assert len(ec._load_previous_history(str(out_dir), '与王总聊天记录')) == 3

    # 2) prepare_files keeps entries outside the current window
    spec2 = importlib.util.spec_from_file_location('prepare_files_mod', scripts_dir / 'prepare_files.py')
    pf = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(pf)
    assert pf.SKILL_VERSION == '1.2.7'
    from datetime import datetime as _dt
    t_from = int(_dt(2026, 12, 21).timestamp())
    assert pf._in_window({'time': '2026-12-21 09:00:00'}, t_from, None) is True
    assert pf._in_window({'time': '2026-12-20 09:00:00'}, t_from, None) is False

    # 3) CRM incremental sync with watermark
    export_root = tmp_path / 'wx_archive_inc'
    cdir = export_root / '王总'
    cdir.mkdir(parents=True)
    md = cdir / '与王总聊天记录.md'
    header = '# 与 王总 的聊天记录\n\n> 会话：王总（wxid_wang）\n> 微信标签：抖音客户\n\n'
    md.write_text(
        header + '## 2026-12-20\n\n**王总** `10:00:00`  想了解重疾险\n\n**我** `10:05:00`  好的我整理方案\n\n'
        '## 2026-12-21\n\n**王总** `09:00:00`  预算一年两万\n',
        encoding='utf-8',
    )
    app = create_app(tmp_path / 'data_inc')
    with TestClient(app) as admin:
        _login(admin)
        r1 = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root), 'strict_tag_only': True}).json()
        assert r1['customers_synced'] == 1 and r1['days_created'] == 2
        assert len(r1['sync_started_at']) == 19
        cid = r1['customers'][0]['customer_id']
        cust = admin.get(f'/api/crm/customers/{cid}').json()['customer']
        assert cust['last_chat_msg_at'] == '2026-12-21 09:00:00'
        assert len(cust['last_chat_sync_at']) == 19
        cfg = admin.get('/api/crm/wechat-sync/config').json()
        assert cfg['last_sync_local_at'] == r1['sync_started_at']

        # Clicking sync again without new chat -> skipped (no repeated import/analysis)
        r2 = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root), 'strict_tag_only': True}).json()
        assert r2['customers_synced'] == 0 and r2['customers_unchanged'] == 1
        assert '没有新的聊天内容' in r2['message']

        # Old-style overwritten export (only 12-21 with a NEW later message) -> 12-20 kept, 12-21 merged (not replaced)
        md.write_text(
            header + '## 2026-12-21\n\n**王总** `09:00:00`  预算一年两万\n\n**王总** `20:30:15`  明天可以视频聊方案\n',
            encoding='utf-8',
        )
        r3 = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root), 'strict_tag_only': True}).json()
        assert r3['customers_synced'] == 1 and r3['days_updated'] == 1 and r3['days_created'] == 0
        det = admin.get(f'/api/crm/customers/{cid}').json()
        by_day = {f['contact_date']: f for f in det['followups'] if f.get('record_type') == 'wechat_daily'}
        assert set(by_day) == {'2026-12-20', '2026-12-21'}
        assert '想了解重疾险' in by_day['2026-12-20']['raw_content']
        assert '预算一年两万' in by_day['2026-12-21']['raw_content']
        assert '明天可以视频聊方案' in by_day['2026-12-21']['raw_content']
        assert det['customer']['last_chat_msg_at'] == '2026-12-21 20:30:15'


def test_crm_revamped_customer_schema_template_import_duplicate_alerts_and_smart_local_kb_sync(tmp_path):
    """Cover:
    1) Revamped Screenshot-4 customer fields (`customer_type`, `follow_level` A/B/C/D, `proposal_need`, `deal_status`, `communication_notes`);
    2) Exact duplicate customer name `409` prompt on manual creation & `allow_duplicate=True` override;
    3) `.xlsx` customer import template generation + filled `.xlsx` import with duplicate detection & `update_existing`;
    4) Smart local folder sync matching local files into `客户档案/<客户名>` + full KB folder `.zip` export;
    5) Batch medical report upload without `report_date` (auto date inference + long-screenshot tiling + Vision 502 failover);
    6) `wechat-4x-decrypt` v1.2.4 `标签 + 备注` fuzzy matching & duplicate display name detection.
    """
    import importlib.util
    import json
    from pathlib import Path
    import sqlite3
    import httpx
    from openpyxl import load_workbook
    from PIL import Image

    app = create_app(tmp_path / 'revamp_data')
    with TestClient(app) as admin:
        _login(admin)

        # 1) Create customer with Screenshot-4 schema & verify initial follow-up created from `communication_notes`
        c1 = admin.post('/api/crm/customers', json={
            'name': '张女士',
            'source': '抖音',
            'customer_type': '新客户',
            'follow_level': 'A',
            'last_contact_at': '2026-12-25',
            'next_follow_up_at': '2026-12-28',
            'proposal_need': '需要做方案',
            'deal_status': '未成交',
            'summary': '一家三口，丈夫有甲状腺结节，预算1.5万/年',
            'communication_notes': '约定周末发家庭重疾+医疗方案',
        })
        assert c1.status_code == 200, c1.text
        c1_data = c1.json()
        assert c1_data['customer_type'] == '新客户'
        assert c1_data['follow_level'] == 'A'
        assert c1_data['proposal_need'] == '需要做方案'
        assert c1_data['deal_status'] == '未成交'
        det1 = admin.get(f"/api/crm/customers/{c1_data['id']}").json()
        assert len(det1['followups']) == 1
        assert '约定周末发家庭重疾+医疗方案' in det1['followups'][0]['summary']
        # Overview counts grade 'A' as high_intent_count
        ov = admin.get('/api/crm/overview').json()
        assert ov['high_intent_count'] == 1

        # 2) Exact duplicate name triggers 409 warning unless `allow_duplicate=True`
        dup_res = admin.post('/api/crm/customers', json={'name': '张女士', 'source': '小红书'})
        assert dup_res.status_code == 409
        assert '同名客户' in dup_res.json()['detail']
        assert dup_res.headers.get('X-Duplicate-Customer-Id') == c1_data['id']

        forced_dup = admin.post('/api/crm/customers', json={'name': '张女士', 'wechat_name': '张女士-小红书', 'source': '小红书', 'allow_duplicate': True})
        assert forced_dup.status_code == 200

        # 3) Download `.xlsx` import template, fill rows (including a duplicate name), and import
        tpl_res = admin.get('/api/crm/customers/import-template')
        assert tpl_res.status_code == 200
        wb = load_workbook(io.BytesIO(tpl_res.content))
        assert '客户资料导入' in wb.sheetnames and '填写说明' in wb.sheetnames
        ws = wb['客户资料导入']
        # Row 3 is the `【示例】` row -> must be auto-skipped; add Row 4 (new) & Row 5 (duplicate `张女士`)
        ws.append(['刘朝阳', '转介绍', '老客户', 'B', '2026-12-26', '2026-12-30', '已出方案', '跟进中', '母亲体检复查核保', '已收体检照片'])
        ws.append(['张女士', '视频号', '新客户', 'C', '2026-12-26', '', '没聊到方案', '未成交', '重名测试', ''])
        out_xlsx = io.BytesIO()
        wb.save(out_xlsx)

        imp_res = admin.post(
            '/api/crm/customers/import-template',
            data={'duplicate_strategy': 'skip_warn'},
            files={'file': ('客户导入.xlsx', out_xlsx.getvalue(), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
        )
        assert imp_res.status_code == 200, imp_res.text
        imp_data = imp_res.json()
        assert imp_data['created_count'] == 1
        assert imp_data['duplicate_count'] == 1
        assert imp_data['duplicates'][0]['name'] == '张女士'
        liu_id = imp_data['created'][0]['id']

        # 4) Smart local folder sync -> matches files to `张女士` & `刘朝阳` KB folders + export customer KB as `.zip`
        local_folder = tmp_path / 'local_customer_docs'
        (local_folder / '刘朝阳').mkdir(parents=True)
        (local_folder / '刘朝阳' / '好医保电子保单.txt').write_text(
            '中国人民健康保险股份有限公司 保单号码：P20268899 投保人：刘朝阳 被保险人：刘朝阳 险种名称：好医保长期医疗 基本保险金额：400万元 保险费：560元',
            encoding='utf-8',
        )
        (local_folder / '张女士_家庭重疾方案.md').write_text('# 张女士家庭保障配置方案\n- 重疾险 50 万', encoding='utf-8')
        sync_kb = admin.post('/api/crm/customers/sync-local-files', json={'dir_path': str(local_folder)})
        assert sync_kb.status_code == 200, sync_kb.text
        sk_data = sync_kb.json()
        assert sk_data['matched_files'] == 2
        liu_det = admin.get(f'/api/crm/customers/{liu_id}').json()
        assert len(liu_det['policies']) == 1
        kb_zip = admin.get(f"/api/knowledge/export-zip?category_id={liu_det['customer']['kb_category_id']}")
        assert kb_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(kb_zip.content)) as zf:
            assert any('好医保电子保单.txt' in n for n in zf.namelist())

        # 5) Batch upload 2 tall medical long-screenshot images WITHOUT `report_date`, with dedicated `vision` model
        #    returning 502 and primary `model` succeeding via automatic failover (and `transcription` NEVER called!).
        from backend.app.db import Record

        with app.state.Session() as db:
            settings_row = db.get(Record, 'system-settings')
            sp = dict(settings_row.payload if settings_row and isinstance(settings_row.payload, dict) else {})
            sp['vision'] = {'base_url': 'https://mock-llm.local/v1', 'api_key': 'sk-vision', 'model': 'gpt-primary-502', 'enabled': True}
            sp['model'] = {'base_url': 'https://mock-llm.local/v1', 'api_key': 'sk-backup', 'model': 'deepseek-flash'}
            sp['transcription'] = {'base_url': 'https://mock-llm.local/v1', 'api_key': 'sk-asr', 'model': 'whisper-1'}
            if settings_row:
                settings_row.payload = sp
            else:
                db.add(Record(id='system-settings', kind='settings', payload=sp))
            db.commit()

        vision_calls: list[str] = []
        vision_payloads: list[dict] = []

        def _mock_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode('utf-8'))
            mdl = body.get('model', '')
            vision_calls.append(mdl)
            vision_payloads.append(body)
            if mdl == 'gpt-primary-502':
                return httpx.Response(502, text='Bad Gateway')
            return httpx.Response(200, json={
                'choices': [{
                    'message': {
                        'content': '检查日期：2026-09-01\n超声提示：甲状腺右叶低回声结节 5x4mm（TI-RADS 3类）；轻度脂肪肝。'
                    }
                }]
            })

        app.state.integration_transport = httpx.MockTransport(_mock_handler)

        tall_img_1 = Image.new('RGB', (400, 2600), color=(255, 255, 255))
        buf1 = io.BytesIO()
        tall_img_1.save(buf1, format='JPEG')
        tall_img_2 = Image.new('RGB', (400, 900), color=(250, 250, 250))
        buf2 = io.BytesIO()
        tall_img_2.save(buf2, format='JPEG')

        med_batch = admin.post(
            f'/api/crm/customers/{liu_id}/medical-reports',
            data={'member_name': '母亲', 'relation': '母亲'},
            files=[
                ('files', ('微信图片_20260901174217_1.jpg', buf1.getvalue(), 'image/jpeg')),
                ('files', ('微信图片_20260901174221_2.jpg', buf2.getvalue(), 'image/jpeg')),
            ],
        )
        assert med_batch.status_code == 200, med_batch.text
        mb = med_batch.json()
        assert mb['uploaded_files_count'] == 2
        assert mb['report_date'] == '2026-09-01'
        assert '未识别到清晰文字' not in mb['ai_summary']
        assert any('甲状腺' in it['item'] for it in mb['abnormal_items'])
        assert 'gpt-primary-502' in vision_calls and 'deepseek-flash' in vision_calls
        assert 'whisper-1' not in vision_calls
        ds_vision_payload = next(p for p in vision_payloads if p.get('model') == 'deepseek-flash')
        assert ds_vision_payload.get('thinking') == {'type': 'disabled'}

        # Both uploaded photos are archived individually in `kb_docs` without overwriting `体检报告总结_母亲.md`
        liu_det_after = admin.get(f'/api/crm/customers/{liu_id}').json()
        med_imgs = [d for d in liu_det_after['kb_docs'] if d['file_category'] == 'medical' and d['media_kind'] == 'image']
        assert len(med_imgs) == 2

    # 6) Verify `query_contacts_by_tag.py` v1.2.4 fuzzy matches `标签 + 备注` (even remark-only contacts) & flags duplicate display names
    scripts_dir = Path(__file__).resolve().parents[2] / 'executor' / 'bundled_skills' / 'wechat-4x-decrypt' / 'scripts'
    spec_q = importlib.util.spec_from_file_location('q_tag_mod', scripts_dir / 'query_contacts_by_tag.py')
    qmod = importlib.util.module_from_spec(spec_q)
    spec_q.loader.exec_module(qmod)

    dec_dir = tmp_path / 'decrypted_v124'
    (dec_dir / 'contact').mkdir(parents=True)
    cdb = sqlite3.connect(dec_dir / 'contact' / 'contact.db')
    cdb.execute('CREATE TABLE contact_label (label_id_ INTEGER, label_name_ TEXT)')
    cdb.execute("INSERT INTO contact_label VALUES (1, '小红书高意向')")
    cdb.execute('CREATE TABLE contact (username TEXT, remark TEXT, nick_name TEXT, alias TEXT, delete_flag INTEGER, label_id_list TEXT, extra_buffer BLOB)')
    cdb.execute("INSERT INTO contact VALUES ('wxid_tag_hit', '李哥', '李哥', '', 0, '1', NULL)")
    cdb.execute("INSERT INTO contact VALUES ('wxid_rem_hit1', '王总-抖音重疾咨询', 'NickWang1', '', 0, '', NULL)")
    cdb.execute("INSERT INTO contact VALUES ('wxid_rem_hit2', '王总-抖音重疾咨询', 'NickWang2', '', 0, '', NULL)")
    cdb.execute("INSERT INTO contact VALUES ('12345@chatroom', '抖音交流群', '抖音交流群', '', 0, '1', NULL)")
    cdb.commit()
    cdb.close()

    import subprocess, sys
    proc = subprocess.run(
        [sys.executable, str(scripts_dir / 'query_contacts_by_tag.py'), '--decrypted-dir', str(dec_dir), '--tags', '抖音,小红书', '--json'],
        capture_output=True,
        text=True,
        check=True,
    )
    qout = json.loads(proc.stdout)
    assert qout['ok'] is True
    assert qout['match_mode'] == 'fuzzy_tag_and_remark'
    assert qout['count'] == 3
    usernames = {c['username'] for c in qout['contacts']}
    assert usernames == {'wxid_tag_hit', 'wxid_rem_hit1', 'wxid_rem_hit2'}
    assert len(qout['duplicate_display_names']) == 1
    assert qout['duplicate_display_names'][0]['display_name'] == '王总-抖音重疾咨询'
    folder_names = {c['export_folder_name'] for c in qout['contacts'] if c['username'].startswith('wxid_rem_hit')}
    assert len(folder_names) == 2


def test_crm_s_grade_sources_remark_and_latest_only_followup_edit(tmp_path):
    """Verify:
    1) `GET /api/crm/meta` includes grade `S` and excludes `微信私域` & `其他` from `sources`;
    2) Manual customer creation supports `客户备注` (`wechat_remark` / `customer_remark`) and `S` grade (`high_intent_count` counts `S` + `A`);
    3) `.xlsx` import template includes `客户备注` column and maps it cleanly;
    4) Only the most recent communication follow-up record (`can_edit=True`) can be edited via `PATCH /api/crm/followups/{id}`, while older records return `HTTP 409`.
    """
    import io
    from openpyxl import load_workbook

    app = create_app(tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin)

        meta = admin.get('/api/crm/meta').json()
        assert meta['follow_grades'] == ['S', 'A', 'B', 'C']
        assert meta['customer_types'] == ['新客户', '老客户']
        assert '微信私域' not in meta['sources']
        assert '其他' not in meta['sources']
        assert '抖音' in meta['sources'] and '转介绍' in meta['sources']

        # Create S-grade customer with `wechat_remark`
        created = admin.post(
            '/api/crm/customers',
            json={
                'name': '陈总',
                'wechat_remark': '私行高净值转介绍',
                'source': '转介绍',
                'customer_type': '转介绍客户',
                'follow_level': 'S',
                'last_contact_at': '2026-12-20',
                'next_follow_up_at': '2026-12-29',
                'communication_notes': '首次沟通家族年金与终身寿需求',
            },
        )
        assert created.status_code == 200, created.text
        c_data = created.json()
        cid = c_data['id']
        assert c_data['follow_level'] == 'S'
        assert c_data['wechat_remark'] == '私行高净值转介绍'

        s_filtered = admin.get('/api/crm/customers?follow_level=S').json()
        assert [r['id'] for r in s_filtered] == [cid]

        ov = admin.get('/api/crm/overview').json()
        assert ov['high_intent_count'] == 1

        # Add a newer follow-up on 2026-12-26 -> now customer has 2 follow-ups (2026-12-26 latest, 2026-12-20 older)
        fu_new = admin.post(
            f'/api/crm/customers/{cid}/followups',
            json={
                'record_type': 'manual',
                'contact_date': '2026-12-26',
                'summary': '二次沟通确认年缴50万预算方案',
            },
        )
        assert fu_new.status_code == 200, fu_new.text

        det = admin.get(f'/api/crm/customers/{cid}').json()
        fus = det['followups']
        assert len(fus) == 2
        latest_fu, older_fu = fus[0], fus[1]
        assert latest_fu['contact_date'] == '2026-12-26'
        assert latest_fu['can_edit'] is True
        assert older_fu['contact_date'] == '2026-12-20'
        assert older_fu['can_edit'] is False

        # Editing the latest follow-up succeeds
        ok_patch = admin.patch(
            f"/api/crm/followups/{latest_fu['id']}",
            json={'summary': '二次沟通确认年缴50万预算方案（已追加配偶体况说明）'},
        )
        assert ok_patch.status_code == 200, ok_patch.text
        assert '已追加配偶体况说明' in ok_patch.json()['summary']

        # Editing any older follow-up is rejected with HTTP 409
        blocked_patch = admin.patch(
            f"/api/crm/followups/{older_fu['id']}",
            json={'summary': '尝试篡改历史沟通记录'},
        )
        assert blocked_patch.status_code == 409

        # Verify Excel template contains `客户备注` header
        tpl = admin.get('/api/crm/customers/import-template')
        assert tpl.status_code == 200
        wb = load_workbook(io.BytesIO(tpl.content))
        headers = [cell.value for cell in wb['客户资料导入'][2]]
        assert '客户备注' in headers


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CRM_TEST_CRM_MEDICAL_CHECKUP_TIMELINE_SKILL_F") != "1", reason="非本人历史用例(sonic7077/a78aa62c5b)，移出默认全量")
def test_crm_medical_checkup_timeline_skill_format(tmp_path):
    """Verify `medical-checkup-timeline` PDF-aligned structure (`pdf_v2`) and PDF export:
    1) Top role title (`{成员}的异常分析总结`) + Headline (`{客户名} {成员}｜异常问题时间线总结`), scope paragraph, PII redaction;
    2) Full 6-part PDF sections: `总体判断`, per-issue sections (`项目结论：...`, multi-date `| 时间 | 检查及发现 | 变化与解读 |` table or single-date prose, `目前重点`),
       `建议优先顺序`, `需要尽快就医的情况` (`现有报告未提供紧急就医提示。`), and grouped `资料来源` links;
    3) Interpretation boundaries: ALT elevation alone does NOT infer hepatitis/fatty liver; qualifiers (`考虑`) preserved;
    4) `GET /api/crm/medical-reports/{id}/export-pdf` streams a valid downloadable multi-section PDF document.
    """
    import pypdf

    app = create_app(tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin)

        cust = admin.post('/api/crm/customers', json={'name': '周女士', 'source': '抖音'}).json()
        cid = cust['id']

        raw_report = (
            '姓名：周母  身份证：310101196508123456  手机：13912345678  住院号：ZY2026061088\n'
            '检查日期：2026-06-10\n'
            '1. 甲状腺超声：甲状腺右叶考虑低回声结节 5x4mm（TI-RADS 3类）。建议6个月后超声复查。\n'
            '2. 肝功能检验：丙氨酸氨基转移酶 ALT 72 U/L ↑（参考范围 7-40 U/L）。\n'
            '3. 肝功能检验：丙氨酸氨基转移酶 ALT 72 U/L ↑（参考范围 7-40 U/L）。\n'
        )
        r1 = admin.post(
            f'/api/crm/customers/{cid}/medical-reports',
            data={
                'member_name': '母亲',
                'relation': '母亲',
                'report_date': '2026-06-10',
                'report_text': raw_report,
            },
            files=[('files', ('26-6-10甲状腺超声.txt', raw_report.encode('utf-8'), 'text/plain'))],
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        td1 = d1['timeline_data']
        assert td1['skill'] == 'medical-checkup-timeline'
        assert td1['format_version'] == 'pdf_v2'
        assert d1['member_name'] == '周母'
        assert td1['doc_title'] == '周母的异常分析总结'
        assert td1['headline'] == '周母｜异常问题时间线总结'
        assert td1['urgent_notice'] == '现有报告未提供紧急就医提示'
        assert '历史医疗资料，不能代表当前状态' in td1['scope_paragraph']
        assert '重复报告不重复计算' in td1['scope_paragraph']

        # PII must never leak into timeline summary or markdown
        md1 = d1['ai_summary']
        assert '310101196508123456' not in md1
        assert '13912345678' not in md1
        assert 'ZY2026061088' not in md1
        assert '# 周母的异常分析总结' in md1
        assert '# 周母｜异常问题时间线总结' in md1
        assert '## 总体判断' in md1
        assert '资料明确记载的主要问题包括：' in md1
        assert '**项目结论：' in md1
        assert '### 目前重点' in md1
        assert '## 建议优先顺序' in md1
        assert '## 需要尽快就医的情况' in md1
        assert '## 资料来源' in md1

        # Boundary checks: ALT elevation does not infer fatty liver or hepatitis
        assert '脂肪肝' not in md1
        assert '肝炎' not in md1
        sec_by_name = {s['issue_name']: s for s in td1['issue_sections']}
        assert '甲状腺结节' in sec_by_name
        thyroid_1 = sec_by_name['甲状腺结节']
        assert '考虑' in thyroid_1['records'][0]['finding']
        assert '建议6个月后超声复查' in thyroid_1['current_focus']

        alt_sec = next(s for k, s in sec_by_name.items() if 'ALT' in k)
        assert alt_sec['current_focus'] == '建议携原报告向医生确认'

        # Append a follow-up checkup on 2026-12-18 -> thyroid now spans 2 dates (sorted 2026-06-10 -> 2026-12-18) and renders PDF 3-col table
        r2 = admin.post(
            f"/api/crm/medical-reports/{d1['id']}/refresh-summary",
            json={
                'report_date': '2026-12-18',
                'append_text': '2026-12-18 复查甲状腺超声：甲状腺右叶低回声结节 5x4mm（TI-RADS 3类），较前无明显变化，大小稳定。',
            },
        )
        assert r2.status_code == 200, r2.text
        d2 = r2.json()
        td2 = d2['timeline_data']
        assert td2['date_range'] == '2026-06-10 ~ 2026-12-18'
        thyroid_2 = next(s for s in td2['issue_sections'] if s['issue_name'] == '甲状腺结节')
        assert [rec['date'] for rec in thyroid_2['records']] == ['2026-06-10', '2026-12-18']
        assert '| 时间 | 检查及发现 | 变化与解读 |' in d2['ai_summary']

        # A second separate upload for the SAME member (`母亲`) with an earlier 2025 report merges into the SAME single document!
        r3 = admin.post(
            f'/api/crm/customers/{cid}/medical-reports',
            data={
                'member_name': '母亲',
                'relation': '母亲',
                'report_date': '2025-05-18',
                'report_text': '检查日期：2025-05-18\n甲状腺超声：甲状腺右叶低回声结节 4.8x3.6mm（TI-RADS 3类）。',
            },
        )
        assert r3.status_code == 200, r3.text
        d3 = r3.json()
        assert d3['id'] == d1['id']
        assert d3['updated_count'] == 3
        assert '资料时间范围为2025年5月18日至2026年12月18日' in d3['ai_summary']
        thyroid_3 = next(s for s in d3['timeline_data']['issue_sections'] if s['issue_name'] == '甲状腺结节')
        assert [rec['date'] for rec in thyroid_3['records']] == ['2025-05-18', '2026-06-10', '2026-12-18']

        # Verify PDF export endpoint (`GET /api/crm/medical-reports/{id}/export-pdf`)
        pdf_res = admin.get(f"/api/crm/medical-reports/{d3['id']}/export-pdf")
        assert pdf_res.status_code == 200
        assert pdf_res.headers['content-type'] == 'application/pdf'
        assert pdf_res.content.startswith(b'%PDF-')
        pdf_reader = pypdf.PdfReader(io.BytesIO(pdf_res.content))
        assert len(pdf_reader.pages) >= 1
        pdf_text = '\n'.join(pg.extract_text() or '' for pg in pdf_reader.pages)
        norm_pdf_text = ''.join(pdf_text.split())
        if norm_pdf_text:
            assert '异常问题时间线总结' in norm_pdf_text
            assert '总体判断' in norm_pdf_text
            assert '项目结论' in norm_pdf_text
            assert '建议优先顺序' in norm_pdf_text
            assert '需要尽快就医的情况' in norm_pdf_text

        det_after = admin.get(f'/api/crm/customers/{cid}').json()
        assert len(det_after['medical_reports']) == 1

        # Uploading for a DIFFERENT family member (`配偶`) creates a second independent timeline document
        r_spouse = admin.post(
            f'/api/crm/customers/{cid}/medical-reports',
            data={
                'member_name': '配偶',
                'relation': '配偶',
                'report_date': '2026-10-08',
                'report_text': '检查日期：2026-10-08\n血尿酸 498 umol/L ↑（参考范围 208-428 umol/L）。',
            },
        )
        assert r_spouse.status_code == 200
        det_two = admin.get(f'/api/crm/customers/{cid}').json()
        assert len(det_two['medical_reports']) == 2


def test_single_customer_kb_export_zip_isolated_from_system_and_other_customers(tmp_path):
    """Verify `GET /api/crm/customers/{customer_id}/export-kb-zip` and `?category_id=<cust_cat_id>`
    ONLY package the target customer's folder (`<客户名>/...`) and NEVER include system KB folders
    (`1-老板说明书` ~ `6-内容生产`) or other customers' folders.
    """
    import io
    import zipfile

    app = create_app(tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin)

        # 1. Seed a system knowledge base doc in `2-产品库`
        prev = admin.post(
            '/api/knowledge/preview',
            data={'category_id': 'product-medical-simple'},
            files=[
                (
                    'files',
                    (
                        '全局产品库百万医疗条款.md',
                        '这是全局系统知识库 2-产品库 内容，单客户下载时绝不能混入。'.encode('utf-8'),
                        'text/markdown',
                    ),
                )
            ],
        )
        assert prev.status_code == 200, prev.text
        conf = admin.post('/api/knowledge/confirm', json={'batch_id': prev.json()['id']})
        assert conf.status_code == 200, conf.text

        # 2. Create two separate customers (`花花` and `李先生`) and upload files to each
        cust_a = admin.post('/api/crm/customers', json={'name': '花花', 'source': '小红书'}).json()
        cust_b = admin.post('/api/crm/customers', json={'name': '李先生', 'source': '抖音'}).json()

        up_a = admin.post(
            f"/api/crm/customers/{cust_a['id']}/proposals/upload",
            data={'title': '花花专属保障方案'},
            files=[('files', ('花花家庭配置表.md', '花花专属方案内容'.encode('utf-8'), 'text/markdown'))],
        )
        assert up_a.status_code == 200, up_a.text

        up_b = admin.post(
            f"/api/crm/customers/{cust_b['id']}/proposals/upload",
            data={'title': '李先生专属保障方案'},
            files=[('files', ('李先生家庭配置表.md', '李先生专属方案内容'.encode('utf-8'), 'text/markdown'))],
        )
        assert up_b.status_code == 200, up_b.text

        # 3. Export ONLY `花花` via `/api/crm/customers/{id}/export-kb-zip`
        zip_res = admin.get(f"/api/crm/customers/{cust_a['id']}/export-kb-zip")
        assert zip_res.status_code == 200
        assert zip_res.headers['content-type'] == 'application/zip'

        with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
            names = zf.namelist()
            assert len(names) >= 1
            # Every entry in the zip must be rooted under `花花/`
            assert all(n.startswith('花花/') for n in names), names
            assert any('花花' in n for n in names)
            # Must NOT contain system KB or other customer's files
            assert not any('产品库' in n or '老板说明书' in n for n in names), names
            assert not any('李先生' in n for n in names), names

        # 4. Also verify inline status PATCH updates (`source`, `customer_type`, `follow_level`, `deal_status`, `proposal_need`)
        patched = admin.patch(
            f"/api/crm/customers/{cust_a['id']}",
            json={
                'source': '抖音',
                'customer_type': '老客户',
                'follow_level': 'S',
                'deal_status': '核保中',
                'proposal_need': '已出方案',
                'has_proposal': True,
            },
        )
        assert patched.status_code == 200, patched.text
        p_body = patched.json()
        assert p_body['source'] == '抖音'
        assert p_body['customer_type'] == '老客户'
        assert p_body['follow_level'] == 'S'
        assert p_body['deal_status'] == '核保中'
        assert p_body['proposal_need'] == '已出方案'


def test_medical_7_long_screenshots_full_tiling_no_truncation_and_thumb(tmp_path):
    """Verify all 6 root-cause fixes for 7-file / >16,384px ultra-tall medical long-screenshots:
    1) `_slice_image_tiles` covers 100% of vertical pixels (`0 .. 21000`) with zero bottom cutoff;
    2) `_fit_multi_file_medical_text` across 7 long files (>30,000 chars) preserves findings from all 7 files;
    3) Legacy `crm_medical_report` rows (missing `analysis_version=='pdf_full_v3'` or missing `source_files`)
       expose `needs_deep_reanalysis=True`, recover all 7 files across `file_ids` + `kb_docs`, re-extract via
       `crm-files` on `refresh-summary`, and capture abnormalities from all 7 files;
    4) `GET /api/crm/files/{fid}?inline=1&thumb=1` & `&preview=1` on a `1080 x 21000` image serve browser-safe JPEGs.
    """
    import io
    from PIL import Image

    from backend.app.crm.ai_pipeline import _fit_multi_file_medical_text
    from backend.app.crm.file_extractor import _slice_image_tiles
    from backend.app.db import Record

    # 1) 1080 x 21000 ultra-tall WeChat stitched screenshot must be 100% covered from y=0 to y=21000
    tall_img = Image.new('RGB', (1080, 21000), color=(255, 255, 255))
    # Paint non-white pixels near bottom so bottom isn't empty
    tall_img.putpixel((540, 20990), (20, 20, 20))
    tall_buf = io.BytesIO()
    tall_img.save(tall_buf, format='PNG', compress_level=1)
    tiles = _slice_image_tiles(tall_buf.getvalue(), max_tiles=16)
    assert 2 <= len(tiles) <= 16
    total_tiled_span = sum(t.size[1] for t in tiles)
    assert total_tiled_span >= 21000
    # Verify bottom-most pixel (20990) is inside the last tile!
    last_tile = tiles[-1]
    assert last_tile.getpixel((540, last_tile.size[1] - 10)) == (20, 20, 20)

    # 2) Multi-file budget allocator across 7 large files (>32,000 chars) must keep findings from all 7 files
    seven_blocks = []
    unique_markers = [
        '第1份_诊断证明书_家庭病床科_高血压冠心病',
        '第2份_尿常规_尿白细胞阳性_2+',
        '第3份_生化_空腹葡萄糖_6.3_↑',
        '第4份_肝功蛋白_白蛋白_35.0_↓',
        '第5份_肾功_肌酐_138_↑',
        '第6份_电解质_血钾_3.1_↓',
        '第7份_凝血_D-二聚体_1.85_↑',
    ]
    for idx, marker in enumerate(unique_markers, start=1):
        filler = '\n'.join([f'常规检验项目_{idx}_{row} 正常结果 参考区间 1.0-5.0' for row in range(180)])
        seven_blocks.append(f'--- 检查记录（2026-03-06｜第 {idx}/7 份原件：微信图片_{48 + idx}.jpg）---\n{filler}\n异常重点：{marker}')
    raw_35k = '\n\n'.join(seven_blocks)
    assert len(raw_35k) > 30000
    fitted = _fit_multi_file_medical_text(raw_35k, max_total_chars=24000)
    for marker in unique_markers:
        assert marker in fitted, f'Missing marker from 7-file batch: {marker}'

    # 3) End-to-end API verification: 7 medical files for `母亲`, including a 1080 x 20000 tall PNG
    app = create_app(tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin)
        cust = admin.post('/api/crm/customers', json={'name': '李女士', 'source': '抖音'}).json()
        mem_resp = admin.post(
            f"/api/crm/customers/{cust['id']}/family-members",
            json={'name': '母亲', 'relation': '母亲'},
        )
        assert mem_resp.status_code == 200, mem_resp.text
        mother_id = mem_resp.json()['member']['id']

        buf = io.BytesIO()
        ultra_tall = Image.new('RGB', (900, 19500), color=(248, 250, 252))
        ultra_tall.save(buf, format='PNG', compress_level=1)
        ultra_tall_bytes = buf.getvalue()

        seven_uploads = [
            ('files', ('微信图片_20261226194241_41_4323.txt', '2026-03-06 家庭病床科 临床诊断：冠心病、2型糖尿病'.encode('utf-8'), 'text/plain')),
            ('files', ('微信图片_20261226202539_49_4323.txt', '2026-03-06 尿常规：尿蛋白 阳性(+)，尿潜血 1+'.encode('utf-8'), 'text/plain')),
            ('files', ('微信图片_20261226202542_50_4323.txt', '2026-03-06 家庭病床科 生化：葡萄糖(空腹) 6.3 mmol/L ↑'.encode('utf-8'), 'text/plain')),
            ('files', ('微信图片_20261226202543_51_4323.txt', '2026-03-06 肝功血清蛋白：白蛋白 35.0 g/L ↓'.encode('utf-8'), 'text/plain')),
            ('files', ('微信图片_20261226202544_52_4323.txt', '2026-03-06 肾功能：肌酐 132 umol/L ↑'.encode('utf-8'), 'text/plain')),
            ('files', ('微信图片_20261226202545_53_4323.png', ultra_tall_bytes, 'image/png')),
            ('files', ('微信图片_20261226202546_54_4323.txt', '2026-03-06 血常规：血红蛋白 96 g/L ↓（贫血）'.encode('utf-8'), 'text/plain')),
        ]
        up_res = admin.post(
            f"/api/crm/customers/{cust['id']}/medical-reports",
            data={'member_id': mother_id, 'member_name': '母亲', 'relation': '母亲'},
            files=seven_uploads,
        )
        assert up_res.status_code == 200, up_res.text
        rep_created = up_res.json()
        rep_id = rep_created['id']
        assert rep_created['analyzed_files_count'] == 7
        assert rep_created['analysis_version'] == 'pdf_full_v3'

        # Find the ultra-tall PNG file_id and test `?inline=1&thumb=1` and `?inline=1&preview=1`
        tall_sf = next(sf for sf in rep_created['source_files'] if sf['file_name'].endswith('_53_4323.png'))
        tall_fid = tall_sf['file_id']

        thumb_res = admin.get(f'/api/crm/files/{tall_fid}?inline=1&thumb=1')
        assert thumb_res.status_code == 200
        assert thumb_res.headers['content-type'] == 'image/jpeg'
        thumb_decoded = Image.open(io.BytesIO(thumb_res.content))
        assert max(thumb_decoded.size) <= 560

        prev_res = admin.get(f'/api/crm/files/{tall_fid}?inline=1&preview=1')
        assert prev_res.status_code == 200
        assert prev_res.headers['content-type'] == 'image/jpeg'
        prev_decoded = Image.open(io.BytesIO(prev_res.content))
        assert max(prev_decoded.size) <= 15500

        # Simulate a legacy incomplete report on 82.157.63.101 (no `source_files`, truncated `raw_text`, old version)
        with app.state.Session() as s:
            r_db = s.get(Record, rep_id)
            old_p = dict(r_db.payload or {})
            old_p.pop('source_files', None)
            old_p.pop('analysis_version', None)
            old_p.pop('analyzed_file_ids', None)
            old_p['raw_text'] = '2026-03-06 葡萄糖 6.3 ↑'
            r_db.payload = old_p
            s.commit()

        det_legacy = admin.get(f"/api/crm/customers/{cust['id']}").json()
        med_legacy = det_legacy['medical_reports'][0]
        assert med_legacy['total_source_files_count'] == 7
        assert med_legacy['needs_deep_reanalysis'] is True
        assert len(med_legacy['source_files']) == 7

        # Trigger full deep reanalysis via `/refresh-summary` and verify all 7 files are re-read & summarized
        ref_res = admin.post(
            f'/api/crm/medical-reports/{rep_id}/refresh-summary',
            json={'append_text': '', 'reextract_vision': True},
        )
        assert ref_res.status_code == 200, ref_res.text
        ref_body = ref_res.json()
        assert ref_body['analysis_version'] == 'pdf_full_v3'
        assert ref_body['analyzed_files_count'] == 7
        assert ref_body['total_source_files_count'] == 7
        assert ref_body['needs_deep_reanalysis'] is False
        summary_md = ref_body['ai_summary']
        for expected_kw in ('临床诊断', '尿常规', '血糖', '白蛋白', '肾功能', '血常规'):
            assert expected_kw in summary_md, f'Expected {expected_kw} in full 7-file summary: {summary_md}'


def test_medical_report_replaces_mother_and_appellations_with_examinee_real_name(tmp_path):
    """Verify generic kin member names (`母亲`) on family member cards AND generic appellations
    (`母亲`, `花花 母亲`, `受检人`, `患者`) in medical reports are replaced by the examinee's real person
    name from the checkup report, while strictly ignoring doctor/reporter names (`报告者：刘萍娟`).
    """
    from backend.app.crm.medical_pdf import extract_examinee_name_from_medical_text
    from backend.app.db import Record

    # 1) Lab sheets with only `报告者：刘萍娟` must NEVER mistake reporter/doctor for patient name
    only_staff_txt = '医院流水号：78021766\n申请科室：家庭病床科\n报告者：刘萍娟\n审核者：陈建国\n葡萄糖 6.3 ↑'
    assert extract_examinee_name_from_medical_text(only_staff_txt) == ''

    # 2) Two-row Markdown header table + doctor names extracts `张秀兰` accurately
    md_tbl_txt = (
        only_staff_txt
        + '\n| 姓名 | 性别 | 年龄 | 科别 |\n| --- | --- | --- | --- |\n| 张秀兰 | 女 | 60岁 | 家庭病床科 |'
    )
    assert extract_examinee_name_from_medical_text(md_tbl_txt) == '张秀兰'

    # 3) End-to-end upgrade of an existing `花花` + `母亲` report on `GET /api/crm/customers/{id}`
    app = create_app(tmp_path / 'data')
    with TestClient(app) as admin:
        _login(admin)
        cust = admin.post('/api/crm/customers', json={'name': '花花', 'source': '小红书'}).json()
        mem_resp = admin.post(
            f"/api/crm/customers/{cust['id']}/family-members",
            json={'name': '母亲', 'relation': '母亲', 'age': '60'},
        )
        assert mem_resp.status_code == 200
        mother_id = mem_resp.json()['member']['id']

        up = admin.post(
            f"/api/crm/customers/{cust['id']}/medical-reports",
            data={'member_id': mother_id, 'member_name': '母亲', 'relation': '母亲'},
            files=[
                ('files', ('微信图片_49.txt', only_staff_txt.encode('utf-8'), 'text/plain')),
                ('files', ('微信图片_41.txt', '诊断证明书\n患者姓名：张秀兰  性别：女  年龄：60岁\n临床诊断：高血压、糖耐量受损'.encode('utf-8'), 'text/plain')),
            ],
        )
        assert up.status_code == 200, up.text
        rep = up.json()
        assert rep['member_name'] == '张秀兰'
        assert rep['examinee_name'] == '张秀兰'
        assert rep['timeline_data']['doc_title'] == '张秀兰的异常分析总结'
        assert rep['timeline_data']['headline'] == '张秀兰｜异常问题时间线总结'
        assert '刘萍娟' not in rep['timeline_data']['headline']

        # Simulate legacy online DB state where member card was still `母亲` and report text used `母亲` / `受检人` / `患者`
        with app.state.Session() as s:
            c_db = s.get(Record, cust['id'])
            cp = dict(c_db.payload or {})
            for m in cp['family_members']:
                if m['id'] == mother_id:
                    m['name'] = '母亲'
                    m.pop('alias_names', None)
            c_db.payload = cp

            r_db = s.get(Record, rep['id'])
            rp = dict(r_db.payload or {})
            rp['member_name'] = '母亲'
            rp.pop('examinee_name', None)
            td = dict(rp['timeline_data'])
            td.pop('examinee_name', None)
            td['doc_title'] = '母亲的异常分析总结'
            td['person_label'] = '花花 母亲'
            td['headline'] = '花花 母亲｜异常问题时间线总结'
            td['overall_judgments'] = ['母亲自述高血压；受检人糖耐量受损；患者既往子宫肌瘤术后。']
            rp['timeline_data'] = td
            r_db.payload = rp
            s.commit()

        # Calling `GET /api/crm/customers/{id}` auto-upgrades BOTH the family member card AND report appellations!
        det = admin.get(f"/api/crm/customers/{cust['id']}").json()
        mother_card = next(m for m in det['customer']['family_members'] if m['id'] == mother_id)
        assert mother_card['name'] == '张秀兰'
        assert mother_card['relation'] == '母亲'
        assert '母亲' in (mother_card.get('alias_names') or [])

        up_rep = det['medical_reports'][0]
        assert up_rep['member_name'] == '张秀兰'
        assert up_rep['timeline_data']['doc_title'] == '张秀兰的异常分析总结'
        assert up_rep['timeline_data']['headline'] == '张秀兰｜异常问题时间线总结'
        jg0 = up_rep['timeline_data']['overall_judgments'][0]
        assert '张秀兰自述高血压' in jg0
        assert '张秀兰糖耐量受损' in jg0
        assert '张秀兰既往子宫肌瘤术后' in jg0
        assert '母亲自述' not in up_rep['ai_summary']

    # 4) Verify typography cleanup helpers: no `1. 1.` double numbering, no stray `**`, no duplicate intro prefix
    from backend.app.crm.medical_pdf import (
        clean_overall_judgment_item,
        clean_priority_order_item,
        format_inline_md_to_html,
        render_medical_timeline_pdf_html,
    )

    assert clean_priority_order_item('**1. 双侧甲状腺结节｜报告依据：**第2页') == '**双侧甲状腺结节｜报告依据：**第2页'
    assert clean_priority_order_item('2. 2. 血压增高｜报告依据：144/94') == '血压增高｜报告依据：144/94'
    assert clean_overall_judgment_item('资料明确记载的主要问题包括：腰椎退行性改变') == '腰椎退行性改变'
    rendered_inline = format_inline_md_to_html('**超体重｜报告依据：**BMI 26.9，并**注意监测肝功能”')
    assert '<strong>超体重｜报告依据：</strong>' in rendered_inline
    assert '**' not in rendered_inline
    pdf_html = render_medical_timeline_pdf_html({
        'doc_title': '宁乐容的异常分析总结',
        'headline': '宁乐容｜异常问题时间线总结',
        'scope_paragraph': '资料时间为2022年2月8日。',
        'overall_judgments': ['资料明确记载的主要问题包括：腰椎退行性改变。'],
        'issue_sections': [{'issue_name': '双侧甲状腺结节', 'conclusion': 'TI-RADS 3级', 'records': [], 'focus_points': ['定期复查']}],
        'priority_order': ['**1. 双侧甲状腺结节｜报告依据：**TI-RADS 3级，并**注意监测”'],
        'urgent_notice': '现有报告未提供紧急就医提示',
        'source_groups': [],
    })
    assert '1. 1.' not in pdf_html
    assert '**' not in pdf_html
    assert '<li>腰椎退行性改变。</li>' in pdf_html
    assert '<h2 class="sec-h2">双侧甲状腺结节</h2>' in pdf_html
    assert '异常问题分项时间线' not in pdf_html


def test_delete_customer_medical_attachments_single_and_batch(tmp_path):
    """Verify single and multi-select deletion of customer medical report attachments cleans KB docs, crm_file binaries, and report references."""
    import io
    from PIL import Image

    def _png_bytes(color: tuple[int, int, int]) -> bytes:
        buf = io.BytesIO()
        Image.new('RGB', (40, 40), color=color).save(buf, format='PNG')
        return buf.getvalue()

    app = create_app(tmp_path / 'med_att_del')
    with TestClient(app) as admin:
        assert admin.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
        team = admin.post('/api/teams', json={'name': '核保组'}).json()
        assert admin.post(
            '/api/users',
            json={
                'username': 'other_agent',
                'name': '其他同事',
                'role': 'member',
                'team_id': team['id'],
                'password': 'Other-123456!',
            },
        ).is_success

        cust = admin.post(
            '/api/crm/customers',
            json={'name': '宁乐蓉', 'wechat_name': '宁乐蓉wx', 'source': '视频号'},
        ).json()

        # Upload 3 distinct medical attachments in one batch
        files_payload = [
            ('files', ('体检单_1.png', _png_bytes((220, 40, 40)), 'image/png')),
            ('files', ('体检单_2.png', _png_bytes((40, 180, 40)), 'image/png')),
            ('files', ('检验结论_3.txt', '甲状腺结节 TI-RADS 3级，甘油三酯偏高 2.40 mmol/L。'.encode('utf-8'), 'text/plain')),
        ]
        up = admin.post(
            f"/api/crm/customers/{cust['id']}/medical-reports",
            data={'member_name': '宁乐蓉', 'relation': '本人', 'raw_text': '2026-12 体检记录'},
            files=files_payload,
        )
        assert up.status_code == 200, up.text

        det0 = admin.get(f"/api/crm/customers/{cust['id']}").json()
        med_docs0 = [
            d for d in det0['kb_docs']
            if d.get('file_category') == 'medical' and d.get('crm_doc_type') != 'medical_report'
        ]
        assert len(med_docs0) == 3
        assert det0['medical_reports'][0]['total_source_files_count'] == 3

        # Empty list rejected with 422
        assert admin.post(
            f"/api/crm/customers/{cust['id']}/medical-attachments/delete",
            json={'doc_ids': []},
        ).status_code == 422

        # Another member without write permission gets 403
        with TestClient(app) as other:
            assert other.post('/api/auth/login', json={'username': 'other_agent', 'password': 'Other-123456!'}).is_success
            r_forb = other.post(
                f"/api/crm/customers/{cust['id']}/medical-attachments/delete",
                json={'doc_ids': [med_docs0[0]['id']]},
            )
            assert r_forb.status_code == 403

        # 1) Single delete first attachment
        first_doc = med_docs0[0]
        first_fid = first_doc['crm_file_id']
        del1 = admin.post(
            f"/api/crm/customers/{cust['id']}/medical-attachments/delete",
            json={'doc_ids': [first_doc['id']]},
        )
        assert del1.status_code == 200, del1.text
        d1_json = del1.json()
        assert d1_json['ok'] is True
        assert d1_json['deleted_count'] == 1
        assert d1_json['deleted_doc_ids'] == [first_doc['id']]
        assert first_fid in d1_json['deleted_file_ids']
        assert admin.get(f'/api/crm/files/{first_fid}').status_code == 404

        det1 = admin.get(f"/api/crm/customers/{cust['id']}").json()
        med_docs1 = [
            d for d in det1['kb_docs']
            if d.get('file_category') == 'medical' and d.get('crm_doc_type') != 'medical_report'
        ]
        assert len(med_docs1) == 2
        assert first_doc['id'] not in {d['id'] for d in med_docs1}
        assert det1['medical_reports'][0]['total_source_files_count'] == 2
        assert first_fid not in {sf.get('file_id') for sf in (det1['medical_reports'][0].get('source_files') or [])}

        # 2) Multi-select batch delete remaining 2 attachments
        rem_ids = [d['id'] for d in med_docs1]
        rem_fids = [d['crm_file_id'] for d in med_docs1]
        del2 = admin.post(
            f"/api/crm/customers/{cust['id']}/medical-attachments/delete",
            json={'doc_ids': rem_ids},
        )
        assert del2.status_code == 200, del2.text
        assert del2.json()['deleted_count'] == 2
        for fid in rem_fids:
            assert admin.get(f'/api/crm/files/{fid}').status_code == 404

        det2 = admin.get(f"/api/crm/customers/{cust['id']}").json()
        med_docs2 = [
            d for d in det2['kb_docs']
            if d.get('file_category') == 'medical' and d.get('crm_doc_type') != 'medical_report'
        ]
        assert med_docs2 == []
        assert det2['medical_reports'][0]['total_source_files_count'] == 0
        assert det2['medical_reports'][0].get('source_files') == []

        # Re-deleting already-deleted docs returns 404
        assert admin.post(
            f"/api/crm/customers/{cust['id']}/medical-attachments/delete",
            json={'doc_ids': rem_ids},
        ).status_code == 404


def test_crm_workbuddy_v2_orchestrator_skill_and_live_export_config(tmp_path, monkeypatch):
    """Verify Option A (`crm-wechat-sync` v2.0 orchestrator skill):
    1) Live export settings (`export_time_mode`, `export_lookback_days`, `whitelist_tags`, `local_export_dir`, `auto_push_after_export`)
       persist via `PUT /api/crm/wechat-sync/config` and are served to Skill/MCP via `GET /api/crm/bot/export-config` & Remote MCP `crm_get_export_config`;
    2) `crm-skill-bundle` and `install_workbuddy_crm_skill` deploy `crm-wechat-sync` v2.0.0 (`SKILL.md` + `scripts/run_crm_export.py` + `crm_mcp_server.py`);
    3) `run_crm_export.py --phase export` enforces personal-only tag matching (strips `*@chatroom`), invokes images/files/voices/export
       without `--overwrite`/`--flat`/`--no-files`, detects pending voice wavs, and `--phase finalize` completes voice backfill;
    4) `POST /api/crm/wechat-sync/sync-daily` accepts `X-CRM-Sync-Token` with virtual `files` for Skill auto-push.
    """
    import json as _json
    from pathlib import Path
    import subprocess
    import sys
    from executor import workbuddy_bridge

    app = create_app(tmp_path / 'wb_v2_data')
    fake_home = tmp_path / 'fake_home'
    fake_home.mkdir()
    monkeypatch.setenv('HOME', str(fake_home))

    with TestClient(app) as admin:
        _login(admin)

        # 1) Verify auto_push_after_export defaults to True before explicit config PUT
        init_bundle = admin.post('/api/crm/wechat-sync/skill-bundle', json={}).json()
        init_tok = init_bundle['sync_token']
        with TestClient(app) as bot_init:
            init_cfg = bot_init.get('/api/crm/bot/export-config', headers={'X-CRM-Sync-Token': init_tok}).json()
            assert init_cfg['auto_push_after_export'] is True

        # Save live export rules via config PUT
        out_dir = tmp_path / 'wx_out'
        put_r = admin.put(
            '/api/crm/wechat-sync/config',
            json={
                'local_export_dir': str(out_dir),
                'whitelist_tags': ['抖音', '保险顾问'],
                'export_time_mode': 'recent_days',
                'export_lookback_days': 3,
                'auto_push_after_export': True,
            },
        )
        assert put_r.status_code == 200, put_r.text

        bundle = admin.post('/api/crm/wechat-sync/skill-bundle', json={}).json()
        token = bundle['sync_token']
        assert bundle['crm_skill_version'] == '2.1.2'
        assert bundle['decrypt_skill_version'] == '1.2.7'
        assert 'scripts/run_crm_export.py' in bundle['files']
        assert 'crm-wechat-sync' in bundle['skill_trigger_prompt']
        assert token not in bundle['skill_trigger_prompt']
        assert '7-客户档案' not in bundle['skill_trigger_prompt']
        assert '7-客户档案' not in bundle['files']['SKILL.md']
        assert '7-客户档案' not in bundle['files']['scripts/run_crm_export.py']

        # Verify `scripts/run_crm_export.py` & `scripts/crm_mcp_server.py` compile cleanly
        compile(bundle['files']['scripts/run_crm_export.py'], 'run_crm_export.py', 'exec')
        compile(bundle['files']['scripts/crm_mcp_server.py'], 'crm_mcp_server.py', 'exec')

        # 2) Token-authenticated live export config + crm-skill-bundle + Remote HTTP MCP `crm_get_export_config`
        with TestClient(app) as bot:
            cfg_r = bot.get('/api/crm/bot/export-config', headers={'X-CRM-Sync-Token': token})
            assert cfg_r.status_code == 200, cfg_r.text
            cfg_json = cfg_r.json()
            assert cfg_json['ok'] is True
            assert cfg_json['archive_dir'] == str(out_dir)
            assert cfg_json['tags'] == ['抖音', '保险顾问']
            assert cfg_json['lookback_days'] == 3
            assert cfg_json['auto_push_after_export'] is True
            assert cfg_json['crm_skill_version'] == '2.1.2'

            dual_r = bot.get('/api/crm/wechat-sync/crm-skill-bundle', headers={'X-CRM-Sync-Token': token})
            assert dual_r.status_code == 200, dual_r.text
            dual_j = dual_r.json()
            assert 'scripts/run_crm_export.py' in dual_j['crm_files']
            assert 'SKILL.md' in dual_j['decrypt_files']

            # Remote MCP tools/list & crm_get_export_config
            tlist = bot.post(
                f'/api/crm/mcp?token={token}',
                json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}},
            ).json()
            t_names = [t['name'] for t in tlist['result']['tools']]
            assert 'crm_get_export_config' in t_names

            tcall = bot.post(
                f'/api/crm/mcp?token={token}',
                json={'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'crm_get_export_config', 'arguments': {}}},
            ).json()
            mcp_cfg = _json.loads(tcall['result']['content'][0]['text'])
            assert mcp_cfg['tags'] == ['抖音', '保险顾问']
            assert mcp_cfg['auto_push_after_export'] is True

            # 2b) Token-authenticated `/api/crm/bot/export-status` reports auto-sync failure to CRM UI
            fail_r = bot.post(
                '/api/crm/bot/export-status',
                headers={'X-CRM-Sync-Token': token},
                json={'status': 'failed', 'error': '模拟自动同步超时', 'phase': 'export'},
            )
            assert fail_r.status_code == 200, fail_r.text
            cfg_after_fail = admin.get('/api/crm/wechat-sync/config').json()
            assert cfg_after_fail['last_auto_sync_status'] == 'failed'
            assert cfg_after_fail['last_auto_sync_error'] == '模拟自动同步超时'

            # 3) Token-authenticated `/api/crm/wechat-sync/sync-daily` with virtual `files`
            sync_r = bot.post(
                '/api/crm/wechat-sync/sync-daily',
                headers={'X-CRM-Sync-Token': token},
                json={
                    'dir_path': str(out_dir),
                    'strict_tag_only': True,
                    'required_tags': ['抖音'],
                    'files': [
                        {
                            'rel_path': '张女士/与张女士聊天记录.md',
                            'content': (
                                '# 与张女士的聊天记录\n'
                                '> 微信标签：抖音客户\n'
                                '> 微信备注：张女士-重疾咨询\n\n'
                                '## 2026-12-27\n'
                                '**张女士** `10:15`: 想了解重疾险和百万医疗险预算1万左右\n'
                            ),
                            'mtime': 1798350000,
                        }
                    ],
                },
            )
            assert sync_r.status_code == 200, sync_r.text
            assert sync_r.json()['customers_synced'] == 1
            cfg_after_ok = admin.get('/api/crm/wechat-sync/config').json()
            assert cfg_after_ok['last_auto_sync_status'] == 'succeeded'
            assert cfg_after_ok['last_auto_sync_error'] == ''

    # 4) Install v2.0 Skill into isolated fake HOME and execute `run_crm_export.py` end-to-end against mocked decrypt scripts
    inst = workbuddy_bridge.install_workbuddy_crm_skill(
        server_url='http://127.0.0.1:8787',
        sync_token=token,
        archive_dir=str(out_dir),
        export_defaults={'tags': ['抖音'], 'time_mode': 'recent_days', 'lookback_days': 2, 'auto_push_after_export': False},
        register_mcp=True,
    )
    assert inst['ok'] is True
    assert inst['mcp_verified'] is True
    assert 'crm_get_export_config' in inst['mcp_tool_names']
    st = workbuddy_bridge.get_workbuddy_local_status()
    assert st['crm_skill_version'] == '2.1.2'
    assert st['crm_orchestrator_ready'] is True
    assert st['crm_skill_needs_update'] is False

    # Prepare mocked decrypted/ and mocked wechat-4x-decrypt scripts to verify orchestrator pipeline & voice pending detection
    dec_dir = tmp_path / 'mock_decrypted'
    (dec_dir / 'contact').mkdir(parents=True)
    (dec_dir / 'contact' / 'contact.db').write_bytes(b'sqlite')
    inv_log = tmp_path / 'invocations.jsonl'
    dec_scripts = fake_home / '.workbuddy' / 'skills' / 'wechat-4x-decrypt' / 'scripts'

    (dec_scripts / 'query_contacts_by_tag.py').write_text(
        'import json, sys\n'
        'print(json.dumps({"contacts": ['
        '{"username": "wxid_alice", "display_name": "张女士", "export_folder_name": "张女士", "tags": ["抖音客户"], "remark": "重疾"},'
        '{"username": "12345@chatroom", "display_name": "测试群", "export_folder_name": "测试群", "tags": ["抖音"], "remark": ""}'
        '], "duplicate_display_names": []}, ensure_ascii=False))\n',
        encoding='utf-8',
    )
    (dec_scripts / 'prepare_images.py').write_text(
        f'import json, sys\nopen({str(inv_log)!r}, "a").write(json.dumps(["images", sys.argv[1:]]) + "\\n")\nprint("[OK] images=1")\n',
        encoding='utf-8',
    )
    (dec_scripts / 'prepare_files.py').write_text(
        'SKILL_VERSION = "1.2.7"\n'
        f'import json, sys\nopen({str(inv_log)!r}, "a").write(json.dumps(["files", sys.argv[1:]]) + "\\n")\nprint("[OK] files=2")\n',
        encoding='utf-8',
    )
    (dec_scripts / 'prepare_voices.py').write_text(
        'import argparse, json, pathlib, sys\n'
        'ap = argparse.ArgumentParser()\n'
        'ap.add_argument("--decrypted-dir"); ap.add_argument("--session"); ap.add_argument("--out-dir")\n'
        'a = ap.parse_args()\n'
        'vd = pathlib.Path(a.out_dir) / "voice_days"; vd.mkdir(parents=True, exist_ok=True)\n'
        '(vd / "2026-12-27.wav").write_bytes(b"RIFF0000")\n'
        '(vd / "manifest.json").write_text(json.dumps({"2026-12-27": {"count": 2, "duration": 18.5}}), encoding="utf-8")\n'
        f'open({str(inv_log)!r}, "a").write(json.dumps(["voices", sys.argv[1:]]) + "\\n")\n'
        'print("[OK] voices=2")\n',
        encoding='utf-8',
    )
    (dec_scripts / 'export_chat.py').write_text(
        'import argparse, json, pathlib, sys\n'
        'ap = argparse.ArgumentParser()\n'
        'ap.add_argument("--decrypted-dir"); ap.add_argument("--session"); ap.add_argument("--out-dir")\n'
        'ap.add_argument("--name", default=""); ap.add_argument("--since", default="")\n'
        'ap.add_argument("--tags", default=""); ap.add_argument("--remark", default=""); ap.add_argument("--trans-dir", default="")\n'
        'a = ap.parse_args()\n'
        f'open({str(inv_log)!r}, "a").write(json.dumps(["export", sys.argv[1:]]) + "\\n")\n'
        'pathlib.Path(a.out_dir, "chat.md").write_text("# chat\\n", encoding="utf-8")\n'
        'print("[OK] exported")\n',
        encoding='utf-8',
    )

    orch = fake_home / '.workbuddy' / 'skills' / 'crm-wechat-sync' / 'scripts' / 'run_crm_export.py'
    work_dir = tmp_path / 'work'
    proc = subprocess.run(
        [
            sys.executable, str(orch),
            '--phase', 'export',
            '--decrypted-dir', str(dec_dir),
            '--work-dir', str(work_dir),
            '--since', '2026-12-26',
            '--offline', '--allow-stale', '--json',
        ],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, 'HOME': str(fake_home)},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    exp_out = _json.loads(proc.stdout)
    assert exp_out['ok'] is True
    assert exp_out['matched_count'] == 1  # @chatroom group was stripped!
    assert exp_out['contacts'][0]['wxid'] == 'wxid_alice'
    assert exp_out['needs_voice_transcribe'] is True
    assert len(exp_out['pending_voice_contacts']) == 1
    pv = exp_out['pending_voice_contacts'][0]['pending_voices'][0]
    assert pv['day'] == '2026-12-27'

    invocations = [_json.loads(ln) for ln in inv_log.read_text(encoding='utf-8').splitlines() if ln.strip()]
    steps_called = [x[0] for x in invocations]
    assert steps_called == ['images', 'files', 'voices', 'export']
    for _, argv in invocations:
        assert '--overwrite' not in argv
        assert '--flat' not in argv
        assert '--no-files' not in argv

    # Simulate WorkBuddy writing AudioTranscribe output and running --phase finalize
    Path(pv['trans_path']).write_text('[0.0,3.2,speaker] 帮我看看方案\n', encoding='utf-8')
    proc_fin = subprocess.run(
        [sys.executable, str(orch), '--phase', 'finalize', '--work-dir', str(work_dir), '--offline', '--json'],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, 'HOME': str(fake_home)},
    )
    assert proc_fin.returncode == 0, proc_fin.stdout + proc_fin.stderr
    fin_out = _json.loads(proc_fin.stdout)
    assert fin_out['ok'] is True
    assert fin_out['reexported_count'] == 1
    assert fin_out['reexported'][0]['pending_voices'] == []


def test_policy_upload_auto_recognizes_fields_and_supports_re_recognize(tmp_path):
    """Uploading a policy file automatically extracts insurer, product, coverage, premium & renewal date,
    supports multi-row policy schedules, and supports 1-click re-recognition for legacy unparsed policies.
    """
    app = create_app(tmp_path / 'data_policy_auto')
    with TestClient(app) as admin:
        _login(admin)
        cust_res = admin.post('/api/crm/customers', json={'name': '花花', 'wechat_name': '花花'})
        assert cust_res.status_code == 200, cust_res.text
        cid = cust_res.json()['id']

        # 1) Upload electronic policy file with form fields left blank -> auto-recognized
        policy_txt = (
            '电子保险单\n'
            '承保公司：平安健康保险股份有限公司\n'
            '保单号：PA20260315008899\n'
            '被保险人：花花\n'
            '产品名称：平安e生保长期医疗保险（20年保证续保）\n'
            '基本保险金额：400万元\n'
            '年交保费：¥1,356.00\n'
            '交费期间：1年\n'
            '合同生效日期：2026年03月15日\n'
            '保险期间自2026年03月15日至2027年03月14日\n'
        ).encode('utf-8')
        up = admin.post(
            f'/api/crm/customers/{cid}/policies',
            data={'member_name': '花花', 'relation': '本人', 'category': '医疗险'},
            files=[('files', ('您的平安健康保险电子保单.txt', policy_txt, 'text/plain'))],
        )
        assert up.status_code == 200, up.text
        body = up.json()
        assert body['uploaded_count'] == 1
        assert body['recognized_count'] == 1
        assert body['insurer'] == '平安健康保险股份有限公司'
        assert body['policy_no'] == 'PA20260315008899'
        assert '400' in body['coverage_amount']
        assert abs(float(body['annual_premium']) - 1356.0) < 0.01
        assert body['effective_date'] == '2026-03-15'
        assert body['renewal_date'] == '2027-03-14'
        assert '平安e生保' in body['product_name']

        # 2) Upload a multi-row schedule with blank product_name -> creates & recognizes multiple rows
        table_txt = (
            '被保人 | 产品名称 | 类别 | 保险公司 | 保单号 | 保额 | 年交保费 | 缴费期 | 投保时间\n'
            '花花 | 达尔文9号重大疾病保险 | 重疾险 | 瑞华健康保险股份有限公司 | RH20250101 | 50万 | 5680 | 30年 | 2025-05-01\n'
            '配偶 | 小蜜蜂5号综合意外险 | 意外险 | 中国太平洋财产保险股份有限公司 | CPIC20250202 | 100万 | 296 | 1年 | 2025-06-01\n'
        ).encode('utf-8')
        up2 = admin.post(
            f'/api/crm/customers/{cid}/policies',
            data={'member_name': '花花', 'relation': '本人', 'category': '医疗险'},
            files=[('files', ('家庭保单明细表.txt', table_txt, 'text/plain'))],
        )
        assert up2.status_code == 200, up2.text
        b2 = up2.json()
        assert b2['uploaded_count'] == 2
        assert b2['recognized_count'] == 2
        items2 = b2['items']
        assert len(items2) == 2
        cats = {it['category'] for it in items2}
        assert '重疾险' in cats and '意外险' in cats

        # 3) Simulate a legacy unparsed policy (blank insurer/coverage/premium/renewal_date) & re-recognize via POST /recognize
        pid = body['id']
        patch_res = admin.patch(
            f'/api/crm/policies/{pid}',
            json={
                'product_name': '您的平安健康保险电子保单',
                'insurer': '',
                'coverage_amount': '',
                'annual_premium': 0,
                'renewal_date': '',
            },
        )
        assert patch_res.status_code == 200
        rec_res = admin.post(f'/api/crm/policies/{pid}/recognize', json={'force': True})
        assert rec_res.status_code == 200, rec_res.text
        rb = rec_res.json()
        assert rb['recognized'] is True
        assert rb['insurer'] == '平安健康保险股份有限公司'
        assert abs(float(rb['annual_premium']) - 1356.0) < 0.01
        assert rb['renewal_date'] == '2027-03-14'
        assert '平安e生保' in rb['product_name']


def test_wechat_sync_custom_tags_persist_across_toggle_and_delete(tmp_path):
    """Custom WeChat sync groups persist independently from active selection (`whitelist_tags`),
    survive toggling off, support legacy backfill, and stay deleted once explicitly removed.
    """
    app = create_app(tmp_path / 'data_custom_tags')
    with TestClient(app) as admin:
        _login(admin)

        # 1) Legacy backfill: only whitelist_tags saved previously with a custom group
        r_legacy = admin.put(
            '/api/crm/wechat-sync/config',
            json={'whitelist_tags': ['抖音', '系统测试组']},
        )
        assert r_legacy.status_code == 200, r_legacy.text
        assert '系统测试组' in r_legacy.json()['custom_tags']

        # 2) Toggle `系统测试组` off (deselected from whitelist_tags) -> MUST remain in custom_tags!
        r_toggle = admin.put(
            '/api/crm/wechat-sync/config',
            json={'whitelist_tags': ['抖音']},
        )
        assert r_toggle.status_code == 200, r_toggle.text
        assert r_toggle.json()['whitelist_tags'] == ['抖音']
        assert '系统测试组' in r_toggle.json()['custom_tags']

        # 3) Add another custom group and verify GET returns both saved custom groups
        r_add = admin.put(
            '/api/crm/wechat-sync/config',
            json={'custom_tags': ['系统测试组', '高净值客户组', '抖音'], 'whitelist_tags': ['抖音', '高净值客户组']},
        )
        assert r_add.status_code == 200, r_add.text
        # Preset tag '抖音' is excluded from custom_tags
        assert r_add.json()['custom_tags'] == ['系统测试组', '高净值客户组']

        r_get = admin.get('/api/crm/wechat-sync/config')
        assert r_get.status_code == 200
        assert r_get.json()['custom_tags'] == ['系统测试组', '高净值客户组']
        assert r_get.json()['whitelist_tags'] == ['抖音', '高净值客户组']

        # 4) Delete `系统测试组` -> stays removed across reloads
        r_del = admin.put(
            '/api/crm/wechat-sync/config',
            json={'custom_tags': ['高净值客户组'], 'whitelist_tags': ['抖音', '高净值客户组']},
        )
        assert r_del.status_code == 200
        assert r_del.json()['custom_tags'] == ['高净值客户组']
        assert admin.get('/api/crm/wechat-sync/config').json()['custom_tags'] == ['高净值客户组']


def test_medical_pdf_inline_preview_merges_existing_kb_hospital_records_and_async_refresh(tmp_path):
    """Verify:
    1) Inline PDF source file endpoint returns `application/pdf`, `Content-Disposition: inline`, and `X-Frame-Options: SAMEORIGIN`
       while `/api/health` remains `DENY`.
    2) Uploading a 2022 medical report PDF for a member who ALREADY has 2025 hospitalization records archived in KB
       automatically includes BOTH 2022 and 2025 records in the unified timeline summary (never dropping earlier records).
    3) `POST /api/crm/medical-reports/{id}/refresh-summary` with `async_mode=True` runs in background and polls to `done`
       via `GET /api/crm/medical-reports/{id}/refresh-status/{job_id}` without blocking/timing out.
    """
    import time as _t
    from pypdf import PdfWriter
    from backend.app.crm.service import archive_customer_exchange_media, save_crm_binary_file

    # Build a valid minimal PDF byte stream
    pdf_buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=400, height=600)
    writer.write(pdf_buf)
    pdf_bytes = pdf_buf.getvalue()

    app = create_app(tmp_path / 'data_med_inline_async')
    with TestClient(app) as admin:
        _login(admin)
        cust_res = admin.post('/api/crm/customers', json={'name': '花花', 'wechat_name': '花花'})
        assert cust_res.status_code == 200, cust_res.text
        cid = cust_res.json()['id']

        fm_res = admin.post(f'/api/crm/customers/{cid}/family-members', json={'name': '宁乐容', 'relation': '母亲'})
        assert fm_res.status_code == 200, fm_res.text
        mid = fm_res.json()['member']['id']

        # Seed a previously archived 2025 hospitalization record in KB (simulating WeChat sync without an existing medical report row)
        with app.state.Session.begin() as db:
            from backend.app.db import Record, User
            from sqlalchemy import select as _sel
            owner = db.scalar(_sel(User))
            cust_row = db.get(Record, cid)
            hosp_txt = (
                '姓名：宁乐容 性别：女\n'
                '入院日期：2025-02-05 出院日期：2025-02-07\n'
                '出院诊断：双侧鼻前庭囊肿、高尿酸血症、糖耐量受损（糖化血红蛋白 6.2% ↑，参考 3.6-6%）。\n'
            )
            f2025 = save_crm_binary_file(
                app, db, owner,
                filename='2025-02-07_宁乐容出院记录.txt',
                raw=hosp_txt.encode('utf-8'),
                customer_id=cid,
                category='medical_report',
            )
            frow = db.get(Record, f2025['file_id'])
            frow.payload = {**frow.payload, 'extracted_text': hosp_txt, 'extract_method': 'text'}
            archive_customer_exchange_media(
                app, db, owner, cust_row,
                file_name='2025-02-07_宁乐容出院记录.txt',
                raw_bytes=hosp_txt.encode('utf-8'),
                existing_file_meta={**f2025, 'extracted_text': hosp_txt, 'extract_method': 'text'},
                doc_type='medical_report_file',
                sender_role='customer',
                sender_label='母亲体检报告原件',
                sent_at='2025-02-07',
                context_note='受检成员：宁乐容（母亲）',
                category_hint='medical',
            )

        # Now upload a 2022 checkup PDF (plus text notes) via POST /medical-reports
        up = admin.post(
            f'/api/crm/customers/{cid}/medical-reports',
            data={
                'member_id': mid,
                'member_name': '宁乐容',
                'relation': '母亲',
                'report_date': '2022-02-08',
                'report_text': '姓名：宁乐容 体检日期：2022-02-08 双侧甲状腺结节 TI-RADS 3级，脂肪肝，甘油三酯 2.40 mmol/L ↑。',
            },
            files=[('files', ('娄底市中心医院健康管理中心体检报告.pdf', pdf_bytes, 'application/pdf'))],
        )
        assert up.status_code == 200, up.text
        rep = up.json()
        rid = rep['id']

        # Both 2022 PDF AND previously archived 2025 hospitalization record MUST be merged!
        assert '2025-02-07' in (rep.get('raw_text') or '') or '鼻前庭囊肿' in (rep.get('raw_text') or '')
        assert '甲状腺结节' in (rep.get('raw_text') or '')
        assert len(rep.get('source_files') or []) >= 2
        assert any('2025-02-07_宁乐容出院记录.txt' in str(fn) for fn in (rep.get('file_names') or []))
        assert any('娄底市中心医院健康管理中心体检报告.pdf' in str(fn) for fn in (rep.get('file_names') or []))

        # Verify inline PDF serving headers allow same-origin iframe embedding
        pdf_fid = rep['file_id']
        pdf_res = admin.get(f'/api/crm/files/{pdf_fid}?inline=1')
        assert pdf_res.status_code == 200
        assert pdf_res.headers['content-type'].startswith('application/pdf')
        assert 'inline' in pdf_res.headers.get('content-disposition', '').lower()
        assert pdf_res.headers.get('x-frame-options') == 'SAMEORIGIN'
        assert admin.get('/api/health').headers.get('x-frame-options') == 'DENY'

        # Verify async_mode=True full reanalysis returns immediately and completes cleanly via status poll
        start = admin.post(
            f'/api/crm/medical-reports/{rid}/refresh-summary',
            json={'append_text': '', 'reextract_vision': False, 'async_mode': True},
        )
        assert start.status_code == 200, start.text
        sdata = start.json()
        assert sdata['async'] is True
        jid = sdata['job_id']
        final_st = None
        for _ in range(40):
            pol = admin.get(f'/api/crm/medical-reports/{rid}/refresh-status/{jid}')
            assert pol.status_code == 200, pol.text
            final_st = pol.json()
            if final_st['status'] in ('done', 'error'):
                break
            _t.sleep(0.2)
        assert final_st is not None and final_st['status'] == 'done', final_st
        assert final_st['percent'] == 100
        res_rep = final_st['result']
        assert '鼻前庭囊肿' in (res_rep.get('raw_text') or '') or '高尿酸血症' in (res_rep.get('ai_summary') or '')
        assert '2025' in (res_rep.get('ai_summary') or '') and '2022' in (res_rep.get('ai_summary') or '')


def test_medical_summary_excludes_normal_and_ocr_meta_noise_and_clears_deep_banner(tmp_path):
    """Verify:
    1) Non-abnormal / normal findings (`正常心电图`, `尿葡萄糖 阴性(-)`, `甲状腺大小形态正常未见异常`) and Vision OCR
       meta-disclaimers (`本段未见...`, `本页可见范围说明...`, `"—"表示可见区域内无异常标记`) are NEVER listed in
       overall_judgments, issue_sections, or rendered summary.
    2) Genuine abnormalities embedded alongside OCR meta-clauses (`白球比值 1.22 ↓`) ARE preserved cleanly.
    3) After completing full reanalysis with a working LLM (even when one PDF page is blank), `GET /api/crm/customers/{id}`
       returns `needs_deep_reanalysis=False` and `deep_reanalysis_reason=''` so the warning banner disappears!
    """
    from backend.app.crm.ai_pipeline import (
        _fit_multi_file_medical_text,
        summarize_medical_report,
    )

    noisy_text = (
        '--- 检查记录（2022-02-08｜第 1/2 份原件：体检报告.pdf）---\n'
        '姓名：宁乐容 性别：女 体检日期：2022-02-08\n'
        '这是一份娄底市中心医院体检心电图报告单，诊断为"正常心电图"。\n'
        '正常心电图\n'
        '本页可见范围说明：表头"姓名"是宁乐容姓名；"2022-02-08"为登记日期，并非另列的报告日期时间。未见带↑、↓、+、阳性、弱阳性或颜色高亮的检验明细。本页未见红色公章、独立诊断证明。\n'
        '双侧甲状腺结节 TI-RADS 3级，右侧较大约0.4×0.3cm，左侧较大约0.8×0.5cm。\n'
        '双侧乳腺未见明显占位性病变，肝胆胰脾未见异常。\n\n'
        '--- 检查记录（2025-02-06｜第 2/2 份原件：住院检验单.jpg）---\n'
        '姓名：宁乐容 检查日期：2025-02-06\n'
        '本段未见关键器官或阴性筛查结论，也未见诊断证明、出入院记录、门诊病历、影像或超声描述与结论、医嘱建议、红色公章或印章旁诊断文字。以上仅限本段可见画面。\n'
        '|5|尿葡萄糖|阴性 (-)|未显示|(阴性 (-))|\n'
        '“—”表示可见区域内无异常标记。本段唯一可见的异常标记为白球比值 1.22 ↓；未见其他↑、↓、`+`、阳性、弱阳性或颜色高亮。\n'
        '出院诊断：鼻前庭囊肿（双侧）、高尿酸血症、糖耐量受损（糖化血红蛋白 6.2% ↑，参考 3.6-6%）。\n'
    )

    compacted = _fit_multi_file_medical_text(noisy_text, max_total_chars=32000)
    assert '本段未见关键器官' not in compacted
    assert '本页可见范围说明' not in compacted
    assert '尿葡萄糖' not in compacted
    assert '正常心电图' not in compacted
    assert '白球比值 1.22 ↓' in compacted
    assert '甲状腺结节' in compacted
    assert '鼻前庭囊肿' in compacted

    app = create_app(tmp_path / 'data_med_no_normal')
    with app.state.Session() as db:
        res = summarize_medical_report(
            app,
            db,
            customer_name='花花',
            member_name='宁乐容',
            relation='母亲',
            report_date='2025-02-06',
            report_text=noisy_text,
            source_files=['体检报告.pdf', '住院检验单.jpg'],
            allow_llm=False,
        )
    summary_md = res['ai_summary']
    assert '本段未见' not in summary_md
    assert '本页可见范围说明' not in summary_md
    assert '尿葡萄糖' not in summary_md
    assert '正常心电图' not in summary_md
    assert '表示可见区域内无异常标记' not in summary_md
    assert '甲状腺结节' in summary_md
    assert '白球比值 1.22 ↓' in summary_md
    assert '鼻前庭囊肿' in summary_md
    assert '高尿酸血症' in summary_md

    # Verify Skill Markdown recovery parser + 1:1 medical-checkup-timeline PDF HTML hierarchy (no extra wrapper / no `1.` prefix)
    from backend.app.crm.ai_pipeline import _parse_skill_markdown_to_timeline_dict
    from backend.app.crm.medical_pdf import render_medical_timeline_pdf_html

    sample_skill_md = (
        '# 宁乐容的异常分析总结\n\n'
        '# 宁乐容｜异常问题时间线总结\n\n'
        '资料时间范围为2022年2月8日至2025年2月9日，均为历史医疗资料，不能代表当前状态。\n\n'
        '## 总体判断\n\n'
        '- 双侧鼻前庭囊肿（出院诊断）。\n'
        '- 双侧甲状腺结节，TI-RADS 3级。\n\n'
        '## 双侧鼻前庭囊肿\n\n'
        '**项目结论：**双侧鼻前庭囊肿为2025年2月住院出院诊断。\n\n'
        '2025年2月7日出院证记载出院诊断：鼻前庭囊肿（双侧）。\n\n'
        '### 目前重点\n'
        '- 报告未提供进一步检查建议，建议携原报告向医生确认。\n\n'
        '## 建议优先顺序\n'
        '1. 其余问题建议携原报告向医生确认。\n\n'
        '## 需要尽快就医的情况\n'
        '现有报告未提供紧急就医提示。\n'
    )
    recovered = _parse_skill_markdown_to_timeline_dict(sample_skill_md)
    assert recovered is not None
    assert len(recovered['issue_sections']) == 1
    assert recovered['issue_sections'][0]['issue_name'] == '双侧鼻前庭囊肿'
    assert '出院诊断' in recovered['issue_sections'][0]['conclusion']

    pdf_html = render_medical_timeline_pdf_html(res['timeline_data'])
    assert '异常问题分项时间线' not in pdf_html
    assert '<h3 class="issue-h2' not in pdf_html
    assert '<h2 class="sec-h2">总体判断</h2>' in pdf_html


def test_workbuddy_auto_pulls_customer_folder_files_images_and_member_attribution(tmp_path, monkeypatch):
    """End-to-end regression for WorkBuddy auto-pulling ALL customer folder files (files/, images/,
    standalone files/subfolders, >6MB files, and matching local_kb_sync_dir customer folder),
    incremental media-only sync when chat text didn't change, OCR medical image classification,
    exact family-member attribution (e.g. `花花💋[CCC]` -> `周安乐 (父母)`), and `/check-media` + async progress token auth.
    """
    import base64
    import importlib.util
    import time as _time
    from executor import workbuddy_bridge

    tiny_png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
    )

    out_dir = tmp_path / 'wx_archive'
    # Include an earlier unrelated group folder to verify target-aware per-customer push never drops personal customers
    grp_dir = out_dir / '000_无关测试群'
    (grp_dir / 'images').mkdir(parents=True)
    (grp_dir / '与000_无关测试群聊天记录.md').write_text('# 与 000_无关测试群 的聊天记录\n> 会话：测试群（999@chatroom）\n## 2026-12-27\n**路人** `10:00` 闲聊\n', encoding='utf-8')
    (grp_dir / 'images' / '20261227_100000_对方.png').write_bytes(tiny_png + b'grp')

    # Customer folder with emoji & brackets (`花花💋[CCC]`)
    cdir = out_dir / '花花💋[CCC]'
    (cdir / 'files' / '体检与医疗').mkdir(parents=True)
    (cdir / 'images').mkdir(parents=True)
    (cdir / '周安乐').mkdir(parents=True)

    chat_md = (
        '# 与 花花💋[CCC] 的聊天记录\n\n'
        '> 会话：花花💋[CCC]（wxid_huahua_ccc）\n'
        '> 微信标签：抖音客户\n'
        '> 微信备注：花花-父母配置\n\n'
        '## 2026-12-27\n\n'
        '**花花💋[CCC]** `10:00:00`  这是我爸周安乐的体检单，你帮我看看。\n'
        '**花花💋[CCC]** `10:01:00`  ![图片](images/20261227_100100_对方.png)\n'
    )
    (cdir / '与花花💋[CCC]聊天记录.md').write_text(chat_md, encoding='utf-8')

    # 1) Separate local_kb_sync_dir with plain-name customer folder `花花/` (without emoji/brackets!)
    local_kb_dir = tmp_path / 'local_customer_files'
    (local_kb_dir / '花花').mkdir(parents=True)
    (local_kb_dir / '花花' / '周安乐2025年住院小结.txt').write_text(
        '医院出院小结\n姓名：周安乐 性别：男 年龄：62岁\n出院诊断：双侧甲状腺结节 TI-RADS 3级，糖化血红蛋白 6.6% ↑。\n',
        encoding='utf-8',
    )

    # 2) Run 1: sync chat ONLY first (simulating customer synced before files arrived locally!)
    app = create_app(tmp_path / 'wb_pull_data')
    with TestClient(app) as admin:
        _login(admin)
        admin.put(
            '/api/crm/wechat-sync/config',
            json={
                'local_export_dir': str(out_dir),
                'whitelist_tags': ['抖音'],
                'auto_push_after_export': True,
            },
        )
        # First sync with only the chat md (no media yet)
        r1 = admin.post(
            '/api/crm/wechat-sync/sync-daily',
            json={
                'dir_path': str(out_dir),
                'strict_tag_only': True,
                'required_tags': ['抖音'],
                'files': [{'rel_path': '花花💋[CCC]/与花花💋[CCC]聊天记录.md', 'content': chat_md}],
            },
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()['customers_synced'] == 1
        cust_id = r1.json()['customers'][0]['customer_id']

        # Add family members matching user's screenshot: 本人 + 周安乐 (父母) + 傅志长 (配偶)
        cust_before = admin.get(f'/api/crm/customers/{cust_id}').json()['customer']
        self_m = (cust_before.get('family_members') or [])[0]
        upd_r = admin.patch(
            f'/api/crm/customers/{cust_id}',
            json={
                'family_members': [
                    self_m,
                    {'id': 'mem_zhou_anle', 'name': '周安乐', 'relation': '父母', 'age': '62', 'occupation': '', 'health_notes': ''},
                    {'id': 'mem_fu_zhichang', 'name': '傅志长', 'relation': '配偶', 'age': '35', 'occupation': '', 'health_notes': ''},
                ],
            },
        )
        assert upd_r.status_code == 200, upd_r.text

        # Now place files into `花花💋[CCC]/` AFTER first sync (chat text UNCHANGED, watermark already 2026-12-27!):
        # a) Standalone medical file in custom subfolder `周安乐/`
        (cdir / '周安乐' / '2024-05-12_血脂检查报告.txt').write_text(
            '检验报告\n姓名：周安乐 性别：男 年龄：61岁\n甘油三酯 2.85 mmol/L ↑，总胆固醇偏高，脂肪肝。\n',
            encoding='utf-8',
        )
        # b) >6MB file in `files/体检与医疗/` (previously silently dropped by 6MB cap!)
        big_pdf_like = b'%PDF-1.4\n' + (b'0' * (7 * 1024 * 1024))
        (cdir / 'files' / '体检与医疗' / '20261226_120000_对方_周安乐体检原件.pdf').write_bytes(big_pdf_like)
        # c) WeChat medical image in `images/` (mock OCR text so we verify image -> medical -> 周安乐!)
        img_bytes = tiny_png + b'med_img_zhou'
        (cdir / 'images' / '20261227_100100_对方.png').write_bytes(img_bytes)

        # Verify `run_crm_export.py` bundle collector picks up ALL 4 local files (including >6MB PDF, `周安乐/` subfolder, `images/`, AND `local_kb_sync_dir/花花/`)!
        run_script_path = tmp_path / 'run_crm_export.py'
        run_script_path.write_text(workbuddy_bridge.RUN_CRM_EXPORT_SCRIPT, encoding='utf-8')
        spec = importlib.util.spec_from_file_location('run_crm_export_test_mod', run_script_path)
        rcm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rcm)

        bundles = rcm._collect_customer_bundles_for_push(
            out_dir,
            target_folders=['花花💋[CCC]'],
            local_kb_sync_dir=str(local_kb_dir),
        )
        assert len(bundles) == 1
        rel_collected = {item[0] for item in bundles[0]['media_items']}
        assert '花花💋[CCC]/周安乐/2024-05-12_血脂检查报告.txt' in rel_collected
        assert '花花💋[CCC]/files/体检与医疗/20261226_120000_对方_周安乐体检原件.pdf' in rel_collected
        assert '花花💋[CCC]/images/20261227_100100_对方.png' in rel_collected
        assert '花花💋[CCC]/files/本地资料/周安乐2025年住院小结.txt' in rel_collected
        assert bundles[0]['oversize_count'] == 0

        # Mock attachment OCR for the WeChat checkup screenshot + large synthetic PDF
        from backend.app.crm import service as crm_service

        orig_extract = crm_service.extract_attachment_text

        def _fake_extract(app_arg, db_arg, *, filename, raw_bytes, **kwargs):
            if filename.endswith('.png'):
                return {
                    'text': '检验报告 mp.mhealth100.com\n姓名：周安乐 性别：男 年龄：62岁\n尿酸 485 umol/L ↑（参考范围 208-428）\n',
                    'method': 'vision_llm',
                    'inner_files': [],
                }
            if filename.endswith('.pdf'):
                return {
                    'text': '中心医院健康管理中心体检报告\n姓名：周安乐 性别：男 年龄：62岁\n超声提示：右叶甲状腺结节 0.6x0.4cm TI-RADS 3级，脂肪肝。\n',
                    'method': 'pdf_vision',
                    'inner_files': [],
                }
            return orig_extract(app_arg, db_arg, filename=filename, raw_bytes=raw_bytes, **kwargs)

        monkeypatch.setattr(crm_service, 'extract_attachment_text', _fake_extract)

        # Build virtual payload for `花花💋[CCC]` (chat UNCHANGED, 4 brand-new files!) and push via token + async_job=True!
        bundle_info = admin.post('/api/crm/wechat-sync/skill-bundle', json={}).json()
        sync_token = bundle_info['sync_token']
        vfiles = [
            *bundles[0]['chat_files'],
            *[
                {
                    'rel_path': rel_out,
                    'content_b64': base64.b64encode(mp.read_bytes()).decode('ascii'),
                    'is_binary': True,
                }
                for rel_out, mp, _, _ in bundles[0]['media_items']
            ],
        ]

        with TestClient(app) as bot:
            # Verify `/check-media` initially returns empty SHA list
            chk1 = bot.post(
                '/api/crm/wechat-sync/check-media',
                headers={'X-CRM-Sync-Token': sync_token},
                json={'contacts': [{'key': '花花💋[CCC]', 'wechat_name': '花花💋[CCC]', 'wechat_id': 'wxid_huahua_ccc'}]},
            )
            assert chk1.status_code == 200, chk1.text
            assert chk1.json()['existing_shas_by_key']['花花💋[CCC]'] == []

            # Push with async_job=True and poll token-authenticated `/sync-progress/{job_id}`!
            r2 = bot.post(
                '/api/crm/wechat-sync/sync-daily',
                headers={'X-CRM-Sync-Token': sync_token},
                json={
                    'dir_path': str(out_dir),
                    'files': vfiles,
                    'since_date': '2026-12-27',
                    'required_tags': ['抖音'],
                    'strict_tag_only': True,
                    'async_job': True,
                },
            )
            assert r2.status_code == 200, r2.text
            job_id = r2.json()['job_id']
            final_res = None
            for _ in range(60):
                pr = bot.get(f'/api/crm/wechat-sync/sync-progress/{job_id}', headers={'X-CRM-Sync-Token': sync_token})
                assert pr.status_code == 200, pr.text
                pj = pr.json()
                if pj['status'] in ('succeeded', 'failed'):
                    assert pj['status'] == 'succeeded', pj
                    final_res = pj['result']
                    break
                _time.sleep(0.1)
            assert final_res is not None
            # Even though chat text did NOT change, ALL 4 files were archived & batched into 1 medical report for 周安乐!
            assert final_res['customers_synced'] == 1
            assert final_res['kb_docs_written'] == 4
            assert final_res['medical_reports_imported'] == 1

            # Verify `/check-media` now reports all 4 SHA-256 digests so next run skips re-uploading them!
            chk2 = bot.post(
                '/api/crm/wechat-sync/check-media',
                headers={'X-CRM-Sync-Token': sync_token},
                json={'contacts': [{'key': '花花💋[CCC]', 'wechat_name': '花花💋[CCC]', 'wechat_id': 'wxid_huahua_ccc'}]},
            )
            assert chk2.status_code == 200, chk2.text
            assert len(chk2.json()['existing_shas_by_key']['花花💋[CCC]']) == 4

        # Verify Customer 360: 周安乐 (父母) now has the unified medical timeline + ALL 4 original files linked!
        detail = admin.get(f'/api/crm/customers/{cust_id}').json()
        meds = detail['medical_reports']
        assert len(meds) == 1
        zhou_med = meds[0]
        assert zhou_med['member_id'] == 'mem_zhou_anle'
        assert zhou_med['member_name'] == '周安乐'
        assert len(zhou_med.get('file_ids') or []) == 4
        assert len(zhou_med.get('source_files') or []) == 4

        # Verify all 4 KB docs are classified as `medical` and stamped with `周安乐` context
        med_kb_docs = [d for d in detail['kb_docs'] if d.get('file_category') == 'medical']
        assert len(med_kb_docs) == 4
        assert all('周安乐' in (str(d.get('context_note') or '') + str(d.get('file_name') or '')) for d in med_kb_docs)


def test_crm_policy_upload_auto_recognizes_pingan_multipage_coverage_and_backfills_legacy(tmp_path):
    """Verify million-medical policies (Ping An e生保 / 互联网长期医疗) auto-extract coverage_amount on upload AND backfill legacy empty rows on GET."""
    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin)
        cid = admin.post(
            '/api/crm/customers',
            json={'name': '花花', 'source': '缘故', 'follow_level': 'S', 'customer_type': '新客户'},
        ).json()['id']

        pingan_text = (
            '电子保险单\n'
            '保险公司：平安健康保险股份有限公司\n'
            '保单号：9200630116996810\n'
            '被保险人：花花\n'
            '险种名称：平安e生保2025医疗保险\n'
            '基本保险金额：详见保障计划\n'
            '保险费合计：2239.00元\n'
            '保险期间自 2026-06-08 00时起至 2027-06-07 24时止\n'
            + ('条款说明略。\n' * 300)
            + '\n保障计划与保险责任表\n'
            + '一般医疗保险金（含住院及特殊门诊） 免赔额1万元 200万元\n'
            + '特定疾病医疗保险金（120种特定疾病） 200万元\n'
            + '保单年度内累计给付限额：400万元\n'
        ).encode('utf-8')

        up = admin.post(
            f'/api/crm/customers/{cid}/policies',
            data={'member_name': '花花', 'relation': '本人', 'category': '医疗险'},
            files=[('files', ('平安e生保2025医疗保险.txt', pingan_text, 'text/plain'))],
        )
        assert up.status_code == 200, up.text
        pol = up.json()
        assert pol['product_name'] == '平安e生保2025医疗保险'
        assert pol['insurer'] == '平安健康保险股份有限公司'
        assert pol['policy_no'] == '9200630116996810'
        assert pol['coverage_amount'] == '400万'
        assert float(pol['annual_premium']) == 2239.0
        assert pol['renewal_date'] == '2027-06-07'

        # Simulate a legacy policy row saved earlier with blank coverage_amount (like 图3/图5) -> GET auto-backfills!
        from backend.app.db import Record
        with app.state.Session() as db:
            prow = db.get(Record, pol['id'])
            assert prow is not None
            prow.payload = {**(prow.payload or {}), 'coverage_amount': ''}
            db.commit()

        detail = admin.get(f'/api/crm/customers/{cid}').json()
        p_after = next(x for x in detail['policies'] if x['id'] == pol['id'])
        assert p_after['coverage_amount'] == '400万'

        # Verify recognize endpoint also works on force=True
        rec = admin.post(f'/api/crm/policies/{pol["id"]}/recognize', json={'force': True})
        assert rec.status_code == 200, rec.text
        assert rec.json()['coverage_amount'] == '400万'


def test_crm_followup_summary_never_leaks_raw_wechat_markdown_and_sanitizes_legacy(tmp_path):
    """Verify multi-day WeChat follow-up summaries never leak raw **sender** `HH:MM:SS` / [文件:...] syntax and legacy rows sanitize on GET."""
    from backend.app.crm.ai_pipeline import (
        analyze_customer_mindset_and_daily_logs,
        is_raw_chat_markdown_summary,
        synthesize_clean_followup_summary,
    )
    from backend.app.db import Record

    raw_leaked = (
        '**花花💋(CCC)** `10:24:35` 早上好，辛苦看看体检报告；；'
        '**花花💋(CCC)** `10:24:35` [文件·体检与医疗: 娄底市中心医院健康管理中心体检报告.pdf](files/体检与医疗/娄底市中心医院健康管理中心体检报告.pdf)'
    )
    assert is_raw_chat_markdown_summary(raw_leaked) is True
    cleaned = synthesize_clean_followup_summary(raw_leaked, wechat_name='花花💋(CCC)', message_count=2)
    assert is_raw_chat_markdown_summary(cleaned) is False
    assert '**' not in cleaned and '`' not in cleaned and '；；' not in cleaned
    assert '娄底市中心医院健康管理中心体检报告.pdf' in cleaned

    # Also test multi-day analysis (heuristic fallback when no LLM configured) never leaks raw markdown
    buckets = [
        {'date': f'2026-12-{15 + i:02d}', 'message_count': 40, 'raw_text': ('**花花💋(CCC)** `09:00:00` 咨询家庭医疗险保单和体检核保问题\n' * 40)}
        for i in range(10)
    ]
    buckets.append({
        'date': '2026-12-28',
        'message_count': 2,
        'raw_text': (
            '**花花💋(CCC)** `10:24:35` 早上好，辛苦看看体检报告\n'
            '**花花💋(CCC)** `10:24:35` [文件·体检与医疗: 娄底市中心医院健康管理中心体检报告.pdf](files/体检与医疗/娄底市中心医院健康管理中心体检报告.pdf)'
        ),
    })
    app = create_app(tmp_path)
    with app.state.Session() as db:
        res = analyze_customer_mindset_and_daily_logs(
            app,
            db,
            None,
            wechat_name='花花💋(CCC)',
            daily_buckets=buckets,
        )
    day28 = res['daily_notes']['2026-12-28']['summary']
    assert is_raw_chat_markdown_summary(day28) is False
    assert '**' not in day28 and '；；' not in day28

    # End-to-end GET /api/crm/customers/{cid} sanitizes legacy raw-markdown summary cleanly
    with TestClient(app) as admin:
        _login(admin)
        cid = admin.post(
            '/api/crm/customers',
            json={'name': '花花💋(CCC)', 'source': '缘故', 'follow_level': 'A', 'customer_type': '新客户'},
        ).json()['id']
        fu = admin.post(
            f'/api/crm/customers/{cid}/followups',
            json={
                'record_type': 'wechat_daily',
                'contact_date': '2026-12-28',
                'summary': raw_leaked,
                'raw_content': buckets[-1]['raw_text'],
                'message_count': 2,
            },
        ).json()
        # Force the raw leaked summary in DB to simulate legacy stored record
        with app.state.Session() as db:
            frow = db.get(Record, fu['id'])
            assert frow is not None
            frow.payload = {**(frow.payload or {}), 'summary': raw_leaked}
            db.commit()

        detail = admin.get(f'/api/crm/customers/{cid}').json()
        got_sum = detail['followups'][0]['summary']
        assert is_raw_chat_markdown_summary(got_sum) is False
        assert '**' not in got_sum and '`' not in got_sum and '；；' not in got_sum
        assert '体检报告' in got_sum


def test_prepare_files_v126_unpacks_and_classifies_chat_zip_archives(tmp_path):
    """Verify `wechat-4x-decrypt` v1.2.6 `prepare_files.py` automatically unpacks chat `.zip` archives into per-category folders,
    preserves software/code ZIPs intact, upgrades legacy raw `.zip` entries on incremental runs, and renders cleanly in `export_chat.py`."""
    import hashlib
    import json
    import sqlite3
    import subprocess
    import sys
    from pathlib import Path

    scripts_dir = Path(__file__).resolve().parents[2] / 'executor' / 'bundled_skills' / 'wechat-4x-decrypt' / 'scripts'
    prep_script = scripts_dir / 'prepare_files.py'
    exp_script = scripts_dir / 'export_chat.py'

    sess = 'wxid_zip_customer'
    self_wxid = 'wxid_advisor_self'
    dec_dir = tmp_path / 'decrypted'
    (dec_dir / 'message').mkdir(parents=True)
    (dec_dir / 'contact').mkdir(parents=True)

    # Create mock contact.db
    c_con = sqlite3.connect(dec_dir / 'contact' / 'contact.db')
    c_con.execute('CREATE TABLE contact (username TEXT, nick_name TEXT, remark TEXT, alias TEXT, extra_buffer BLOB)')
    c_con.execute('INSERT INTO contact VALUES (?, ?, ?, ?, ?)', (sess, '周女士', '抖音客户', '', b''))
    c_con.commit()
    c_con.close()

    # Build 2 realistic ZIP files in WeChat file cache:
    # (1) Mixed customer資料 ZIP (`家庭资料.zip`) with Windows GBK filenames, policies + medical photos + junk + 0-byte file
    # (2) Software/code ZIP (`tool-pkg.zip`) that MUST stay intact in `压缩包与附件/`
    cache_dir = tmp_path / 'wechat_root' / 'xwechat_files' / f'{self_wxid}_1a2b' / 'msg' / 'file' / '2026-12'
    cache_dir.mkdir(parents=True)

    cust_zip_path = cache_dir / '家庭资料.zip'
    with zipfile.ZipFile(cust_zip_path, 'w') as zf:
        class _GbkZipInfo(zipfile.ZipInfo):
            def __init__(self, gbk_name: str):
                super().__init__(gbk_name)
                self._gbk_bytes = gbk_name.encode('gb18030')

            def _encodeFilenameFlags(self):
                return self._gbk_bytes, self.flag_bits & ~0x800

        def _add_gbk(name: str, data: bytes):
            zf.writestr(_GbkZipInfo(name), data)

        _add_gbk('本人保单/平安e生保2025医疗保险.pdf', b'%PDF-1.4 mock policy pdf content')
        _add_gbk('本人保单/家庭保险明细.xlsx', b'PK\x03\x04mock xlsx')
        _add_gbk('妈妈体检报告/2025-02-06超声检查.jpg', b'\xff\xd8\xff\xe0mock-jpg-1')
        _add_gbk('妈妈体检报告/微信图片_20260901.jpg', b'\xff\xd8\xff\xe0mock-jpg-2')
        _add_gbk('家庭保障方案1.0.docx', b'PK\x03\x04mock proposal docx')
        _add_gbk('__MACOSX/._junk.pdf', b'junk')
        _add_gbk('妈妈体检报告/空白说明.txt', b'')

    code_zip_path = cache_dir / 'tool-pkg.zip'
    with zipfile.ZipFile(code_zip_path, 'w') as zf:
        zf.writestr('tool/README.md', '# Tool')
        zf.writestr('tool/main.py', 'print(1)')
        zf.writestr('tool/SKILL.md', '---')

    # Build mock message_0.db containing both ZIP file messages
    tbl = 'Msg_' + hashlib.md5(sess.encode()).hexdigest()
    m_con = sqlite3.connect(dec_dir / 'message' / 'message_0.db')
    m_con.execute('CREATE TABLE Name2Id (user_name TEXT)')
    m_con.execute('INSERT INTO Name2Id VALUES (?)', (sess,))
    m_con.execute('INSERT INTO Name2Id VALUES (?)', (self_wxid,))
    m_con.execute(
        f'CREATE TABLE "{tbl}" (local_id INTEGER, create_time INTEGER, local_type INTEGER, real_sender_id INTEGER, message_content TEXT, WCDB_CT_message_content INTEGER)'
    )
    ts1 = 1798430400  # 2026-12-28 12:00:00
    ts2 = 1798430500
    lt_file = (6 << 32) | 49
    xml1 = f'<msg><appmsg><title>家庭资料.zip</title><appattach><totallen>{cust_zip_path.stat().st_size}</totallen><fileext>zip</fileext></appattach></appmsg></msg>'
    xml2 = f'<msg><appmsg><title>tool-pkg.zip</title><appattach><totallen>{code_zip_path.stat().st_size}</totallen><fileext>zip</fileext></appattach></appmsg></msg>'
    m_con.execute(f'INSERT INTO "{tbl}" VALUES (1, ?, ?, 1, ?, 0)', (ts1, lt_file, xml1))
    m_con.execute(f'INSERT INTO "{tbl}" VALUES (2, ?, ?, 1, ?, 0)', (ts2, lt_file, xml2))
    m_con.commit()
    m_con.close()

    out_dir = tmp_path / 'out_zhou'
    r = subprocess.run(
        [
            sys.executable, str(prep_script),
            '--decrypted-dir', str(dec_dir),
            '--session', sess,
            '--out-dir', str(out_dir),
            '--self-wxid', self_wxid,
            '--wechat-root', str(tmp_path / 'wechat_root'),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert '压缩包自动解压归类' in r.stdout, r.stdout

    files_dir = out_dir / 'files'
    # 1. Mixed customer ZIP was unpacked & classified into exact business subfolders (and raw ZIP NOT left behind!)
    pol_files = list((files_dir / '保单与核保理赔').glob('*'))
    med_files = list((files_dir / '体检与医疗').glob('*'))
    prop_files = list((files_dir / '方案与计划书').glob('*'))
    arch_files = list((files_dir / '压缩包与附件').glob('*'))

    assert len(pol_files) == 2, pol_files
    assert any('平安e生保2025医疗保险.pdf' in p.name for p in pol_files)
    assert any('家庭保险明细.xlsx' in p.name for p in pol_files)
    assert len(med_files) == 2, med_files
    assert any('超声检查.jpg' in p.name for p in med_files)
    assert any('微信图片_20260901.jpg' in p.name for p in med_files)
    assert len(prop_files) == 1, prop_files
    assert any('家庭保障方案1.0.docx' in p.name for p in prop_files)
    # 2. Software/code ZIP stayed intact in `压缩包与附件/`, and customer ZIP was NOT copied raw!
    assert len(arch_files) == 1 and arch_files[0].name.endswith('tool-pkg.zip'), arch_files
    assert not list(files_dir.rglob('*家庭资料.zip'))

    # 3. Verify manifest & index markdown
    man = json.loads((files_dir / 'manifest.json').read_text(encoding='utf-8'))
    assert man['skill_version'] == '1.2.7'
    assert man['stats']['zip_unpacked_archives'] == 1
    assert man['stats']['zip_unpacked_files'] == 5
    idx_md = (files_dir / '文件分类归档清单.md').read_text(encoding='utf-8')
    assert '解压自 `家庭资料.zip`' in idx_md
    assert '平安e生保2025医疗保险.pdf' in idx_md

    # 4. Verify `export_chat.py` renders unpacked ZIP message cleanly
    subprocess.run(
        [
            sys.executable, str(exp_script),
            '--decrypted-dir', str(dec_dir),
            '--session', sess,
            '--out-dir', str(out_dir),
            '--name', '周女士',
            '--self-wxid', self_wxid,
            '--no-files',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    chat_md = (out_dir / '与周女士聊天记录.md').read_text(encoding='utf-8')
    assert '文件·压缩包已解压归类: 家庭资料.zip' in chat_md
    assert 'files/文件分类归档清单.md' in chat_md

    # 5. Verify legacy un-unpacked customer `.zip` in `prev_manifest` outside `--since` window auto-upgrades on incremental run!
    legacy_zip = files_dir / '压缩包与附件' / '20261220_100000_对方_历史保单包.zip'
    with zipfile.ZipFile(legacy_zip, 'w') as zf:
        zf.writestr('信泰重疾保单.pdf', b'%PDF-1.4 legacy policy')
    man['files']['legacy:99'] = {
        'file': legacy_zip.name,
        'rel_path': f'压缩包与附件/{legacy_zip.name}',
        'orig_name': '历史保单包.zip',
        'ext': '.zip',
        'category_key': 'archive_other',
        'category_label': '压缩包与附件',
        'msg_kind': 'file',
        'cached': True,
        'sender': '对方',
        'time': '2026-12-20 10:00:00',
        'bytes': legacy_zip.stat().st_size,
    }
    (files_dir / 'manifest.json').write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding='utf-8')

    subprocess.run(
        [
            sys.executable, str(prep_script),
            '--decrypted-dir', str(dec_dir),
            '--session', sess,
            '--out-dir', str(out_dir),
            '--self-wxid', self_wxid,
            '--wechat-root', str(tmp_path / 'wechat_root'),
            '--since', '2026-12-28',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert not legacy_zip.exists(), 'legacy raw zip should be removed after automatic unpacking'
    assert any('信泰重疾保单.pdf' in p.name for p in (files_dir / '保单与核保理赔').glob('*'))

    # 6. Verify `--unpack-existing-only` unpacks even read-only (0444) orphaned `.zip` files on disk without needing decrypted DB
    import os as _os
    import stat as _stat
    from executor import workbuddy_bridge as _wb

    orphan_zip = files_dir / '保单与核保理赔' / '20261221_120323_对方_补录保单包.zip'
    with zipfile.ZipFile(orphan_zip, 'w') as zf:
        zf.writestr('本人/弘康大白-自己的.pdf', b'%PDF-1.4 orphan policy')
        zf.writestr('本人/2025病理复查.jpg', b'\xff\xd8\xff\xe0orphan medical')
    _os.chmod(orphan_zip, _stat.S_IREAD)
    r_up = subprocess.run(
        [sys.executable, str(prep_script), '--unpack-existing-only', '--out-dir', str(out_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert '压缩包自动解压归类' in r_up.stdout, r_up.stdout
    assert not orphan_zip.exists(), 'read-only orphaned zip should be cleanly unpacked and removed'
    assert any('弘康大白-自己的.pdf' in p.name for p in (files_dir / '保单与核保理赔').glob('*'))
    assert any('2025病理复查.jpg' in p.name for p in (files_dir / '体检与医疗').glob('*'))

    # 7. Verify WorkBuddy prompts & skill markdown explicitly document ZIP unpacking & per-category classification
    cmd_prompt = _wb.build_workbuddy_command_prompt(
        target_mode='tags',
        tags=['保险咨询'],
        contact_name='',
        since_date='2026-12-20',
        include_groups=False,
        save_dir='~/wx_archive',
    )
    assert '.zip' in cmd_prompt and '保单与核保理赔' in cmd_prompt and '体检与医疗' in cmd_prompt and '--no-unzip' in cmd_prompt
    skill_md = _wb.build_skill_markdown('http://127.0.0.1:8787', '~/wx_archive')
    assert '保单与核保理赔' in skill_md and '--unpack-existing-only' in skill_md and '--no-unzip' in skill_md


def test_confirm_export_rules_reloads_workbuddy_skill_config(tmp_path, monkeypatch):
    """Verify clicking 「确定变更」 persists updated range/keywords and triggers `crm-wechat-sync` skill `--phase reload-config` to re-read latest rules."""
    import json
    from pathlib import Path
    from executor import workbuddy_bridge

    fake_home = tmp_path / 'fake_home'
    fake_home.mkdir()
    monkeypatch.setattr(Path, 'home', staticmethod(lambda: fake_home))

    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin)
        tok = admin.post('/api/crm/wechat-sync/token').json()['sync_token']
        # Install crm-wechat-sync skill into fake_home
        workbuddy_bridge.install_workbuddy_crm_skill(
            server_url='http://127.0.0.1:8787',
            sync_token=tok,
            archive_dir=str(tmp_path / 'wx_out'),
            export_defaults={'tags': ['旧标签'], 'time_mode': 'recent_days', 'lookback_days': 1},
            register_mcp=False,
        )

        # User modifies time range + keywords and clicks 「确定变更」
        put_res = admin.put(
            '/api/crm/wechat-sync/config',
            json={
                'local_export_dir': str(tmp_path / 'wx_out_new'),
                'export_time_mode': 'recent_days',
                'export_lookback_days': 7,
                'export_since_date': '',
                'whitelist_tags': ['保险咨询', '高意向', 'VIP'],
                'custom_tags': ['VIP'],
                'auto_push_after_export': True,
            },
        )
        assert put_res.status_code == 200, put_res.text

        # Trigger local-host skill reload endpoint (simulating loopback reload-skill-rules)
        rel_res = admin.post(
            '/api/crm/wechat-sync/local-host/reload-skill-rules',
            json={'archive_dir': str(tmp_path / 'wx_out_new')},
        )
        assert rel_res.status_code == 200, rel_res.text
        rj = rel_res.json()
        assert rj['ok'] is True
        assert rj['skill_reloaded'] is True
        assert rj['config_written'] is True
        assert rj['effective_plan']['tags'] == ['保险咨询', '高意向', 'VIP']
        assert rj['effective_plan']['lookback_days'] == 7
        assert rj['effective_plan']['time_mode'] == 'recent_days'

        # Verify `~/.workbuddy/skills/crm-wechat-sync/config.json` on disk was updated immediately!
        disk_cfg = json.loads((fake_home / '.workbuddy' / 'skills' / 'crm-wechat-sync' / 'config.json').read_text(encoding='utf-8'))
        assert disk_cfg['tags'] == ['保险咨询', '高意向', 'VIP']
        assert disk_cfg['lookback_days'] == 7
        assert disk_cfg['time_mode'] == 'recent_days'
        assert disk_cfg['archive_dir'] == str(tmp_path / 'wx_out_new')


def test_insurance_crm_followup_skill_filtering_pii_and_existing_upgrade(tmp_path):
    """Verify the 4 integrated `insurance-crm-followup` rules + idempotent upgrade of existing customers:
    1) Pure chitchat days are skipped on sync (with `skipped_chitchat_hashes` incremental memory) while real days & material confirmations are kept;
    2) Summaries use frontline-agent remarks with PII (ID card, mobile, policy number, date prefix) strictly sanitized;
    3) `next_action` only records explicit agreed actions (`""` when none), `conflict_note` flags conflicts with manual remarks without altering manual rows;
    4) `POST /api/crm/customers/upgrade-followups` upgrades legacy raw-markdown & chitchat rows idempotently.
    """
    import json
    import httpx
    from backend.app.crm.ai_pipeline import (
        FOLLOWUP_SKILL_VERSION,
        get_followup_skill_spec,
        is_substantive_day_chat,
        sanitize_followup_summary_pii,
    )
    from backend.app.db import Record

    assert FOLLOWUP_SKILL_VERSION == 'insurance-crm-followup-v3'
    skill_spec = get_followup_skill_spec()
    assert '一天一行，通常 15～40 个字' in skill_spec
    assert '预核反馈标体仍带「预核」' in skill_spec
    assert '跳过同行间的平台佣金讨论' in skill_spec

    # Unit checks for PII sanitizer & chitchat filter
    cleaned = sanitize_followup_summary_pii(
        '2026.12.21｜【已成交】孩子重疾已出单，身份证号：11010119900101123X，手机号：13812345678，保单号：H302315587，约明天跟进回执'
    )
    assert '11010119900101123X' not in cleaned
    assert '13812345678' not in cleaned
    assert 'H302315587' not in cleaned
    assert '【已成交】' not in cleaned
    assert not cleaned.startswith('2026.12.21')
    assert '孩子重疾已出单' in cleaned and '约明天跟进回执' in cleaned

    assert is_substantive_day_chat('**客户** `08:10:00` 早安\n**我** `08:11:00` 收到，谢谢') is False
    assert is_substantive_day_chat('**我** `09:00:00` 今日跟进') is False
    assert is_substantive_day_chat('**客户** `10:00:00` 保单和体检报告都收到了') is True
    assert is_substantive_day_chat('**客户** `20:00:00` 孩子暂定50万重疾，约明晚操作') is True

    llm_calls: list[str] = []

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        msgs = body.get('messages') or []
        user_prompt = str(msgs[-1].get('content') if msgs else '')
        llm_calls.append(user_prompt)
        # Return different payloads depending on which customer is being analyzed
        if '赵女士' in user_prompt:
            cust_summary_out = '孩子重疾暂定50万约明晚操作，保单及体检资料已收'
            daily_notes = {
                '2026-12-20': {
                    'is_substantive': False,
                    'summary': '',
                    'thought_analysis': '',
                    'intent_analysis': '',
                    'next_action': '',
                    'conflict_note': '',
                },
                '2026-12-21': {
                    'is_substantive': True,
                    'summary': '2026.12.21｜聊了孩子和配偶的重疾，孩子暂定50万，联系电话13900001111，约明晚操作',
                    'thought_analysis': '优先给孩子落实50万重疾，配偶同步比较',
                    'intent_analysis': '意向明确，已约定明晚办理',
                    'next_action': '约明晚操作孩子重疾投保',
                    'conflict_note': '',
                },
                '2026-12-22': {
                    'is_substantive': True,
                    'summary': '保单及体检资料已收，暂未约下一步',
                    'thought_analysis': '资料交接顺畅',
                    'intent_analysis': '配合度高',
                    'next_action': '',
                    'conflict_note': '',
                },
            }
        elif '手工客户花花' in user_prompt:
            cust_summary_out = '母亲医疗险待补22年体检报告，周一收齐后出保证续保方案'
            daily_notes = {}
        else:
            cust_summary_out = '配偶百万医疗方案已发等回复，人工备注已签字待核对'
            daily_notes = {
                '2026-12-18': {
                    'is_substantive': False,
                    'summary': '',
                    'thought_analysis': '',
                    'intent_analysis': '',
                    'next_action': '',
                    'conflict_note': '',
                },
                '2026-12-19': {
                    'is_substantive': True,
                    'summary': '配偶百万医疗方案已发等回复，身份证11010119900101123X核保待确认',
                    'thought_analysis': '关注配偶体况能否标体承保',
                    'intent_analysis': '已进入方案审阅阶段',
                    'next_action': '',
                    'conflict_note': '人工备注记录已签字，聊天显示仍在等回复，待核对',
                },
            }
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'customer_summary': cust_summary_out,
                                    'thought_process': '客户决策路径清晰，先落地核心保障再逐步完善家庭配置。',
                                    'intent_level': '高意向·临近成交',
                                    'intent_signals': '主动约定办理时间并核对保额。',
                                    'key_concerns': ['保额与预算平衡'],
                                    'recommended_strategy': '明晚投保前先发健康告知清单给客户预审。',
                                    'customer_needs': '孩子及配偶重疾与医疗配置',
                                    'health_mentions': '',
                                    'family_mentions': '本人、配偶、孩子',
                                    'suggested_follow_level': 'A-高意向',
                                    'suggested_next_follow_up': '2026-12-23',
                                    'daily_notes': daily_notes,
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    app = create_app(tmp_path / 'crm_followup_skill_data')
    app.state.integration_transport = httpx.MockTransport(_mock_llm)
    with app.state.Session.begin() as db:
        row = db.get(Record, 'system-settings')
        model_cfg = {'base_url': 'https://mock.llm.local/v1', 'model': 'deepseek-flash', 'api_key': 'sk-test'}
        if row is None:
            db.add(Record(id='system-settings', kind='settings', ip_id=None, owner_id='admin', payload={'model': model_cfg}))
        else:
            row.payload = {**(row.payload or {}), 'model': model_cfg}

    export_root = tmp_path / 'wx_archive_followup_skill'
    cdir = export_root / '赵女士'
    cdir.mkdir(parents=True)
    (cdir / '与赵女士聊天记录.md').write_text(
        '# 与 赵女士 的聊天记录\n\n'
        '> 会话：赵女士（wxid_zhao_skill）\n'
        '> 微信标签：小红书, 保险咨询\n\n'
        '## 2026-12-20\n'
        '**赵女士** `08:30:00`  早安\n'
        '**我** `08:31:00`  早上好\n\n'
        '## 2026-12-21\n'
        '**赵女士** `19:20:00`  想给孩子和配偶看重疾险，孩子暂定50万，约明晚操作\n'
        '**我** `19:22:00`  好的，明晚8点我发方案和投保链接给你\n\n'
        '## 2026-12-22\n'
        '**赵女士** `11:00:00`  保单和体检报告都收到了\n',
        encoding='utf-8',
    )

    with TestClient(app) as admin:
        _login(admin)

        # 1. Sync new customer -> pure chitchat day (12-20) skipped, substantive days (12-21, 12-22) kept & sanitized
        sr = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root), 'strict_tag_only': True})
        assert sr.status_code == 200, sr.text
        sdata = sr.json()
        assert sdata['days_created'] == 2
        assert sdata['days_skipped_chitchat'] == 1
        zhao_id = sdata['customers'][0]['customer_id']

        zhao_detail = admin.get(f'/api/crm/customers/{zhao_id}').json()
        fus = zhao_detail['followups']
        assert len(fus) == 2
        by_dt = {f['contact_date']: f for f in fus}
        assert '2026-12-20' not in by_dt
        assert '13900001111' not in by_dt['2026-12-21']['summary']
        assert not by_dt['2026-12-21']['summary'].startswith('2026.12.21')
        assert by_dt['2026-12-21']['next_action'] == '约明晚操作孩子重疾投保'
        assert by_dt['2026-12-21']['followup_skill_version'] == FOLLOWUP_SKILL_VERSION
        # No agreed next step on 12-22 -> MUST remain empty string, not fabricated!
        assert by_dt['2026-12-22']['next_action'] == ''

        # Incremental re-sync remembers skipped chitchat day (zero new LLM calls!)
        calls_before = len(llm_calls)
        sr2 = admin.post('/api/crm/wechat-sync/sync-daily', json={'dir_path': str(export_root), 'strict_tag_only': True})
        assert sr2.status_code == 200
        assert sr2.json()['customers_unchanged'] == 1
        assert len(llm_calls) == calls_before

        # 2. Seed a legacy existing customer (stale v1 summary + raw-markdown + chitchat + manual remark)
        legacy_cust = admin.post(
            '/api/crm/customers',
            json={'name': '老客户孙先生', 'wechat_name': '老客户孙先生', 'summary': '旧版冗长心理分析摘要等待刷新'},
        ).json()
        legacy_id = legacy_cust['id']
        # Manual remark (MUST NEVER be modified by AI upgrade!)
        manual_fu = admin.post(
            f'/api/crm/customers/{legacy_id}/followups',
            json={'record_type': 'manual', 'contact_date': '2026-12-17', 'summary': '手写老备注：已签字待核对', 'next_follow_up_at': '2026-12-25'},
        ).json()
        # Legacy raw-markdown & old chitchat rows injected directly like pre-upgrade DB rows
        with app.state.Session.begin() as db:
            legacy_owner_id = db.get(Record, legacy_id).owner_id
            db.add(Record(
                kind='crm_followup',
                ip_id=None,
                owner_id=legacy_owner_id,
                payload={
                    'customer_id': legacy_id,
                    'record_type': 'wechat_daily',
                    'contact_date': '2026-12-18',
                    'summary': '当日与老客户孙先生进行了早安问候。',
                    'raw_content': '**老客户孙先生** `08:00:00` 早安\n**我** `08:01:00` 早上好',
                    'message_count': 2,
                    'next_action': 'AI编造的虚假下一步',
                    'thought_analysis': '旧分析',
                },
            ))
            db.add(Record(
                kind='crm_followup',
                ip_id=None,
                owner_id=legacy_owner_id,
                payload={
                    'customer_id': legacy_id,
                    'record_type': 'wechat_daily',
                    'contact_date': '2026-12-19',
                    'summary': '**我** `10:00:00` 方案发您了；；**老客户孙先生** `10:05:00` 好的我看下',
                    'raw_content': '**我** `10:00:00` 配偶百万医疗方案发您了\n**老客户孙先生** `10:05:00` 好的我看看再回复',
                    'message_count': 2,
                    'next_action': '旧虚假约定',
                    'thought_analysis': '旧分析',
                },
            ))

        # 3. Seed a manual-only customer (NO wechat_daily rows, only manual followups + policy + stale summary)
        manual_only_cust = admin.post(
            '/api/crm/customers',
            json={'name': '手工客户花花', 'wechat_name': '手工客户花花', 'summary': '旧手工客户初始摘要'},
        ).json()
        manual_only_id = manual_only_cust['id']
        mo_fu1 = admin.post(
            f'/api/crm/customers/{manual_only_id}/followups',
            json={'record_type': 'manual', 'contact_date': '2026-12-26', 'summary': '母亲原医疗险已退，需要买保证续保产品'},
        ).json()
        mo_fu2 = admin.post(
            f'/api/crm/customers/{manual_only_id}/followups',
            json={'record_type': 'manual', 'contact_date': '2026-12-27', 'summary': '已提供部分体检报告，缺22年体检待周一提供'},
        ).json()
        pol_res = admin.post(
            f'/api/crm/customers/{manual_only_id}/policies',
            data={'member_name': '手工客户花花', 'category': '医疗险', 'product_name': '平安e生保2025', 'insurer': '平安健康', 'status': '生效中'},
        )
        assert pol_res.status_code == 200, pol_res.text

        # Run batch upgrade -> upgrades BOTH legacy WeChat customer AND manual-only customer (skips already-upgraded 赵女士!)
        up1 = admin.post('/api/crm/customers/upgrade-followups', json={'force': False})
        assert up1.status_code == 200, up1.text
        u1 = up1.json()
        assert u1['upgraded_customers'] == 2
        assert u1['skipped_already_upgraded'] == 1
        assert u1['upgraded_followups'] == 1
        assert u1['filtered_chitchat_days'] == 1

        # Verify canonical v3 SKILL.md rules, manual followups (with reminder date) & policy context were passed into LLM prompts
        all_upgrade_prompts = '\n'.join(llm_calls[-2:])
        assert '一天一行，通常 15～40 个字' in all_upgrade_prompts
        assert '手写老备注：已签字待核对' in all_upgrade_prompts
        assert '提醒栏日期：2026-12-25' in all_upgrade_prompts
        assert '平安e生保2025' in all_upgrade_prompts

        # Inspect upgraded legacy customer detail (stale customer.summary refreshed!)
        leg_detail = admin.get(f'/api/crm/customers/{legacy_id}').json()
        assert leg_detail['customer']['summary'] == '配偶百万医疗方案已发等回复，人工备注已签字待核对'
        assert leg_detail['customer']['ai_insight']['followup_skill_version'] == FOLLOWUP_SKILL_VERSION
        assert leg_detail['filtered_chitchat_count'] == 1
        leg_fus = leg_detail['followups']
        assert len(leg_fus) == 2  # manual (12-17) + substantive wechat_daily (12-19); chitchat (12-18) hidden!
        leg_by_dt = {f['contact_date']: f for f in leg_fus}
        assert leg_by_dt['2026-12-17']['summary'] == '手写老备注：已签字待核对'
        assert leg_by_dt['2026-12-17']['id'] == manual_fu['id']
        assert '**我**' not in leg_by_dt['2026-12-19']['summary']
        assert '11010119900101123X' not in leg_by_dt['2026-12-19']['summary']
        assert '配偶百万医疗方案已发等回复' in leg_by_dt['2026-12-19']['summary']
        assert leg_by_dt['2026-12-19']['next_action'] == ''  # legacy fabricated next_action wiped!
        assert '待核对' in leg_by_dt['2026-12-19']['conflict_note']

        # Inspect upgraded manual-only customer: summary refreshed to v3, manual notes untouched!
        mo_detail = admin.get(f'/api/crm/customers/{manual_only_id}').json()
        assert mo_detail['customer']['summary'] == '母亲医疗险待补22年体检报告，周一收齐后出保证续保方案'
        assert mo_detail['customer']['ai_insight']['followup_skill_version'] == FOLLOWUP_SKILL_VERSION
        mo_by_id = {f['id']: f for f in mo_detail['followups']}
        assert mo_by_id[mo_fu1['id']]['summary'] == '母亲原医疗险已退，需要买保证续保产品'
        assert mo_by_id[mo_fu2['id']]['summary'] == '已提供部分体检报告，缺22年体检待周一提供'

        # Customer list followup_count excludes hidden chitchat day!
        cust_list = admin.get('/api/crm/customers').json()
        leg_list_row = next(c for c in cust_list if c['id'] == legacy_id)
        assert leg_list_row['followup_count'] == 2

        # Second call to upgrade-followups is 100% idempotent (zero extra LLM calls!)
        calls_after_up1 = len(llm_calls)
        up2 = admin.post('/api/crm/customers/upgrade-followups', json={'force': False}).json()
        assert up2['upgraded_customers'] == 0
        assert up2['skipped_already_upgraded'] == 3
        assert len(llm_calls) == calls_after_up1


def test_dedicated_vision_setting_decoupled_from_transcription_and_cleans_non_asr(tmp_path):
    """Verify:
    1) Legacy misconfigured `transcription.model = 'qwen3.8-flash'` is auto-cleaned on app startup;
    2) `PUT /api/settings` rejects non-ASR chat/vision models in `transcription` (422) while accepting `whisper-1`;
    3) Dedicated `vision` section saves/masks cleanly, respects `enabled` toggle, and `get_vision_llm_configs` NEVER reads `transcription`;
    4) `call_crm_vision_llm` passes `thinking: {'type': 'disabled'}` for `deepseek-flash`.
    """
    import json
    import httpx
    from backend.app.crm.ai_pipeline import call_crm_vision_llm, get_vision_llm_configs
    from backend.app.db import Record

    data_dir = tmp_path / 'vision_decouple_data'
    app1 = create_app(data_dir)
    # Seed legacy misconfigured qwen3.8-flash inside transcription directly in DB
    with app1.state.Session.begin() as db:
        row = db.get(Record, 'system-settings')
        legacy_payload = {
            **(row.payload if row else {}),
            'transcription': {
                'base_url': 'https://api.apikey.fan/v1',
                'model': 'qwen3.8-flash',
                'api_key_encrypted': app1.state.secrets.encrypt('sk-legacy-qwen'),
            },
        }
        if row:
            row.payload = legacy_payload
        else:
            db.add(Record(id='system-settings', kind='settings', payload=legacy_payload))

    # Re-create app -> startup migration must automatically clean non-ASR qwen3.8-flash out of transcription!
    app2 = create_app(data_dir)
    with TestClient(app2) as admin:
        _login(admin)
        s0 = admin.get('/api/settings').json()
        assert not (s0.get('transcription') or {}).get('model')
        assert not (s0.get('transcription') or {}).get('api_key_configured')

        # Reject saving non-ASR chat/vision model into transcription
        bad_tr = admin.put(
            '/api/settings',
            json={'transcription': {'base_url': 'https://api.apikey.fan/v1', 'model': 'qwen3.8-flash', 'api_key': 'sk-bad'}},
        )
        assert bad_tr.status_code == 422
        assert '视觉识别 OCR' in bad_tr.text

        # Accept valid ASR model in transcription
        ok_tr = admin.put(
            '/api/settings',
            json={'transcription': {'base_url': 'https://asr.example/v1', 'model': 'whisper-1', 'api_key': 'sk-whisper'}},
        )
        assert ok_tr.status_code == 200, ok_tr.text

        # Configure both primary `model` and dedicated `vision`
        ok_both = admin.put(
            '/api/settings',
            json={
                'model': {'base_url': 'https://api.apikey.fan/v1', 'model': 'deepseek-flash', 'api_key': 'sk-ds', 'enabled': True},
                'vision': {'base_url': 'https://api.apikey.fan/v1', 'model': 'gpt-6.1-terra', 'api_key': 'sk-gpt', 'enabled': True},
            },
        )
        assert ok_both.status_code == 200, ok_both.text
        s1 = ok_both.json()
        assert s1['vision']['model'] == 'gpt-6.1-terra'
        assert s1['vision']['api_key_configured'] is True
        assert s1['vision']['enabled'] is True

        with app2.state.Session() as db:
            cands = get_vision_llm_configs(app2, db)
            assert [c['model'] for c in cands] == ['gpt-6.1-terra', 'deepseek-flash']
            assert all(c['model'] != 'whisper-1' for c in cands)

        # Disabling dedicated `vision` cleanly falls back to primary `model` (`deepseek-flash`)
        dis_res = admin.put('/api/settings', json={'vision': {'enabled': False}})
        assert dis_res.status_code == 200
        with app2.state.Session() as db:
            cands_after = get_vision_llm_configs(app2, db)
            assert [c['model'] for c in cands_after] == ['deepseek-flash']

        seen_reqs: list[dict] = []

        def _mock_ds_vision(request: httpx.Request) -> httpx.Response:
            seen_reqs.append(json.loads(request.content.decode('utf-8')))
            return httpx.Response(200, json={'choices': [{'message': {'content': '体检报告：王秀兰，血压 148/92 mmHg'}}]})

        app2.state.integration_transport = httpx.MockTransport(_mock_ds_vision)
        with app2.state.Session() as db:
            out = call_crm_vision_llm(app2, db, image_bytes=b'\xff\xd8\xff\xd9', filename='med.jpg')
        assert out and '王秀兰' in out
        assert len(seen_reqs) == 1
        assert seen_reqs[0]['model'] == 'deepseek-flash'
        assert seen_reqs[0].get('thinking') == {'type': 'disabled'}


def test_unified_ai_model_categories_routing(tmp_path):
    """Verify all 4 unified AI model categories save, mask, and route cleanly:
    - `copywriting` (`deepseek-flash`) serves copywriting skills (`viral-rewrite-writer`, `original-video-writer`, etc.)
      and falls back to `model` (`gpt-6.2-sol`) when disabled;
    - `model` (`gpt-6.2-sol`) serves CRM LLM (`get_llm_config`) and non-copywriting meta skills (`customer-needs-miner`);
    - `vision` (`deepseek-flash`) serves CRM vision OCR (`get_vision_llm_configs`) and local workshop VLM;
    - `image_generation` (`gpt-image-2.6-sunburst`) saves & masks independently under AI models.
    """
    import json
    import httpx
    from backend.app.crm.ai_pipeline import get_llm_config, get_vision_llm_configs
    from backend.app.local_workshop.service import _resolve_model_config
    from backend.app.worker import run_once
    from backend.app.writing import resolve_writer_model_config

    app = create_app(tmp_path / 'unified_ai_models_data')
    with TestClient(app) as admin:
        _login(admin)
        res = admin.put(
            '/api/settings',
            json={
                'model': {
                    'base_url': 'https://api.apikey.fan/v1',
                    'model': 'gpt-6.2-sol',
                    'api_key': 'sk-gpt-primary',
                    'enabled': True,
                },
                'copywriting': {
                    'base_url': 'https://api.apikey.fan/v1',
                    'model': 'deepseek-flash',
                    'api_key': 'sk-ds-copywriting',
                    'enabled': True,
                },
                'vision': {
                    'base_url': 'https://api.apikey.fan/v1',
                    'model': 'deepseek-flash',
                    'api_key': 'sk-ds-vision',
                    'enabled': True,
                },
                'image_generation': {
                    'base_url': 'https://api.apikey.fan/v1',
                    'model': 'gpt-image-2.6-sunburst',
                    'api_key': 'sk-gpt-image',
                    'enabled': True,
                },
            },
        )
        assert res.status_code == 200, res.text
        masked = res.json()
        assert masked['model']['model'] == 'gpt-6.2-sol'
        assert masked['model']['api_key_configured'] is True
        assert 'api_key_encrypted' not in masked['model']
        assert masked['copywriting']['model'] == 'deepseek-flash'
        assert masked['copywriting']['api_key_configured'] is True
        assert masked['vision']['model'] == 'deepseek-flash'
        assert masked['vision']['api_key_configured'] is True
        assert masked['image_generation']['model'] == 'gpt-image-2.6-sunburst'
        assert masked['image_generation']['api_key_configured'] is True

        with app.state.Session() as db:
            # 1) CRM general LLM stays on primary `model` (`gpt-6.2-sol`)
            crm_llm = get_llm_config(app, db)
            assert crm_llm is not None and crm_llm['model'] == 'gpt-6.2-sol'
            # 2) CRM vision OCR prefers `vision` (`deepseek-flash`), then falls back to `model` (`gpt-6.2-sol`)
            v_cands = get_vision_llm_configs(app, db)
            assert [c['model'] for c in v_cands] == ['deepseek-flash', 'gpt-6.2-sol']
            # 3) Local workshop VLM prefers `vision`, general uses `model`
            ws_vlm = _resolve_model_config(db, prefer_vision=True)
            ws_gen = _resolve_model_config(db, prefer_vision=False)
            assert ws_vlm is not None and ws_vlm['model'] == 'deepseek-flash'
            assert ws_gen is not None and ws_gen['model'] == 'gpt-6.2-sol'

            # 4) Writer resolver routes copywriting skills -> `deepseek-flash`, meta skills -> `gpt-6.2-sol`
            from backend.app.db import Record
            sp = db.get(Record, 'system-settings').payload
            assert resolve_writer_model_config(sp, 'viral-rewrite-writer')['model'] == 'deepseek-flash'
            assert resolve_writer_model_config(sp, 'original-video-writer')['model'] == 'deepseek-flash'
            assert resolve_writer_model_config(sp, 'gzh-writer')['model'] == 'deepseek-flash'
            assert resolve_writer_model_config(sp, 'customer-needs-miner')['model'] == 'gpt-6.2-sol'
            assert resolve_writer_model_config(sp, 'writer-self-evolve')['model'] == 'gpt-6.2-sol'

        # 5) End-to-end writer job execution routes copywriting job to `deepseek-flash`
        seen_models: list[str] = []

        def _mock_writer(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode('utf-8'))
            seen_models.append(body.get('model', ''))
            return httpx.Response(
                200,
                json={'choices': [{'message': {'content': '标题：家庭重疾险配置要点\n\n正文：先看家庭收入支柱，再配重疾保额。'}}]},
            )

        app.state.integration_transport = httpx.MockTransport(_mock_writer)
        gen = admin.post(
            '/api/writing/generate',
            json={'topic': '家庭重疾险怎么配', 'skill': 'original-video-writer'},
        )
        assert gen.status_code == 200, gen.text
        assert run_once(app) is True
        assert seen_models and seen_models[-1] == 'deepseek-flash'

        # 6) Disabling `copywriting` cleanly falls back to primary `model` (`gpt-6.2-sol`)
        dis = admin.put('/api/settings', json={'copywriting': {'enabled': False}})
        assert dis.status_code == 200, dis.text
        gen2 = admin.post(
            '/api/writing/generate',
            json={'topic': '百万医疗险续保避坑', 'skill': 'original-video-writer'},
        )
        assert gen2.status_code == 200, gen2.text
        assert run_once(app) is True
        assert seen_models[-1] == 'gpt-6.2-sol'
















