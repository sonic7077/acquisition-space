"""Tests for P0-P2 stability enhancements and full OSS object storage integration."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from urllib.parse import urlparse

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app.db import AgentCommand, ExecutorNode, Record, uid
from backend.app.main import create_app
from backend.app.security import password_hash
from backend.app.storage import ObjectStorageClient, OssConfig
from backend.app.worker import _post_writer_completion


def _make_in_memory_oss_transport():
    """Simulate a real Aliyun OSS / S3-compatible bucket over httpx.MockTransport."""
    store: dict[tuple[str, str], tuple[bytes, str]] = {}
    requests_log: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.headers.get('host') or request.url.host or ''
        path = request.url.path.lstrip('/')
        headers_low = {k.lower(): v for k, v in request.headers.items()}
        requests_log.append((request.method, str(request.url), headers_low))

        # Support both virtual-hosted (<bucket>.oss-cn-beijing.aliyuncs.com/<key>)
        # and path-style (minio.local/<bucket>/<key>)
        if host.startswith('acq-bucket.'):
            bucket = 'acq-bucket'
            key = path
        else:
            parts = path.split('/', 1)
            bucket = parts[0]
            key = parts[1] if len(parts) > 1 else ''

        # Verify request carries valid auth header or presigned query params
        q = request.url.params
        has_auth = (
            'authorization' in headers_low
            or 'Signature' in q
            or 'X-Amz-Signature' in q
        )
        if not has_auth:
            return httpx.Response(403, text='<Error><Code>AccessDenied</Code><Message>Missing signature</Message></Error>')

        copy_src = headers_low.get('x-oss-copy-source') or headers_low.get('x-amz-copy-source')
        if request.method == 'PUT' and copy_src:
            clean_src = copy_src.lstrip('/')
            src_bucket, src_key = clean_src.split('/', 1)
            item = store.get((src_bucket, src_key))
            if not item:
                return httpx.Response(404, text='<Error><Code>NoSuchKey</Code></Error>')
            store[(bucket, key)] = item
            etag = hashlib.md5(item[0]).hexdigest()
            return httpx.Response(200, headers={'ETag': f'"{etag}"'}, text='<CopyObjectResult/>')

        if request.method == 'PUT':
            body = request.read()
            ctype = headers_low.get('content-type') or 'application/octet-stream'
            store[(bucket, key)] = (body, ctype)
            etag = hashlib.md5(body).hexdigest()
            return httpx.Response(200, headers={'ETag': f'"{etag}"'})

        if request.method == 'HEAD':
            item = store.get((bucket, key))
            if not item:
                return httpx.Response(404)
            body, ctype = item
            etag = hashlib.md5(body).hexdigest()
            return httpx.Response(
                200,
                headers={
                    'Content-Length': str(len(body)),
                    'Content-Type': ctype,
                    'ETag': f'"{etag}"',
                },
            )

        if request.method == 'GET':
            item = store.get((bucket, key))
            if not item:
                return httpx.Response(404, text='<Error><Code>NoSuchKey</Code></Error>')
            body, ctype = item
            return httpx.Response(
                200,
                content=body,
                headers={'Content-Length': str(len(body)), 'Content-Type': ctype},
            )

        if request.method == 'DELETE':
            store.pop((bucket, key), None)
            return httpx.Response(204)

        return httpx.Response(405)

    return httpx.MockTransport(handler), store, requests_log


def test_aliyun_v1_and_s3_sigv4_signing_and_endpoint_normalization():
    transport, store, log = _make_in_memory_oss_transport()

    # Even if user pastes "<bucket>.oss-cn-beijing.aliyuncs.com", endpoint parser must strip duplicate bucket prefix
    ali_cfg = OssConfig(
        enabled=True,
        provider='auto',
        bucket='acq-bucket',
        endpoint='https://acq-bucket.oss-cn-beijing.aliyuncs.com',
        internal_endpoint='oss-cn-beijing-internal.aliyuncs.com',
        prefix='acq',
        access_key_id='LTAI_TEST_KEY',
        access_key_secret='SECRET_TEST_123456',
    )
    assert ali_cfg.resolved_provider == 'aliyun_oss'
    assert ali_cfg.resolved_region == 'cn-beijing'

    ali_client = ObjectStorageClient(ali_cfg, transport=transport)
    probe = ali_client.test_connection()
    assert probe['ok'] is True
    assert probe['provider'] == 'aliyun_oss'
    assert probe['api_endpoint_host'] == 'oss-cn-beijing-internal.aliyuncs.com'
    assert probe['presigned_host'] == 'acq-bucket.oss-cn-beijing.aliyuncs.com'
    # Probe object cleaned up
    assert len(store) == 0

    # Test S3 SigV4 (Tencent COS)
    cos_cfg = OssConfig(
        enabled=True,
        provider='auto',
        bucket='acq-bucket',
        endpoint='cos.ap-shanghai.myqcloud.com',
        prefix='acq',
        access_key_id='AKID_COS_TEST',
        access_key_secret='COS_SECRET_789',
    )
    assert cos_cfg.resolved_provider == 'tencent_cos'
    assert cos_cfg.resolved_region == 'ap-shanghai'
    cos_client = ObjectStorageClient(cos_cfg, transport=transport)
    cos_probe = cos_client.test_connection()
    assert cos_probe['ok'] is True
    assert cos_probe['provider'] == 'tencent_cos'
    presigned_cos = cos_client.presign_url('GET', 'acq/assets/demo.mp4', download_filename='测试视频.mp4', inline=False)
    assert 'X-Amz-Algorithm=AWS4-HMAC-SHA256' in presigned_cos
    assert 'X-Amz-Signature=' in presigned_cos
    assert 'response-content-disposition=' in presigned_cos


def test_full_oss_asset_lifecycle_migration_backup_and_agent_compat(tmp_path: Path):
    app = create_app(tmp_path / 'data')
    transport, store, _ = _make_in_memory_oss_transport()
    app.state.storage_transport = transport

    client = TestClient(app)
    login = client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert login.status_code == 200

    # 1. Create an IP + approved draft and upload a legacy LOCAL asset before enabling OSS
    ip = client.post('/api/ips', json={'name': '保险获客IP', 'positioning': '家庭保障'}).json()
    draft = client.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'original-video-writer',
        'title': '百万医疗险续保避坑',
        'body': '买医疗险先看保证续保条款，写进合同才算数。',
    }).json()
    approved = client.post(
        f"/api/drafts/{draft['id']}/approve",
        json={'version': draft['version'], 'confirm_warnings': True},
    )
    assert approved.status_code == 200

    mp4_bytes = b'\x00\x00\x00\x18ftypmp42' + b'legacy-local-video-payload'
    local_up = client.post(
        '/api/assets',
        data={'draft_id': draft['id'], 'draft_version': '1'},
        files={'file': ('legacy.mp4', mp4_bytes, 'video/mp4')},
    )
    assert local_up.status_code == 200, local_up.text
    legacy_asset_id = local_up.json()['id']
    assert (app.state.data_dir / 'assets' / legacy_asset_id).is_file()

    # 2. Configure & test OSS via Admin Settings API
    test_res = client.post('/api/settings/oss/test', json={
        'provider': 'aliyun_oss',
        'bucket': 'acq-bucket',
        'endpoint': 'oss-cn-beijing.aliyuncs.com',
        'internal_endpoint': 'oss-cn-beijing-internal.aliyuncs.com',
        'prefix': 'acq',
        'access_key_id': 'LTAI_ADMIN',
        'access_key_secret': 'SECRET_ADMIN_KEY',
    })
    assert test_res.status_code == 200, test_res.text
    assert test_res.json()['ok'] is True

    save_res = client.put('/api/settings', json={
        'oss': {
            'enabled': True,
            'provider': 'aliyun_oss',
            'bucket': 'acq-bucket',
            'endpoint': 'oss-cn-beijing.aliyuncs.com',
            'internal_endpoint': 'oss-cn-beijing-internal.aliyuncs.com',
            'prefix': 'acq',
            'access_key_id': 'LTAI_ADMIN',
            'access_key_secret': 'SECRET_ADMIN_KEY',
            'direct_upload': True,
        }
    })
    assert save_res.status_code == 200, save_res.text
    oss_masked = save_res.json()['oss']
    assert oss_masked['enabled'] is True
    assert oss_masked['access_key_secret_configured'] is True
    assert 'access_key_secret' not in oss_masked

    # 3. Upload a PNG cover while OSS is active -> stored directly in OSS, zero local file bloat, 302 presigned preview
    png_bytes = (
        b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
        b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0'
        b'\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82'
    )
    oss_up = client.post(
        '/api/assets',
        data={'draft_id': draft['id'], 'draft_version': '1', 'media_role': 'cover'},
        files={'file': ('oss-cover.png', png_bytes, 'image/png')},
    )
    assert oss_up.status_code == 200, oss_up.text
    oss_cover = oss_up.json()
    assert oss_cover['storage_backend'] == 'oss'
    assert oss_cover['object_key'] == f"acq/assets/{oss_cover['id']}"
    assert not (app.state.data_dir / 'assets' / oss_cover['id']).exists()
    assert ('acq-bucket', f"acq/assets/{oss_cover['id']}") in store

    prev_resp = client.get(f"/api/assets/{oss_cover['id']}/preview", follow_redirects=False)
    assert prev_resp.status_code == 302
    loc = prev_resp.headers['location']
    assert urlparse(loc).netloc == 'acq-bucket.oss-cn-beijing.aliyuncs.com'
    assert 'OSSAccessKeyId=LTAI_ADMIN' in loc

    # Dual-read check: legacy local asset still downloads via 200 FileResponse before migration!
    legacy_dl = client.get(f'/api/assets/{legacy_asset_id}/download', follow_redirects=False)
    assert legacy_dl.status_code == 200
    assert legacy_dl.content == mp4_bytes

    # 4. Browser direct upload flow (`POST /api/assets/upload-url` -> PUT to OSS -> `POST /api/assets/complete`)
    ticket = client.post('/api/assets/upload-url', json={
        'draft_id': draft['id'],
        'draft_version': 1,
        'media_role': 'cover2',
        'filename': 'direct-cover2.png',
        'bytes': len(png_bytes),
    })
    assert ticket.status_code == 200
    tdata = ticket.json()
    assert tdata['direct_upload_enabled'] is True
    with httpx.Client(transport=transport) as browser_oss:
        put_r = browser_oss.put(tdata['upload_url'], content=png_bytes, headers={'Content-Type': 'image/png'})
        assert put_r.status_code == 200
    comp = client.post('/api/assets/complete', json={
        'draft_id': draft['id'],
        'draft_version': 1,
        'asset_id': tdata['asset_id'],
        'media_role': 'cover2',
        'filename': 'direct-cover2.png',
        'bytes': len(png_bytes),
    })
    assert comp.status_code == 200, comp.text
    assert comp.json()['storage_backend'] == 'oss'

    # Schedule content options recognizes all 3 assets (local video + OSS cover + direct-uploaded OSS cover2)
    sched_opts = client.get('/api/schedules/content-options', params={'draft_id': draft['id']}).json()
    assert sched_opts['video'] == 'legacy.mp4'
    assert sched_opts['cover'] == 'direct-cover2.png' or sched_opts['cover2'] == 'direct-cover2.png'

    # 5. Executor agent download compatibility (legacy streaming vs new 302 redirect)
    node_token = 'tok_agent_secret_123'
    node_id = uid()
    action_id = 'act-oss-test-1'
    with app.state.Session() as db:
        db.add(ExecutorNode(
            id=node_id,
            name='测试执行端',
            node_scope='user_local',
            transport_mode='agent_pull',
            owner_user_id=login.json()['id'],
            secret_hash=hashlib.sha256(node_token.encode()).hexdigest(),
            status='online',
        ))
        db.add(AgentCommand(
            action_id=action_id,
            node_id=node_id,
            tool_name='vcat_create_draft',
            arguments_json={},
            media_refs_json=[{'asset_id': oss_cover['id']}],
            status='leased',
            expires_at='2099-01-01T00:00:00+00:00',
        ))
        db.commit()

    agent_headers = {'Authorization': f'Bearer {node_token}'}
    # Legacy agent (no X-Supports-Oss-Redirect header) -> receives 200 streamed bytes directly!
    legacy_agent_resp = client.get(
        f"/internal/agents/assets/{oss_cover['id']}",
        params={'action_id': action_id},
        headers=agent_headers,
        follow_redirects=False,
    )
    assert legacy_agent_resp.status_code == 200
    assert legacy_agent_resp.content == png_bytes

    # Modern agent (X-Supports-Oss-Redirect: 1) -> receives 302 presigned OSS URL!
    modern_agent_resp = client.get(
        f"/internal/agents/assets/{oss_cover['id']}",
        params={'action_id': action_id},
        headers={**agent_headers, 'X-Supports-Oss-Redirect': '1'},
        follow_redirects=False,
    )
    assert modern_agent_resp.status_code == 302
    assert 'acq-bucket.oss-cn-beijing.aliyuncs.com' in modern_agent_resp.headers['location']

    # 6. Historical local media migration (dry-run -> apply with local cleanup)
    scan_res = client.post('/api/settings/oss/migrate', json={'apply': False}).json()
    assert scan_res['pending_count'] == 1
    assert scan_res['already_oss_count'] >= 2

    mig_res = client.post('/api/settings/oss/migrate', json={'apply': True, 'cleanup_local': True}).json()
    assert mig_res['migrated_count'] == 1
    assert mig_res['cleaned_local_count'] == 1
    assert not (app.state.data_dir / 'assets' / legacy_asset_id).exists()

    # Now legacy video redirects via 302 to OSS seamlessly!
    migrated_dl = client.get(f'/api/assets/{legacy_asset_id}/download', follow_redirects=False)
    assert migrated_dl.status_code == 302
    assert f'acq/assets/{legacy_asset_id}' in migrated_dl.headers['location']

    # 7. Off-site SQLite database snapshot backup to OSS
    bak_res = client.post('/api/settings/oss/backup')
    assert bak_res.status_code == 200, bak_res.text
    bdata = bak_res.json()
    assert bdata['ok'] is True
    assert bdata['object_key'].startswith('acq/backups/db-backup-')
    assert ('acq-bucket', bdata['object_key']) in store


def test_drafts_summary_view_slims_payload_while_preserving_full_default(tmp_path: Path):
    app = create_app(tmp_path / 'data')
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    ip = client.post('/api/ips', json={'name': '测试IP', 'positioning': '测评'}).json()
    created = client.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'original-video-writer',
        'title': '审稿轻量化测试',
        'body': '这是一段超过二十个字的正文内容，用于检验列表摘要模式与完整详情模式的字段差异。',
        'reference': '对标逐字稿很长的内容' * 30,
    }).json()

    full_rows = client.get('/api/drafts').json()
    assert len(full_rows) == 1
    assert 'checks' in full_rows[0]
    assert 'reference' in full_rows[0]

    summary_rows = client.get('/api/drafts?view=summary').json()
    assert len(summary_rows) == 1
    s = summary_rows[0]
    assert s['id'] == created['id']
    assert s['title'] == '审稿轻量化测试'
    assert 'checks' not in s
    assert 'reference' not in s
    assert 'history' not in s


def test_writer_llm_retries_transient_connect_timeout_on_streaming_client(tmp_path: Path):
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise httpx.ConnectTimeout('TLS handshake timed out', request=request)
        return httpx.Response(
            200,
            json={'choices': [{'message': {'content': '{"title":"重试成功","body":"正文"}'}}]},
        )

    app = create_app(tmp_path / 'data')
    app.state.integration_transport = httpx.MockTransport(handler)
    job_id = uid()
    lease = '2099-01-01T00:00:00+00:00'
    with app.state.Session() as db:
        db.add(Record(id=job_id, kind='jobs', owner_id='u1', payload={'status': 'running', 'lease_until': lease}))
        db.commit()

    resp = _post_writer_completion(
        app,
        base_url='https://llm.example.com/v1',
        api_key='sk-test',
        model_name='gpt-test',
        request_body={'model': 'gpt-test', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': False},
        job_id=job_id,
        owner_id='u1',
        lease_until=lease,
        session_factory=app.state.Session,
    )
    assert attempts == 3
    assert resp.status_code == 200
    assert '重试成功' in resp.text


def test_run_py_copytruncate_log_rotation(tmp_path: Path):
    spec = importlib.util.spec_from_file_location(
        'acq_run_script',
        Path(__file__).resolve().parents[2] / 'scripts' / 'run.py',
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    log_file = tmp_path / 'server.log'
    log_file.write_bytes(b'A' * 1024 + b'\nTAIL_LINE\n')
    rotated = mod.rotate_log_copytruncate(log_file, max_bytes=512, backups=3)
    assert rotated is True
    assert log_file.stat().st_size == 0
    assert (tmp_path / 'server.log.1').is_file()
    assert (tmp_path / 'server.log.1').read_bytes().endswith(b'TAIL_LINE\n')
