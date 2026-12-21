"""Tests for the 4 concurrency & 10-user scaling upgrades:
1. Pure I/O concurrency pools (cloud video=5 max 8, integrations=3, writers=6)
2. Cross-process + cross-thread global `whisper.lock`
3. BoundedSemaphore(4) limiting `draft_media_ai` card/cover/wechat jobs
4. Per-lane `queue_position` & `queue_ahead` in `/api/assets/pixel`
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time

import pytest


def test_concurrency_defaults_and_env_overrides(monkeypatch):
    from backend.app import draft_media_ai, pixel_media, worker

    monkeypatch.delenv('ACQUISITION_CLOUD_VIDEO_CONCURRENCY', raising=False)
    monkeypatch.delenv('ACQUISITION_WRITER_CONCURRENCY', raising=False)
    monkeypatch.delenv('ACQUISITION_INTEGRATION_CONCURRENCY', raising=False)

    assert pixel_media.DEFAULT_CLOUD_VIDEO_CONCURRENCY == 5
    assert pixel_media.MAX_CLOUD_VIDEO_CONCURRENCY == 8
    assert pixel_media.cloud_video_concurrency() == 5
    assert len(pixel_media.lane_slots('cloud')) == 5
    assert pixel_media.lane_slots('local') == ('local',)

    monkeypatch.setenv('ACQUISITION_CLOUD_VIDEO_CONCURRENCY', '8')
    assert pixel_media.cloud_video_concurrency() == 8
    monkeypatch.setenv('ACQUISITION_CLOUD_VIDEO_CONCURRENCY', '99')
    assert pixel_media.cloud_video_concurrency() == 8

    assert worker.DEFAULT_WRITER_CONCURRENCY == 6
    assert worker._writer_concurrency() == 6
    assert worker.DEFAULT_INTEGRATION_CONCURRENCY == 3
    assert worker._integration_concurrency() == 3

    monkeypatch.setenv('ACQUISITION_INTEGRATION_CONCURRENCY', '5')
    assert worker._integration_concurrency() == 5
    monkeypatch.setenv('ACQUISITION_INTEGRATION_CONCURRENCY', '99')
    assert worker._integration_concurrency() == 6

    assert draft_media_ai.DEFAULT_MEDIA_AI_CONCURRENCY == 4
    assert isinstance(draft_media_ai.MEDIA_AI_SEMAPHORE, threading.BoundedSemaphore)


def test_integrations_workers_run_concurrently_without_duplicate_claims(tmp_path, monkeypatch):
    from backend.app import worker
    from backend.app.db import Record, User, now
    from backend.app.integrations import collection as collection_mod
    from backend.app.integrations.common import queue
    from backend.app.main import create_app

    app = create_app(data_dir=tmp_path)
    with app.state.Session() as db:
        admin = db.query(User).filter(User.role == 'admin').first()
        assert admin is not None
        ip = db.query(Record).filter(Record.kind == 'ips').first()
        if ip is None:
            from backend.app.db import uid
            ip = Record(id=uid(), kind='ips', owner_id=admin.id, payload={'name': '测试IP', 'status': 'active'})
            db.add(ip)
            db.flush()
        ids = [
            queue(db, admin.id, ip.id, 'collection', {'keyword': f'保险关键词-{i}'})['id']
            for i in range(3)
        ]
        db.commit()

    barrier = threading.Barrier(3, timeout=5.0)
    seen_ids: list[str] = []
    seen_lock = threading.Lock()
    in_flight = 0
    peak_in_flight = 0
    errors: list[Exception] = []

    def fake_run_collection(app_arg, key, *, claimed=None):
        nonlocal in_flight, peak_in_flight
        assert claimed is not None and claimed['id'] == key
        with seen_lock:
            seen_ids.append(key)
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
        try:
            # All 3 threads must reach the barrier simultaneously to prove true concurrency!
            barrier.wait()
            with app_arg.state.Session() as db:
                row = db.get(Record, key)
                row.payload = {**row.payload, 'status': 'completed', 'finished_at': now()}
                db.commit()
        except Exception as exc:
            errors.append(exc)
            raise
        finally:
            with seen_lock:
                in_flight -= 1

    monkeypatch.setattr(collection_mod, 'run_collection_job', fake_run_collection)

    results = [False, False, False]

    def run_slot(idx: int):
        results[idx] = worker.run_next_integration(app)

    threads = [threading.Thread(target=run_slot, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert results == [True, True, True]
    assert peak_in_flight == 3
    assert sorted(seen_ids) == sorted(ids)
    # Queue is now empty
    assert worker.run_next_integration(app) is False


def test_whisper_lock_serializes_across_processes_and_threads(tmp_path):
    from scripts.whisper_lock import WhisperLockTimeout, acquire_whisper_lock

    lock_path = tmp_path / 'whisper.lock'
    ready_file = tmp_path / 'child.ready'
    result_file = tmp_path / 'child.json'

    child_code = (
        "import json, pathlib, sys, time\n"
        "from scripts.whisper_lock import acquire_whisper_lock\n"
        f"lock_path = pathlib.Path({str(lock_path)!r})\n"
        f"ready = pathlib.Path({str(ready_file)!r})\n"
        f"out = pathlib.Path({str(result_file)!r})\n"
        "with acquire_whisper_lock(lock_path=lock_path, timeout=5.0):\n"
        "    t0 = time.time()\n"
        "    ready.write_text('1')\n"
        "    time.sleep(0.35)\n"
        "    t1 = time.time()\n"
        "out.write_text(json.dumps({'start': t0, 'end': t1}))\n"
    )
    proc = subprocess.Popen([sys.executable, '-c', child_code])
    try:
        deadline = time.monotonic() + 5.0
        while not ready_file.exists():
            assert time.monotonic() < deadline, 'child did not acquire whisper.lock in time'
            time.sleep(0.02)

        # Short timeout must fail while child holds the cross-process flock
        with pytest.raises(WhisperLockTimeout):
            with acquire_whisper_lock(lock_path=lock_path, timeout=0.06):
                pass

        # Blocking acquire with sufficient timeout must wait until child releases
        waited = []
        with acquire_whisper_lock(lock_path=lock_path, timeout=5.0, on_wait=lambda: waited.append(True)):
            parent_start = time.time()
        assert proc.wait(timeout=5.0) == 0
        child_times = json.loads(result_file.read_text())
        assert waited, 'on_wait callback should have fired while waiting on cross-process lock'
        assert parent_start >= child_times['end'] - 0.02
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_transcribe_locally_respects_whisper_lock_and_releases_local_asr(tmp_path):
    from backend.app.integrations import transcript

    lock_path = tmp_path / 'whisper.lock'
    ready_file = tmp_path / 'hold.ready'
    child_code = (
        "import pathlib, time\n"
        "from scripts.whisper_lock import acquire_whisper_lock\n"
        f"with acquire_whisper_lock(lock_path=pathlib.Path({str(lock_path)!r}), timeout=5.0):\n"
        f"    pathlib.Path({str(ready_file)!r}).write_text('1')\n"
        "    time.sleep(0.8)\n"
    )
    proc = subprocess.Popen([sys.executable, '-c', child_code])
    try:
        deadline = time.monotonic() + 5.0
        while not ready_file.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)

        audio = tmp_path / 'sample.wav'
        audio.write_bytes(b'RIFF')
        with pytest.raises(transcript.RetryableTranscriptError):
            transcript.transcribe_locally(
                ('faster-whisper', 'base'),
                audio,
                tmp_path,
                lambda _: None,
                lock_dir=tmp_path,
                lock_timeout=0.1,
            )
        # LOCAL_ASR must be cleanly released after WhisperLockTimeout
        assert transcript.LOCAL_ASR.acquire(blocking=False)
        transcript.LOCAL_ASR.release()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_draft_media_ai_bounds_concurrency_to_four(tmp_path):
    from backend.app import draft_media_ai
    from backend.app.db import Record, uid
    from backend.app.main import create_app

    app = create_app(data_dir=tmp_path)
    job_ids = []
    with app.state.Session() as db:
        for i in range(8):
            jid = uid()
            db.add(Record(id=jid, kind=draft_media_ai.SOCIAL_CARD_JOB_KIND, payload={'status': 'queued', 'stage': 'init'}))
            job_ids.append(jid)
        db.commit()

    lock = threading.Lock()
    in_flight = 0
    peak = 0
    queued_stage_seen = False

    def worker_fn(jid: str):
        nonlocal in_flight, peak
        with draft_media_ai._media_ai_slot(app, jid):
            with lock:
                in_flight += 1
                peak = max(peak, in_flight)
            time.sleep(0.15)
            with lock:
                in_flight -= 1

    threads = [threading.Thread(target=worker_fn, args=(jid,)) for jid in job_ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    with app.state.Session() as db:
        for jid in job_ids:
            row = db.get(Record, jid)
            if row and '排队' in str((row.payload or {}).get('stage') or ''):
                queued_stage_seen = True

    assert peak == 4
    assert queued_stage_seen
    # Verify all 4 slots were cleanly released back to the BoundedSemaphore
    acquired = 0
    try:
        while draft_media_ai.MEDIA_AI_SEMAPHORE.acquire(blocking=False):
            acquired += 1
        assert acquired == 4
    finally:
        for _ in range(acquired):
            draft_media_ai.MEDIA_AI_SEMAPHORE.release()


def test_pixel_media_queue_position_per_lane(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.app import pixel_media
    from backend.app.db import Record, User, uid
    from backend.app.main import create_app

    monkeypatch.delenv('ACQUISITION_CLOUD_VIDEO_CONCURRENCY', raising=False)
    app = create_app(data_dir=tmp_path)

    with app.state.Session() as db:
        admin = db.query(User).filter(User.role == 'admin').first()
        assert admin is not None
        ip = db.query(Record).filter(Record.kind == 'ips').first()
        if ip is None:
            ip = Record(id=uid(), kind='ips', owner_id=admin.id, payload={'name': '测试IP', 'status': 'active'})
            db.add(ip)
            db.flush()

        def make_draft_and_job(title: str, *, scheme: str, status: str, created_at: str) -> str:
            draft_id = uid()
            db.add(Record(
                id=draft_id,
                kind='drafts',
                ip_id=ip.id,
                owner_id=admin.id,
                payload={
                    'title': title,
                    'body': '测试口播正文内容，用于校验视频队列排队位次展示。',
                    'skill': 'original-video-writer',
                    'version': 1,
                    'approved_version': 1,
                    'status': 'approved',
                    'fact_status': 'verified',
                },
            ))
            db.add(Record(
                id=uid(),
                kind=pixel_media.KIND,
                ip_id=ip.id,
                owner_id=admin.id,
                created_at=created_at,
                updated_at=created_at,
                payload={
                    'draft_id': draft_id,
                    'version': 1,
                    'requested_by': admin.id,
                    'status': status,
                    'progress': 50 if status != 'queued' else 0,
                    'scheme': scheme,
                    'variant': 'arcade' if scheme == 'pixel' else ('board' if scheme == 'lanshu' else 'agent'),
                    'voice': 'male',
                },
            ))
            return draft_id

        # Local lane: 1 rendering + 3 queued (pixel & lanshu share local lane, capacity=1)
        d_local_run = make_draft_and_job('本地执行中', scheme='lanshu', status='rendering', created_at='2026-12-21T01:00:00+00:00')
        d_local_q1 = make_draft_and_job('本地排队1', scheme='pixel', status='queued', created_at='2026-12-21T01:01:00+00:00')
        d_local_q2 = make_draft_and_job('本地排队2', scheme='lanshu', status='queued', created_at='2026-12-21T01:02:00+00:00')
        d_local_q3 = make_draft_and_job('本地排队3', scheme='pixel', status='queued', created_at='2026-12-21T01:03:00+00:00')

        # Cloud lane: 0 running + 2 queued (capacity=5 -> both have queue_ahead=0, independent of local lane!)
        d_cloud_q1 = make_draft_and_job('云端排队1', scheme='framevideo', status='queued', created_at='2026-12-21T01:04:00+00:00')
        d_cloud_q2 = make_draft_and_job('云端排队2', scheme='framevideo', status='queued', created_at='2026-12-21T01:05:00+00:00')
        db.commit()

    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200

        j_run = client.get('/api/assets/pixel', params={'draft_id': d_local_run, 'version': 1}).raise_for_status().json()['job']
        assert j_run['status'] == 'rendering'
        assert 'queue_position' not in j_run

        j_lq1 = client.get('/api/assets/pixel', params={'draft_id': d_local_q1, 'version': 1}).raise_for_status().json()['job']
        assert j_lq1['queue_lane'] == 'local'
        assert j_lq1['queue_position'] == 1
        assert j_lq1['queue_ahead'] == 1
        assert j_lq1['queue_running'] == 1
        assert j_lq1['queue_capacity'] == 1
        assert j_lq1['queue_total'] == 3

        j_lq3 = client.get('/api/assets/pixel', params={'draft_id': d_local_q3, 'version': 1}).raise_for_status().json()['job']
        assert j_lq3['queue_position'] == 3
        assert j_lq3['queue_ahead'] == 3

        j_cq1 = client.get('/api/assets/pixel', params={'draft_id': d_cloud_q1, 'version': 1}).raise_for_status().json()['job']
        assert j_cq1['queue_lane'] == 'cloud'
        assert j_cq1['queue_position'] == 1
        assert j_cq1['queue_ahead'] == 0
        assert j_cq1['queue_running'] == 0
        assert j_cq1['queue_capacity'] == 5

        j_cq2 = client.get('/api/assets/pixel', params={'draft_id': d_cloud_q2, 'version': 1}).raise_for_status().json()['job']
        assert j_cq2['queue_position'] == 2
        assert j_cq2['queue_ahead'] == 0

        # Now saturate all 5 cloud slots -> d_cloud_q2 becomes queue_ahead == 2
        with app.state.Session() as db:
            admin = db.query(User).filter(User.role == 'admin').first()
            ip = db.query(Record).filter(Record.kind == 'ips').first()
            for idx in range(5):
                db.add(Record(
                    id=uid(),
                    kind=pixel_media.KIND,
                    ip_id=ip.id,
                    owner_id=admin.id,
                    created_at=f'2026-12-21T00:5{idx}:00+00:00',
                    updated_at=f'2026-12-21T00:5{idx}:00+00:00',
                    payload={
                        'draft_id': uid(),
                        'version': 1,
                        'requested_by': admin.id,
                        'status': 'presenting',
                        'progress': 45,
                        'scheme': 'framevideo',
                        'variant': 'agent',
                        'voice': 'male',
                    },
                ))
            db.commit()

        j_cq2_full = client.get('/api/assets/pixel', params={'draft_id': d_cloud_q2, 'version': 1}).raise_for_status().json()['job']
        assert j_cq2_full['queue_position'] == 2
        assert j_cq2_full['queue_ahead'] == 2
        assert j_cq2_full['queue_running'] == 5
        assert j_cq2_full['queue_capacity'] == 5
