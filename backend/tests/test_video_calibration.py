"""Tests for iterative Video Calibration loop (video-as-attachment review + multi-round regeneration)."""
from __future__ import annotations

import json
from pathlib import Path
import wave

from fastapi.testclient import TestClient
import pytest

from backend.app.main import create_app


AUDIO_SETTINGS = {
    'enabled': True,
    'api_key': 'sk-minimax-cal-test',
    'group_id': 'grp-cal',
    'model': 'speech-2.8-hd',
}


def _write_dummy_wav(path: Path, seconds: float = 3.0, rate: int = 16000) -> None:
    frames = b'\x00\x00' * int(seconds * rate)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(frames)


def _setup_approved_short_draft(client: TestClient) -> dict:
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
    assert client.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': AUDIO_SETTINGS,
        'image_generation': {
            'enabled': True,
            'base_url': 'https://images.example/v1',
            'model': 'fixture-img',
            'api_key': 'sk-img-test',
        },
    }).is_success
    ip = client.post('/api/ips', json={
        'name': '校准测试顾问',
        'positioning': '家庭保障独立顾问',
        'audience': '30-50岁家庭支柱',
    }).raise_for_status().json()
    draft = client.post('/api/drafts', json={
        'title': '卖保险收入差在哪？四笔讲透',
        'body': '第一笔是基础保单佣金，第二笔是续期服务收入，第三笔是高客方案咨询，第四笔是长期复利口碑。',
        'skill': 'original-video-writer',
        'ip_id': ip['id'],
        'cover': '卖保险收入四笔账',
    }).raise_for_status().json()
    assert client.post(
        f"/api/drafts/{draft['id']}/approve",
        json={'version': draft['version'], 'note': 'ok'},
    ).is_success
    return draft


def test_parse_feedback_timestamps_handles_mixed_formats():
    from backend.app.video_director import parse_feedback_timestamps

    times = parse_feedback_timestamps(
        '00:15 处画面字太小，[01:12] 到 1分30秒 之间图表数字有误，第45秒切换太慢',
        duration=180.0,
        extra_times=[5.2],
    )
    assert times == [5.2, 15.0, 45.0, 72.0, 90.0]


def test_extract_calibration_frames_on_real_pyav_video(tmp_path):
    from PIL import Image
    from backend.app.video_director import extract_calibration_frames
    from scripts.pyav_media import encode_video_pyav

    mp4 = tmp_path / 'sample.mp4'
    colors = [(20, 40, 120), (40, 140, 80), (180, 90, 30)]
    frames_in = []
    for c in colors:
        img = Image.new('RGB', (320, 180), c)
        frames_in.extend([img] * 10)  # 3s at 10fps
    encode_video_pyav(frames_in, 320, 180, 10, mp4)

    sampled = extract_calibration_frames(mp4, duration=3.0, focus_times=[1.5], max_frames=4)
    assert len(sampled) >= 2
    assert any(fr['focused'] and abs(fr['time'] - 1.5) <= 0.1 for fr in sampled)
    assert all(fr['data_url'].startswith('data:image/jpeg;base64,') for fr in sampled)


def test_iterative_video_calibration_loop_reuses_audio_covers_and_preserves_versions(tmp_path, monkeypatch):
    from backend.app import pixel_media

    app = create_app(tmp_path / 'cal_data')
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'flat_runtime_ready', lambda: True)

    cover_calls: list[str] = []
    seen_payloads: list[dict] = []
    seen_source_videos: list[bool] = []
    seen_prev_plans: list[dict | None] = []

    def fake_covers(work, *args, **kwargs):
        cover_calls.append(work.name)
        for kind in ('portrait', 'landscape'):
            (work / pixel_media.OUTPUTS[kind][0]).write_bytes(b'png-cover-' + work.name.encode())

    monkeypatch.setattr(pixel_media, '_call_video_covers', fake_covers)

    def fake_generate(work, payload, stage, **_kwargs):
        seen_payloads.append(dict(payload))
        seen_source_videos.append((work / 'calibration_source.mp4').is_file())
        seen_prev_plans.append(pixel_media._load_calibration_previous_plan(work))
        if not (work / 'narration.wav').is_file():
            _write_dummy_wav(work / 'narration.wav', seconds=4.0)
            (work / 'captions.json').write_text(
                json.dumps([[0.0, 2.0, '第一笔基础佣金'], [2.0, 4.0, '第二笔续期收入']], ensure_ascii=False),
                encoding='utf-8',
            )
        round_no = int(payload.get('calibration_round') or 0)
        if round_no > 0:
            on_diag = getattr(pixel_media._JOB_CONTEXT, 'on_diagnosis', None)
            if on_diag:
                on_diag({
                    'round': round_no,
                    'summary': f'第{round_no}轮审片：修正时间点画面与口播同步',
                    'issues': [{'timecode': '00:02', 'type': '内容偏差', 'problem': '图表数字偏少', 'fix': '补齐四笔收入数字'}],
                    'global_adjustments': ['加快切换节奏'],
                    'segment_instructions': [],
                    'feedback': payload.get('calibration_feedback') or '',
                    'focus_times': [2.0],
                    'sampled_times': [0.5, 2.0, 3.5],
                    'frame_count': 3,
                    'vision_used': True,
                    'model': 'gpt-6.2-sol',
                    'source_video_attached': True,
                })
        (work / 'flat_plan.json').write_text(
            json.dumps({'title': payload['title'], 'acts': [{'from': 0.0, 'to': 4.0, 'stage': 'money_table', 'round': round_no}]}, ensure_ascii=False),
            encoding='utf-8',
        )
        (work / 'video.mp4').write_bytes(f'mp4-round-{round_no}'.encode())

    monkeypatch.setattr(pixel_media, 'generate', fake_generate)

    with TestClient(app) as client:
        draft = _setup_approved_short_draft(client)
        params = {'draft_id': draft['id'], 'version': draft['version']}

        # Round 0: Initial generation
        v1 = client.post('/api/assets/pixel', data={
            **params,
            'voice': 'male',
            'scheme': 'flat',
            'cover_ratios': 'portrait,landscape',
        }).raise_for_status().json()
        assert pixel_media.run_once(app)
        assert len(cover_calls) == 1

        st1 = client.get('/api/assets/pixel', params=params).raise_for_status().json()
        assert st1['job']['id'] == v1['id']
        assert st1['job']['status'] == 'ready'
        assert st1['job']['can_calibrate'] is True
        assert st1['job']['can_reuse_audio'] is True
        assert st1['job']['can_reuse_covers'] is True
        assert len(st1['versions']) == 1

        # Verify lightweight calibration checkpoints were preserved after clean_job_files
        v1_work = pixel_media.job_root(app, v1['id'])
        assert (v1_work / 'narration.wav').is_file()
        assert (v1_work / 'captions.json').is_file()
        assert (v1_work / 'flat_plan.json').is_file()

        # Round 1: Calibrate v1 -> v2 (reusing audio + covers)
        v2_resp = client.post(f"/api/assets/pixel/{v1['id']}/calibrate", json={
            'feedback': '[00:02] 处画面没有列出四笔收入，节奏偏慢请加快切换',
            'keep_audio': True,
            'keep_covers': True,
            'focus_times': [2.0],
        })
        assert v2_resp.status_code == 202, v2_resp.text
        v2 = v2_resp.json()
        assert v2['calibration_of'] == v1['id']
        assert v2['calibration_round'] == 1
        assert v2['reuse_audio'] is True
        assert v2['reused_covers'] is True
        # No duplicate credit reservation for pure visual calibration
        assert 'credits_op_id' not in v2

        assert pixel_media.run_once(app)
        # Cover API was NOT called a second time because covers were reused!
        assert len(cover_calls) == 1
        assert seen_source_videos[1] is True
        assert seen_prev_plans[1] is not None
        assert seen_prev_plans[1]['acts'][0]['round'] == 0
        assert seen_payloads[1]['calibration_round'] == 1

        st2 = client.get('/api/assets/pixel', params=params).raise_for_status().json()
        assert st2['job']['id'] == v2['id']
        assert st2['job']['status'] == 'ready'
        assert st2['job']['calibration_diagnosis']['summary'] == '第1轮审片：修正时间点画面与口播同步'
        assert len(st2['versions']) == 2
        assert [v['id'] for v in st2['versions']] == [v1['id'], v2['id']]
        # calibration_source.mp4 cleaned up after completion; v1 video still intact
        assert not (pixel_media.job_root(app, v2['id']) / 'calibration_source.mp4').exists()
        assert client.get(f"/api/assets/pixel/{v1['id']}/video").content == b'mp4-round-0'
        assert client.get(f"/api/assets/pixel/{v2['id']}/video").content == b'mp4-round-1'

        # Round 2: Calibrate v2 -> v3 (loop again!)
        v3_resp = client.post(f"/api/assets/pixel/{v2['id']}/calibrate", json={
            'feedback': '结尾总结卡片字体再醒目一些，把四笔钱汇总成一张表',
            'keep_audio': True,
            'keep_covers': True,
        })
        assert v3_resp.status_code == 202, v3_resp.text
        v3 = v3_resp.json()
        assert v3['calibration_round'] == 2
        assert len(v3['calibration_history']) == 2
        assert pixel_media.run_once(app)

        st3 = client.get('/api/assets/pixel', params=params).raise_for_status().json()
        assert len(st3['versions']) == 3
        assert st3['job']['calibration_round'] == 2

        # User can even compare and attach v2 (or v3) cleanly!
        att = client.post(f"/api/assets/pixel/{v2['id']}/attach", json={'covers': ['portrait']})
        assert att.is_success, att.text
        assert att.json()['status'] == 'attached'
        assert att.json()['can_calibrate'] is True

        # Customer correction recorded calibration rounds for admin visibility
        corrections = client.get('/api/ops/customer-corrections').raise_for_status().json()
        labels = [item.get('action_label') for item in (corrections.get('items') or [])]
        assert any('视频校准' in str(lbl or '') for lbl in labels)


def test_analyze_video_for_calibration_sends_multimodal_frames_to_vision_llm(tmp_path):
    import httpx
    from PIL import Image
    from backend.app.video_director import analyze_video_for_calibration
    from scripts.pyav_media import encode_video_pyav

    mp4 = tmp_path / 'prev.mp4'
    frames_in = [Image.new('RGB', (320, 180), (30, 60, 130))] * 20  # 2s at 10fps
    encode_video_pyav(frames_in, 320, 180, 10, mp4)

    captured_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        captured_requests.append(body)
        reply = json.dumps({
            'summary': '已核查00:01画面：需补齐四笔收入数字并加快中段切换',
            'issues': [{
                'timecode': '00:01',
                'type': '内容偏差',
                'problem': '只展示单栏数字，缺少四笔收入对比',
                'fix': '改为三栏资金桌展示基础佣金/续期/咨询/复利',
            }],
            'global_adjustments': ['中段每幕不超过8秒，强化数字上屏'],
            'segment_instructions': [{'from': 0.0, 'to': 2.0, 'action': '使用 money_table 展示四笔收入'}],
        }, ensure_ascii=False)
        return httpx.Response(200, json={'choices': [{'message': {'content': reply}}]})

    app = create_app(tmp_path / 'vision_cal')
    app.state.integration_transport = httpx.MockTransport(handler)
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
        assert client.put('/api/settings', json={
            'vision': {
                'enabled': True,
                'base_url': 'https://vision.example/v1',
                'model': 'gpt-6.2-sol',
                'api_key': 'sk-vis-test',
            },
        }).is_success

    diag = analyze_video_for_calibration(
        app,
        video_path=mp4,
        scheme='flat',
        variant='texture',
        title='卖保险收入差在哪？四笔讲透',
        body='第一笔基础佣金，第二笔续期收入，第三笔咨询费，第四笔长期复利。',
        captions=[[0.0, 1.0, '第一笔基础佣金'], [1.0, 2.0, '第二笔续期收入']],
        previous_plan={'acts': [{'from': 0.0, 'to': 2.0, 'stage': 'night_desk'}]},
        feedback='[00:01] 处缺少四笔收入数字，节奏太慢',
        duration=2.0,
        calibration_round=1,
    )
    assert diag['vision_used'] is True
    assert diag['source_video_attached'] is True
    assert diag['frame_count'] >= 2
    assert '四笔收入' in diag['summary']
    assert len(captured_requests) == 1
    user_content = captured_requests[0]['messages'][1]['content']
    assert isinstance(user_content, list)
    image_parts = [p for p in user_content if isinstance(p, dict) and p.get('type') == 'image_url']
    assert len(image_parts) == diag['frame_count']


def test_resolve_vision_candidates_prioritizes_multimodal_over_deepseek_flash(tmp_path):
    from backend.app.video_director import _resolve_vision_candidates

    app = create_app(tmp_path / 'vision_prio')
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
        assert client.put('/api/settings', json={
            'model': {
                'enabled': True,
                'base_url': 'https://api.apikey.fan/v1',
                'model': 'gpt-6.2-sol',
                'api_key': 'sk-gpt-test',
            },
            'vision': {
                'enabled': True,
                'base_url': 'https://api.apikey.fan/v1',
                'model': 'deepseek-flash',
                'api_key': 'sk-ds-test',
            },
        }).is_success
    cands = _resolve_vision_candidates(app)
    assert len(cands) == 2
    assert cands[0]['model'] == 'gpt-6.2-sol'
    assert cands[1]['model'] == 'deepseek-flash'


def test_calibration_vision_retries_transient_timeout_and_honest_warning_on_failure(tmp_path):
    import httpx
    from PIL import Image
    from backend.app.video_director import analyze_video_for_calibration
    from scripts.pyav_media import encode_video_pyav

    mp4 = tmp_path / 'retry.mp4'
    encode_video_pyav([Image.new('RGB', (320, 180), (40, 80, 120))] * 15, 320, 180, 10, mp4)

    attempts = {'count': 0}

    def retry_then_ok(request: httpx.Request) -> httpx.Response:
        attempts['count'] += 1
        if attempts['count'] == 1:
            raise httpx.ConnectTimeout('TLS handshake timeout')
        reply = json.dumps({
            'summary': '第2次重试连通视觉审片：开场静止过长',
            'issues': [{'timecode': '00:01', 'type': '进度节奏', 'problem': '开场静止', 'fix': '提前切镜'}],
            'global_adjustments': ['开场3秒内切入焦点'],
            'segment_instructions': [{'from': 0.0, 'to': 1.5, 'action': '聚焦第一章节'}],
        }, ensure_ascii=False)
        return httpx.Response(200, json={'choices': [{'message': {'content': reply}}]})

    app = create_app(tmp_path / 'vision_retry')
    app.state.integration_transport = httpx.MockTransport(retry_then_ok)
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
        assert client.put('/api/settings', json={
            'model': {
                'enabled': True,
                'base_url': 'https://vision.example/v1',
                'model': 'gpt-6.2-sol',
                'api_key': 'sk-vis-retry',
            },
        }).is_success

    diag_ok = analyze_video_for_calibration(
        app,
        video_path=mp4,
        scheme='markmap',
        variant='mindmap',
        title='测试',
        body='正文测试。',
        captions=[[0.0, 1.5, '正文测试。']],
        previous_plan={'shots': [], 'strokes': []},
        feedback='前面没有变化',
        duration=1.5,
    )
    assert attempts['count'] == 2
    assert diag_ok['vision_used'] is True
    assert diag_ok['audit_mode'] == 'vision'
    assert diag_ok['vision_warning'] == ''

    # Now verify total failure sets honest fallback_rules warning rather than pretending vision succeeded
    def always_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout('proxy stalled')

    app.state.integration_transport = httpx.MockTransport(always_timeout)
    diag_fail = analyze_video_for_calibration(
        app,
        video_path=mp4,
        scheme='markmap',
        variant='mindmap',
        title='测试',
        body='正文测试。',
        captions=[[0.0, 1.5, '正文测试。']],
        previous_plan={'shots': [], 'strokes': []},
        feedback='前面没有变化',
        duration=1.5,
    )
    assert diag_fail['vision_used'] is False
    assert diag_fail['audit_mode'] == 'fallback_rules'
    assert '未连通' in diag_fail['summary'] or '超时' in diag_fail['vision_warning']
    assert diag_fail['vision_warning']


def test_copy_previous_plan_preserves_both_storyboard_json_and_markmap_outline_md(tmp_path):
    from backend.app.pixel_media import _copy_previous_plan

    src = tmp_path / 'src'
    dst = tmp_path / 'dst'
    src.mkdir()
    dst.mkdir()
    (src / 'markmap_storyboard_plan.json').write_text('{"shots":[],"strokes":[]}', encoding='utf-8')
    (src / 'markmap_outline.md').write_text('# 主题\n## 第一章\n- 要点一\n## 第二章\n- 要点二\n', encoding='utf-8')
    _copy_previous_plan(src, dst)
    assert (dst / 'calibration_prev_plan.json').is_file()
    assert (dst / 'calibration_prev_plan.md').is_file()
    assert '第一章' in (dst / 'calibration_prev_plan.md').read_text(encoding='utf-8')


