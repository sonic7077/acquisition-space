"""Tests for long-video transcript stability/fallback, <=4 source hashtag carry-over, and kepu-caption-formula."""
from __future__ import annotations

import io
import json
import time
import wave

import httpx
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.integrations import kepu_caption, transcript, transcript_network, video_covers, writing_skills
from backend.app.main import create_app
from backend.app.manage import reset_password
from backend.app.worker import run_next_writer_job


def _make_wav_bytes(seconds: float = 0.2, rate: int = 16_000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b'\x00\x00' * int(seconds * rate))
    return buf.getvalue()


def _setup_client(tmp_path):
    app = create_app(tmp_path)
    reset_password(app, 'admin', 'Admin-123456!')
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'Admin-123456!'}).status_code == 200
    assert client.put('/api/settings', json={
        'collection': {'enabled': True, 'api_key': 'tikhub-key', 'daily_budget': 20},
        'transcription': {'base_url': 'https://asr.example/v1', 'model': 'whisper-1', 'api_key': 'asr-key'},
        'model': {'enabled': True, 'base_url': 'https://llm.example/v1', 'model': 'gpt-test', 'api_key': 'llm-key'},
    }).status_code == 200
    team = client.post('/api/teams', json={'name': '测试团队'}).json()
    ip = client.post('/api/ips', json={'name': '科普IP', 'team_id': team['id']}).json()
    return app, client, ip


def test_douyin_urls_prefers_smallest_data_size_and_response_media_retries_fallback():
    data = {
        'aweme_detail': {
            'video': {
                'play_addr': {'url_list': ['https://v26.douyinvod.com/orig-180mb.mp4']},
                'bit_rate': [
                    {
                        'bit_rate': 1_500_000,
                        'play_addr': {'data_size': 160_000_000, 'url_list': ['https://v26.douyinvod.com/hd-160mb.mp4']},
                    },
                    {
                        'bit_rate': 450_000,
                        'play_addr': {'data_size': 38_000_000, 'url_list': ['https://v26.douyinvod.com/sd-38mb.mp4']},
                    },
                ],
            }
        }
    }
    ordered = list(transcript_network.douyin_urls(data))
    assert ordered[0] == 'https://v26.douyinvod.com/sd-38mb.mp4'

    # response_media retries fallback TikHub base when primary times out
    hosts_seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts_seen.append(request.url.host)
        if len(hosts_seen) == 1:
            raise httpx.ReadTimeout('primary timeout')
        return httpx.Response(200, json={'code': 200, 'data': data})

    identity = transcript.video_identity({'platform': '抖音', 'platform_id': '7687828792594116453'})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        urls = transcript.response_media(http, identity, 'token', base_url='https://api.tikhub.dev')
    assert len(hosts_seen) == 2
    assert urls[0] == 'https://v26.douyinvod.com/sd-38mb.mp4'

    # Retryable upstream HTTP 400 on Douyin web/fetch_one_video automatically falls back to app/v3/fetch_one_video
    paths_seen = []

    def handler_400(request: httpx.Request) -> httpx.Response:
        paths_seen.append(request.url.path)
        if request.url.path == transcript.DOUYIN_DETAIL:
            return httpx.Response(
                400,
                json={'detail': {'code': 400, 'message': "Request failed. Please retry. You won't be charged."}},
            )
        assert request.url.path == transcript.DOUYIN_DETAIL_APP
        return httpx.Response(200, json={'code': 200, 'data': data})

    with httpx.Client(transport=httpx.MockTransport(handler_400)) as http:
        urls2 = transcript.response_media(http, identity, 'token', base_url='https://api.tikhub.dev')
    assert paths_seen == [transcript.DOUYIN_DETAIL, transcript.DOUYIN_DETAIL_APP]
    assert urls2[0] == 'https://v26.douyinvod.com/sd-38mb.mp4'


def test_oversize_long_video_falls_back_to_ffmpeg_direct_audio_stream(tmp_path, monkeypatch):
    """When all CDN variants exceed 120MB raw video cap, read_platform_audio falls back to direct audio-only FFmpeg streaming."""
    stream_calls = []

    def fake_stream(url, target, platform, progress=None):
        stream_calls.append((url, platform))
        target.write_bytes(_make_wav_bytes(0.5))
        return target

    monkeypatch.setattr(transcript, '_is_mock_http_client', lambda _http: False)
    monkeypatch.setattr(transcript, 'ffmpeg_executable', lambda: '/usr/bin/ffmpeg')
    monkeypatch.setattr(transcript, 'stream_platform_audio', fake_stream)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={'Content-Type': 'video/mp4', 'Content-Length': '210000000'})

    media_path = tmp_path / 'orig.media'
    wav_path = tmp_path / 'audio.wav'
    stages = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        out = transcript.read_platform_audio(
            http,
            ['https://v5-dy-ov-experiment.zjcdn.com/long-8m44s.mp4'],
            media_path,
            wav_path,
            lambda p, s: stages.append((p, s)),
            platform='抖音',
        )
    assert out == wav_path
    assert wav_path.is_file()
    assert stream_calls == [('https://v5-dy-ov-experiment.zjcdn.com/long-8m44s.mp4', '抖音')]
    assert any('直连音轨流式提取' in s for _, s in stages)


def test_stream_platform_audio_includes_httpproxy_protocol_whitelist(tmp_path, monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured['cmd'] = cmd
        captured['env'] = kwargs.get('env') or {}
        Path(cmd[-1]).write_bytes(_make_wav_bytes(0.5))

    from pathlib import Path
    monkeypatch.setattr(transcript, 'ffmpeg_executable', lambda: '/usr/bin/ffmpeg')
    monkeypatch.setattr(transcript.subprocess, 'run', fake_run)
    wav_path = tmp_path / 'stream.wav'
    out = transcript.stream_platform_audio(
        'https://v5-dy-ov-experiment.zjcdn.com/long.mp4',
        wav_path,
        '抖音',
    )
    assert out == wav_path
    wl_idx = captured['cmd'].index('-protocol_whitelist')
    protocols = set(captured['cmd'][wl_idx + 1].split(','))
    assert {'http', 'https', 'httpproxy', 'tls', 'tcp'}.issubset(protocols)


def test_manual_transcript_paste_srt_and_upload_unlocks_material(tmp_path, monkeypatch):
    app, client, ip = _setup_client(tmp_path)
    monkeypatch.setattr(transcript, 'local_whisper', lambda: ('faster-whisper', 'base'))
    monkeypatch.setattr(transcript, 'transcribe_locally', lambda *a, **kw: '上传本地音频自动转写的完整口播逐字稿。')

    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '50岁以上父母保险攻略 #保险科普 #父母保险 #百万医疗 #带病投保 #创作者中心',
        'platform': '抖音',
        'platform_id': '7687828792594116453',
        'source': 'https://www.douyin.com/video/7687828792594116453',
        'duration': 524,
    }).json()

    # 1. Paste SRT subtitle -> strips timestamps & saves completed transcript
    srt_text = '1\n00:00:00,000 --> 00:00:03,000\n五十岁父母买保险先看医保。\n\n2\n00:00:03,100 --> 00:00:07,000\n第二顺位看医疗险和防癌医疗险。\n'
    res = client.post(f'/api/materials/{mat["id"]}/transcript/manual', json={'text': srt_text})
    assert res.status_code == 200, res.text
    assert res.json()['status'] == 'completed'
    assert '-->' not in res.json()['text']
    assert '五十岁父母买保险先看医保。' in res.json()['text']

    mats = client.get('/api/records/materials').json()
    target_mat = next(m for m in mats if m['id'] == mat['id'])
    assert target_mat['transcript_status'] == 'completed'

    # 2. Upload local WAV file -> transcribes & overwrites saved transcript
    res2 = client.post(
        f'/api/materials/{mat["id"]}/transcript/manual',
        files={'file': ('long_audio.wav', _make_wav_bytes(0.3), 'audio/wav')},
    )
    assert res2.status_code == 200, res2.text
    assert res2.json()['text'] == '上传本地音频自动转写的完整口播逐字稿。'


def test_source_hashtags_loaded_and_strictly_capped_at_four_in_writer_pipeline(tmp_path):
    app, client, ip = _setup_client(tmp_path)

    # 5 tags in source including 1 noise tag (#创作者中心): should keep the 4 domain tags
    src_tags = kepu_caption.extract_source_hashtags(
        '给父母买保险攻略 #创作者中心 #父母保险 #百万医疗 #带病投保 #老人保险 #保险科普',
        max_count=4,
    )
    assert src_tags == ['父母保险', '百万医疗', '带病投保', '老人保险']
    assert len(src_tags) == 4

    # Reconciling model output that tried to emit 6 tags must keep all 3 source tags + at most 1 model tag = 4 total
    reconciled_copy, reconciled_tags = kepu_caption.reconcile_hashtags(
        '父母保险怎么配？一口气讲清楚。先看医保再配医疗险。#重疾险 #家庭保障 #上热门 #理赔 #社保',
        ['重疾险', '家庭保障', '上热门', '理赔', '社保'],
        source_hashtags=['保险科普', '父母保险', '百万医疗'],
        max_count=4,
    )
    assert reconciled_tags == ['保险科普', '父母保险', '百万医疗', '重疾险']
    assert len(reconciled_tags) == 4
    assert reconciled_copy.count('#') == 4
    assert '#保险科普 #父母保险 #百万医疗 #重疾险' in reconciled_copy

    # End-to-end material writing -> worker job enforces source hashtags (<= 4) & kepu prompt
    mat = client.post('/api/records/materials', json={
        'ip_id': None,
        'title': '教您用3700元配齐父母保险 #保险科普 #父母保险 #老人保险 #带病投保 #百万医疗',
        'body': '父母保险配置方案说明',
        'platform': '抖音',
        'platform_id': '7687828792594119999',
        'source': 'https://www.douyin.com/video/7687828792594119999',
        'duration': 188,
    }).json()

    ctx_resp = client.post(f'/api/materials/{mat["id"]}/writing/context', json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': '五十岁以上给父母买保险，先把居民医保交上，再看百万医疗险和意外险。',
        'request_id': 'req-ctx-1',
    })
    assert ctx_resp.status_code == 200, ctx_resp.text
    ctx_data = ctx_resp.json()
    assert ctx_data['source_hashtags'] == ['保险科普', '父母保险', '老人保险', '带病投保']
    assert 'kepu-caption-formula' in ctx_data['prompt']
    assert '严禁超过 4 项 # 内容' in ctx_data['prompt']
    assert '林见鹿' not in ctx_data['prompt']
    assert '/Users/linwentao' not in ctx_data['prompt']

    def fake_llm(request: httpx.Request) -> httpx.Response:
        out_json = {
            'title': '父母保险怎么配？先看这三类',
            'cover': '父母保险｜50岁后先买哪3类？',
            'body': '五十岁以上给爸妈配保障，先别急着看产品，先把城乡居民医保和商业医疗险的分工弄明白。',
            'publish_copy': '父母保险怎么配？一口气讲清楚。同样预算，为什么有人花冤枉钱？保什么不保什么，合同里早写明白了。#保险科普 #多余标签A #多余标签B #多余标签C #多余标签D',
            'tags': ['多余标签A', '多余标签B', '多余标签C', '多余标签D', '多余标签E'],
            'comment_insights': '',
            'fact_check': '',
            'extras': '',
        }
        sse = f"data: {json.dumps({'choices': [{'delta': {'content': json.dumps(out_json, ensure_ascii=False)}}]})}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, headers={'Content-Type': 'text/event-stream'}, content=sse.encode('utf-8'))

    app.state.integration_transport = httpx.MockTransport(fake_llm)
    sub = client.post(f'/api/materials/{mat["id"]}/writing', json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': '五十岁以上给父母买保险，先把居民医保交上，再看百万医疗险和意外险。',
        'request_id': 'req-run-1',
    })
    assert sub.status_code == 200, sub.text
    assert run_next_writer_job(app) is True

    job = client.get(f'/api/jobs/{sub.json()["id"]}').json()
    assert job['status'] == 'completed', job
    draft = client.get(f'/api/drafts/{job["draft_id"]}').json()
    assert draft['tags'] == ['保险科普', '父母保险', '老人保险', '带病投保']
    assert draft['publish_copy'].count('#') == 4
    assert '#保险科普 #父母保险 #老人保险 #带病投保' in draft['publish_copy']
    assert draft['cover'] == '父母保险｜50岁后先买哪3类？'


def test_kepu_cover_prompt_splits_top_concept_and_bottom_question():
    top, bottom = kepu_caption.split_kepu_cover_texts(
        '重疾险｜同样确诊，凭啥他赔50万？',
        reference_title='重疾险到底是什么',
        body='同样确诊癌症，合同约定不同。',
    )
    assert top == '重疾险'
    assert bottom == '同样确诊，凭啥他赔50万？'

    top2, bottom2 = kepu_caption.split_kepu_cover_texts(
        '50岁以上的父母，百万医疗险怎么买才对？',
        reference_title='50岁父母保险攻略',
        body='先把医保交上，再看医疗险和意外险。',
        publish_copy='百万医疗险怎么给父母买？一口气讲清楚。同样住院花10万，为什么有人能报有人被拒？#百万医疗险',
    )
    assert top2 == '百万医疗险'
    assert '？' in bottom2 and len(bottom2) <= 16

    prompt = video_covers.cover_prompt(
        '竖向 3:4',
        '父母保险｜50岁后先买哪3类？',
        '这里是真实口播稿正文内容',
        media_type='video',
        ratio_key='portrait',
        scheme='pixel',
        variant='arcade',
        publish_copy='父母保险怎么配？一口气讲清楚。同样花钱，为什么顺序反了白花冤枉钱？#父母保险',
    )
    assert '顶部超大主标题（必须原样排印）：父母保险' in prompt
    assert '底部副标题问句（必须原样排印）：50岁后先买哪3类？' in prompt
    assert '这里是真实口播稿正文内容' in prompt

    # Normal draft title (no manual ｜ split) must be rendered verbatim without being overridden by body/publish_copy
    title_only_prompt = video_covers.cover_prompt(
        '竖向 3:4',
        '年金大单能从短视频开始吗',
        '先讲清临时用钱怎么办，再看长期现金流和条款约定。',
        media_type='video',
        ratio_key='portrait',
        scheme='flat',
        variant='vector',
        publish_copy='不靠熟人介绍，年金大单能从一条短视频开始吗？#年金险',
    )
    assert '封面主标题（必须完整逐字原样排印，严禁改写或替换）：年金大单能从短视频开始吗' in title_only_prompt
    assert '严禁在底部另起第二套长标题' in title_only_prompt
    assert '顶部超大核心概念词' not in title_only_prompt

    meta = writing_skills.writing_skills_meta()
    assert meta['kepu_caption_skill']['installed'] is True
    assert meta['kepu_caption_skill']['max_hashtags'] == 4
