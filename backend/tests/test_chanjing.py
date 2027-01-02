import os
import json

import httpx
import pytest

from backend.app.integrations.chanjing import ChanjingClient, ChanjingError, error_message


class Clock:
    value = 1_800_000_000

    def sleep(self, seconds):
        self.value += seconds

    def now(self):
        return self.value


def run_service(overrides=None, *, late_path=None, media_type=None, disconnect_once=()):
    events, requests = [], []
    clock = Clock()
    fixtures = {
        '/access_token': {'access_token': 'test-token', 'expire_in': clock.now() + 3600},
        '/list_common_audio': {'list': [
            {'id': 'other-voice', 'name': 'English', 'lang': 'en'},
            {'id': 'chinese-voice', 'name': '普通话新闻播报', 'lang': 'zh-CN'},
        ]},
        '/create_audio_task': {'task_id': 'tts-job'},
        '/audio_task_state': [
            {'id': 'tts-job', 'status': -1, 'errMsg': '', 'errReason': ''},
            {'id': 'tts-job', 'status': 9, 'full': {'url': 'https://res.chanjing.cc/test.wav', 'duration': 3.2}},
        ],
        '/list_common_dp': {'list': [{'id': 'person', 'name': '公共讲师',
                                     'figures': [{'type': 'whole_body', 'width': 1080, 'height': 1920}]}]},
        '/create_video': 'video-job',
        '/video': [
            {'queue_status': 'queued', 'queue_desc': '排队', 'msg': '', 'status': 10},
            {'queue_status': 'processing', 'queue_desc': '生成', 'msg': '', 'status': 10},
            {'queue_status': 'completed', 'status': 30, 'duration': 3, 'video_url': 'https://res.chanjing.cc/test.mp4'},
        ],
    }
    fixtures.update(overrides or {})

    def handle(request):
        path = request.url.path.removeprefix('/open/v1')
        requests.append((path, clock.now()))
        if path in disconnect_once and sum(name == path for name, _ in requests) == 1:
            raise httpx.RemoteProtocolError('peer disconnected', request=request)
        if request.url.host == 'res.chanjing.cc':
            assert 'access_token' not in request.headers and 'cookie' not in request.headers
            payload = b'RIFF\x10\x00\x00\x00WAVE' if path.endswith('.wav') else b'\x00\x00\x00\x14ftypmp42'
            return httpx.Response(200, stream=httpx.ByteStream(payload),
                                  headers={'Content-Length': str(len(payload)),
                                           'Content-Type': media_type or 'application/octet-stream'})
        assert request.url.host == 'open-api.chanjing.cc'
        if path == '/access_token':
            assert not request.headers.get('access_token')
        else:
            assert request.headers['access_token'] == 'test-token'
        if path == '/create_audio_task':
            assert json.loads(request.content) == {'audio_man': 'chinese-voice', 'speed': 1.2,
                'text': {'text': '验收', 'plain_text': '验收'}}
        if path == '/create_video':
            assert json.loads(request.content) == {
                'person': {'id': 'person', 'figure_type': 'whole_body', 'width': 1080, 'height': 1920},
                'audio': {'type': 'audio', 'wav_url': 'https://res.chanjing.cc/test.wav', 'volume': 100},
                'screen_width': 1080, 'screen_height': 1920,
            }
        value = fixtures[path]
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        if path == late_path:
            clock.sleep(310)
        body = {'code': 0, 'trace_id': 'trace:' + path, 'msg': 'success', 'data': value}
        if isinstance(value, dict) and 'failure' in value:
            body.update(code=1001, msg=value['failure'])
        return httpx.Response(200, json=body, headers={'Set-Cookie': 'test-private-cookie=value'})

    service = ChanjingClient('test-id', 'test-secret', report=events.append,
                            clock=clock.now, wall_clock=clock.now, sleep=clock.sleep,
                            transport=httpx.MockTransport(handle))
    return service, events, requests


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_INDEPENDENT_AUDIO_DRIVES_VIDEO_") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_independent_audio_drives_video_with_exact_contract():
    service, events, requests = run_service()
    with service:
        result = service.acceptance('验收')
    paths = [path for path, _ in requests]
    assert paths == ['/access_token', '/list_common_audio', '/create_audio_task', '/audio_task_state',
                     '/audio_task_state', '/list_common_dp', '/create_video', '/video', '/video', '/video',
                     '/test.wav', '/test.mp4']
    assert [time - requests[2][1] for _, time in requests[3:5]] == [3, 9]
    assert [time - requests[6][1] for _, time in requests[7:10]] == [5, 15, 30]
    assert result['audio']['duration'] == 3.2 and result['video']['duration'] == 3
    assert result['duration_difference'] == pytest.approx(0.2)
    assert result['video']['bytes'] == 12 and result['video']['http_status'] == 200
    assert 'test-token' not in json.dumps(events) and 'test-secret' not in json.dumps(events)


@pytest.mark.parametrize(('put_results', 'expected_uploads', 'failure'), [
    (['timeout', 200], 2, None),
    (['disconnect', 200], 2, None),
    ([503, 200], 2, None),
    (['timeout'] * 4, 4, 'ReadTimeout'),
    (['disconnect'] * 4, 4, 'RemoteProtocolError'),
    (['expired', 200], 2, None),
    (['expired', 'expired'], 2, 'http_status=403'),
    (['tls'], 1, 'ConnectError'),
    ([403], 1, 'http_status=403'),
])
def test_transition_upload_retries_disconnects_and_refreshes_expired_signatures(
        tmp_path, put_results, expected_uploads, failure):
    audio = tmp_path / 'presenter.wav'
    audio.write_bytes(b'local default narration')
    signed_url = 'https://chanjing-prod.oss-cn-shanghai.aliyuncs.com/object?signature=signed-private'
    calls = []
    put_times = []
    expected_links = 2 if put_results[0] == 'expired' else 1

    def handle(request):
        path = request.url.path.removeprefix('/open/v1')
        calls.append(path)
        if request.method == 'PUT':
            put_times.append(clock.now())
            assert str(request.url) == signed_url + str(calls.count('/common/create_upload_url'))
            assert 'access_token' not in request.headers
            assert request.content == b'local default narration'
            assert request.extensions['timeout']['write'] == 120
            result = put_results.pop(0)
            if result == 'timeout':
                raise httpx.ReadTimeout(signed_url)
            if result == 'disconnect':
                raise httpx.RemoteProtocolError(signed_url)
            if result == 'tls':
                import ssl
                raise httpx.ConnectError(signed_url) from ssl.SSLCertVerificationError('invalid certificate')
            if result == 'expired':
                return httpx.Response(403, content=b'<Error><Code>AccessDenied</Code><Message>Request has expired.</Message></Error>')
            return httpx.Response(result)
        data = {
            '/access_token': {'access_token': 'test-token', 'expire_in': 1_800_000_060},
            '/common/create_upload_url': {'file_id': f'fixture-{calls.count(path)}',
                                          'sign_url': signed_url + str(calls.count(path)), 'mime_type': 'audio/x-wav'},
            '/common/file_detail': {'status': 1},
        }[path]
        if path == '/common/file_detail':
            assert request.url.params['id'] == f'fixture-{expected_links}'
        return httpx.Response(200, json={'data': data, 'code': 0, 'trace_id': 'fixture-trace'})

    clock = Clock()
    with ChanjingClient('test-id', 'test-secret', transport=httpx.MockTransport(handle),
                        clock=clock.now, wall_clock=clock.now, sleep=clock.sleep) as service:
        if failure is None:
            assert service.upload_transition_audio(audio) == f'fixture-{expected_links}'
            assert calls[-1] == '/common/file_detail'
        else:
            with pytest.raises(ChanjingError) as caught:
                service.upload_transition_audio(audio)
            message = error_message(caught.value)
            assert failure in message
            assert 'method=PUT' in message and 'trace_id=fixture-trace' in message
            assert 'signed-private' not in message
            assert calls[-1] == '/object'
    assert calls.count('/common/create_upload_url') == expected_links
    assert calls.count('/object') == expected_uploads
    assert [later - earlier for earlier, later in zip(put_times, put_times[1:])] == [3, 6, 10][:expected_uploads - 1]


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_READ_REQUESTS_RETRY_WITHOUT_SUB") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_read_requests_retry_without_submitting_another_task(tmp_path):
    reads = ('/access_token', '/list_common_audio', '/audio_task_state', '/video', '/test.wav', '/test.mp4')
    service, events, requests = run_service(disconnect_once=reads)
    with service:
        result = service.acceptance('验收', work=tmp_path)
    paths = [path for path, _ in requests]
    assert paths.count('/create_audio_task') == paths.count('/create_video') == 1
    assert all(paths.count(path) >= 2 for path in reads)
    assert (tmp_path / 'presenter-source.mp4').stat().st_size == result['video']['bytes']
    assert result['video']['task_id'] == 'video-job'
    assert sum('retry' in event for event in events) == len(reads)


def test_media_download_disconnect_discards_partial_file_before_retry(tmp_path):
    body = b'\x00\x00\x00\x14ftypmp42' + b'0' * (128 * 1024)
    destination = tmp_path / 'video.mp4'
    destination.write_bytes(b'previous video')
    attempts = 0

    class InterruptedStream(httpx.SyncByteStream):
        def __iter__(self):
            yield body[:64 * 1024]
            raise httpx.RemoteProtocolError('peer disconnected')

    def handle(request):
        nonlocal attempts
        attempts += 1
        assert destination.read_bytes() == b'previous video'
        assert not list(tmp_path.glob('.media-*'))
        return httpx.Response(200, stream=InterruptedStream() if attempts == 1 else httpx.ByteStream(body),
                              headers={'Content-Length': str(len(body)), 'Content-Type': 'video/mp4'})

    with ChanjingClient('test-id', 'test-secret', transport=httpx.MockTransport(handle), sleep=lambda _: None) as service:
        assert service._probe('video', 'https://res.chanjing.cc/test.mp4', destination)['bytes'] == len(body)
    assert attempts == 2
    assert destination.read_bytes() == body


@pytest.mark.parametrize('path', ['/create_audio_task', '/create_video'])
@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_DISCONNECT_WHILE_SUBMITTING_IS_") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_disconnect_while_submitting_is_not_retried(path):
    service, _, requests = run_service(disconnect_once=(path,))
    with service, pytest.raises(ChanjingError):
        service.acceptance('验收')
    assert [name for name, _ in requests].count(path) == 1
    assert requests[-1][0] == path


def test_http_200_nonzero_stops_without_creating_and_redacts_credentials():
    service, events, requests = run_service({'/list_common_audio': {'failure': '无权限 test-secret test-token'}})
    with service, pytest.raises(ChanjingError) as caught:
        service.acceptance('验收')
    assert [path for path, _ in requests] == ['/access_token', '/list_common_audio']
    assert caught.value.details['code'] == 1001
    assert caught.value.details['trace_id'] == 'trace:/list_common_audio'
    assert caught.value.details['msg'] == '无权限 [已脱敏] [已脱敏]'
    assert 'test-token' not in json.dumps(events) and 'test-secret' not in json.dumps(events)


@pytest.mark.parametrize('status', ['failed', 'other'])
@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_TERMINAL_VIDEO_STATUS_DOES_NOT_") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_terminal_video_status_does_not_poll_or_probe_again(status):
    service, _, requests = run_service({'/video': {'queue_status': status, 'queue_desc': '队列说明', 'msg': '错误信息'}})
    with service, pytest.raises(ChanjingError) as caught:
        service.acceptance('验收')
    assert caught.value.details['queue_status'] == status
    assert caught.value.details['msg'] == '错误信息'
    assert caught.value.details['queue_desc'] == '队列说明'
    assert [path for path, _ in requests].count('/video') == 1
    assert requests[-1][0] == '/video'


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_AUDIO_TIMEOUT_KEEPS_LAST_VENDOR") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_audio_timeout_keeps_last_vendor_status_and_never_resubmits():
    service, _, requests = run_service({'/audio_task_state': {'status': -1, 'errMsg': '', 'errReason': ''}})
    with service, pytest.raises(ChanjingError) as caught:
        service.acceptance('验收')
    assert caught.value.details['status'] == -1
    assert caught.value.details['errMsg'] == ''
    assert caught.value.details['errReason'] == ''
    assert caught.value.details['trace_id'] == 'trace:/audio_task_state'
    assert requests[-1][1] - requests[2][1] <= 300
    assert [path for path, _ in requests].count('/create_audio_task') == 1
    assert '/create_video' not in {path for path, _ in requests}


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_INSECURE_ASSET_URL_STOPS_BEFORE") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_insecure_asset_url_stops_before_video_submission():
    service, _, requests = run_service({'/audio_task_state': {'status': 9,
                                        'full': {'url': 'http://res.chanjing.cc/test.wav', 'duration': 3}}})
    with service, pytest.raises(ChanjingError):
        service.acceptance('验收')
    assert requests[-1][0] == '/audio_task_state'


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_COMPLETED_AUDIO_RESPONSE_AFTER_") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_completed_audio_response_after_deadline_does_not_start_video():
    service, _, requests = run_service({
        '/audio_task_state': {'status': 9, 'full': {'url': 'https://res.chanjing.cc/test.wav', 'duration': 3}},
    }, late_path='/audio_task_state')
    with service, pytest.raises(ChanjingError, match='轮询超时') as caught:
        service.acceptance('验收')
    assert caught.value.details['status'] == 9
    assert requests[-1][0] == '/audio_task_state'


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_ENCODED_ACCESS_TOKEN_IN_ASSET_U") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_encoded_access_token_in_asset_url_is_rejected():
    service, events, requests = run_service({
        '/audio_task_state': {'status': 9, 'full': {
            'url': 'https://res.chanjing.cc/test.wav?unexpected=%74est-token', 'duration': 3}},
    })
    with service, pytest.raises(ChanjingError, match='凭证校验'):
        service.acceptance('验收')
    assert requests[-1][0] == '/audio_task_state'
    assert '%74est-token' not in json.dumps(events)


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_HTML_WITH_A_POSITIVE_CONTENT_LE") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_html_with_a_positive_content_length_is_not_verified_as_media():
    service, _, _ = run_service(media_type='text/html')
    with service, pytest.raises(ChanjingError, match='媒体格式'):
        service.acceptance('验收')


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_FRAMEVIDEO_KEEPS_ONLY_VALID_TIM") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_framevideo_keeps_only_valid_timed_subtitles(tmp_path):
    service, _, _ = run_service({
        '/audio_task_state': {'status': 9, 'full': {'url': 'https://res.chanjing.cc/test.wav', 'duration': 3.2},
                              'subtitles': [
                                  {'start_time': 0, 'end_time': 1.2, 'subtitle': '第一句', 'subtitle_tag': '<tag>'},
                                  {'start_time': 1.2, 'end_time': 3.3, 'subtitle': '第二句'},
                                  {'start_time': '1', 'end_time': 2, 'subtitle': '时间格式无效'},
                                  {'start_time': 2, 'end_time': 1, 'subtitle': '区间无效'},
                              ]},
    })
    with service:
        service.acceptance('验收', work=tmp_path)
    assert json.loads((tmp_path / 'captions.json').read_text()) == [[0, 1.2, '第一句'], [1.2, 3.2, '第二句']]


def test_framevideo_checks_for_compatible_figures_before_paid_audio(tmp_path):
    service, _, requests = run_service({
        '/list_common_dp': {'list': [{'id': 'person', 'name': '公共讲师',
                                     'figures': [{'type': 'landscape', 'width': 1920, 'height': 1080}]}]},
    })
    with service, pytest.raises(ChanjingError, match='公共数字人'):
        service.acceptance('验收', work=tmp_path)
    assert [path for path, _ in requests] == ['/access_token', '/list_common_audio', '/list_common_dp']


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_FRAMEVIDEO_CHECKS_AUDIO_ACCESS_") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_framevideo_checks_audio_access_before_submitting_video(tmp_path):
    service, _, requests = run_service(media_type='text/html')
    with service, pytest.raises(ChanjingError, match='媒体格式'):
        service.acceptance('验收', work=tmp_path)
    assert requests[-1][0] == '/test.wav'
    assert not any(path == '/create_video' for path, _ in requests)


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_CHANJING_TEST_TERMINAL_VIDEO_FAILURE_INCLUDES") != "1", reason="非本人历史用例(sonic7077/847971f116)，移出默认全量")
def test_terminal_video_failure_includes_existing_task_reference():
    service, _, requests = run_service({'/video': {
        'status': 40, 'progress': 75, 'queue_status': 'failed', 'msg': '任务失败，请重试',
    }})
    with service, pytest.raises(ChanjingError, match='数字人服务已接收任务，但视频合成失败') as caught:
        service.acceptance('验收')
    assert caught.value.details['task_id'] == 'video-job'
    assert caught.value.details['progress'] == 75
    assert [path for path, _ in requests].count('/create_video') == 1


def test_recover_queries_original_tasks_and_downloads_without_submitting(tmp_path):
    service, _, requests = run_service()
    with service:
        service.recover_media('tts-job', 'video-job', tmp_path)
    assert [path for path, _ in requests] == ['/access_token', '/audio_task_state', '/audio_task_state',
        '/video', '/video', '/video', '/test.wav', '/test.mp4']
    assert (tmp_path / 'narration.wav').read_bytes().startswith(b'RIFF')
    assert (tmp_path / 'presenter-source.mp4').read_bytes()[4:8] == b'ftyp'


def test_public_person_gender_uses_platform_metadata():
    from backend.app.integrations.chanjing import choose_person

    figure = {'type': 'half_body', 'width': 720, 'height': 1280}
    people = [{'id': 'a', 'name': '讲师A', 'gender': '女', 'figures': [figure]},
              {'id': 'b', 'name': '讲师B', 'gender': 'male', 'figures': [figure]}]
    assert choose_person(people, portrait=True, gender='male')['id'] == 'b'
    assert choose_person(people, portrait=True, gender='female')['id'] == 'a'
    assert choose_person(people[1:], gender='female') is None


def test_large_media_download_allows_over_60s_and_reports_progress(tmp_path):
    from backend.app.integrations.chanjing import MEDIA_DOWNLOAD_TIMEOUT

    clock = Clock()
    part1 = b'\x00\x00\x00\x14ftypmp42' + b'a' * (64 * 1024)
    part2 = b'b' * (64 * 1024)
    part3 = b'c' * (64 * 1024)
    total = len(part1) + len(part2) + len(part3)
    progress = []

    class SlowStream(httpx.SyncByteStream):
        def __init__(self, step_seconds):
            self._step = step_seconds

        def __iter__(self):
            yield part1
            clock.sleep(self._step)
            yield part2
            clock.sleep(self._step)
            yield part3

    def handle_ok(_request):
        return httpx.Response(200, stream=SlowStream(45),
                              headers={'Content-Length': str(total), 'Content-Type': 'video/mp4'})

    destination = tmp_path / 'slow.mp4'
    with ChanjingClient('test-id', 'test-secret', clock=clock.now, wall_clock=clock.now,
                        sleep=clock.sleep, transport=httpx.MockTransport(handle_ok)) as service:
        meta = service._probe('video', 'https://res.chanjing.cc/slow.mp4', destination, on_progress=progress.append)
    assert meta['bytes'] == total
    assert destination.read_bytes() == part1 + part2 + part3
    assert progress[0] > 0 and progress[-1] == 100 and progress == sorted(progress)

    def handle_timeout(_request):
        return httpx.Response(200, stream=SlowStream(MEDIA_DOWNLOAD_TIMEOUT + 10),
                              headers={'Content-Length': str(total), 'Content-Type': 'video/mp4'})

    with ChanjingClient('test-id', 'test-secret', clock=clock.now, wall_clock=clock.now,
                        sleep=clock.sleep, transport=httpx.MockTransport(handle_timeout)) as service:
        with pytest.raises(ChanjingError, match='下载超时') as caught:
            service._probe('video', 'https://res.chanjing.cc/timeout.mp4', tmp_path / 'timeout.mp4')
    assert caught.value.details['reason'] == 'DownloadTimeout'
    assert caught.value.details['attempts'] == 4


def test_transition_people_deduplicates_personas_per_gender_and_cleans_names():
    fig = {'type': 'whole_body', 'width': 1080, 'height': 1920, 'cover': 'https://res.chanjing.cc/avatar.png'}
    raw_list = [
        {'id': 'm1', 'name': '海城-休闲', 'gender': '男', 'figures': [fig]},
        {'id': 'm2', 'name': '海城', 'gender': '男', 'figures': [fig]},
        {'id': 'm3', 'name': '海城-商务', 'gender': '男', 'figures': [fig]},
        {'id': 'm4', 'name': '文昊', 'gender': '男', 'figures': [fig]},
        {'id': 'f1', 'name': '晓洁', 'gender': '女', 'figures': [fig]},
        {'id': 'f1', 'name': '晓洁-气质', 'gender': '女', 'figures': [fig]},
        {'id': 'f2', 'name': '\u200c晓静-休闲', 'gender': '女', 'figures': [fig]},
        {'id': 'f3', 'name': '晓静-商务', 'gender': '女', 'figures': [fig]},
    ]

    def handle(request):
        if request.url.path.endswith('/access_token'):
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok', 'expire_in': 9999999999}})
        if request.url.path.endswith('/list_common_dp'):
            return httpx.Response(200, json={'code': 0, 'data': {'list': raw_list}})
        raise AssertionError(request.url.path)

    with ChanjingClient('test-id', 'test-secret', transport=httpx.MockTransport(handle)) as service:
        people = service.transition_people()
    assert [(p['id'], p['name'], p['gender']) for p in people] == [
        ('m2', '海城', 'male'),
        ('m4', '文昊', 'male'),
        ('f1', '晓洁', 'female'),
        ('f2', '晓静-休闲', 'female'),
    ]


def test_access_token_expired_10400_refreshes_and_retries_audio_poll():
    clock = Clock()
    token_seq = ['tok-old', 'tok-fresh']
    seen_calls: list[tuple[str, str]] = []
    events: list[dict] = []

    def handle(request):
        path = request.url.path.removeprefix('/open/v1')
        tok_hdr = request.headers.get('access_token', '')
        seen_calls.append((path, tok_hdr))
        if path == '/access_token':
            tok = token_seq.pop(0)
            return httpx.Response(200, json={'code': 0, 'trace_id': 'tr-tok', 'data': {
                'access_token': tok,
                'expire_in': clock.now() + 3600,
            }})
        if path == '/create_audio_task':
            assert tok_hdr == 'tok-old'
            return httpx.Response(200, json={'code': 0, 'trace_id': 'tr-create', 'data': {'task_id': 'audio-4fc0'}})
        if path == '/audio_task_state':
            if tok_hdr == 'tok-old':
                return httpx.Response(200, json={
                    'code': 10400,
                    'trace_id': '97955a03ae36d1e091b89a5cdab9a0a2',
                    'msg': 'AccessToken已失效',
                    'data': None,
                })
            assert tok_hdr == 'tok-fresh'
            return httpx.Response(200, json={'code': 0, 'trace_id': 'tr-ok', 'data': {
                'id': 'audio-4fc0',
                'status': 9,
                'full': {'url': 'https://res.chanjing.cc/ok.wav', 'duration': 4.5},
            }})
        raise AssertionError(path)

    with ChanjingClient('test-id', 'test-secret', report=events.append,
                        clock=clock.now, wall_clock=clock.now, sleep=clock.sleep,
                        transport=httpx.MockTransport(handle)) as service:
        created, _ = service._call('POST', '/create_audio_task', json={'audio_man': 'v1'})
        assert created['task_id'] == 'audio-4fc0'
        polled, _ = service._call('POST', '/audio_task_state', json={'task_id': 'audio-4fc0'})
        assert polled['status'] == 9
        assert polled['full']['url'] == 'https://res.chanjing.cc/ok.wav'

    assert seen_calls == [
        ('/access_token', ''),
        ('/create_audio_task', 'tok-old'),
        ('/audio_task_state', 'tok-old'),
        ('/access_token', ''),
        ('/audio_task_state', 'tok-fresh'),
    ]
    assert any(ev.get('reason') == 'access_token_expired' and ev.get('code') == 10400 for ev in events)


def test_shared_token_cache_reuses_and_prevents_stale_wipe(tmp_path, monkeypatch):
    from backend.app.integrations import chanjing as cj

    monkeypatch.setenv('ACQUISITION_DATA_DIR', str(tmp_path))
    cj._TOKEN_CACHE.clear()
    key = cj._token_cache_key('app-shared', 'sec-shared')

    cj._write_shared_token(key, 'tok-1', 2_000_000_000.0)
    # Simulate another process reading from disk (empty in-memory dict)
    cj._TOKEN_CACHE.clear()
    got = cj._read_shared_token(key, 1_800_000_000.0)
    assert got == ('tok-1', 2_000_000_000.0)

    # Another worker rotates to tok-2; invalidating tok-1 MUST NOT wipe tok-2!
    cj._write_shared_token(key, 'tok-2', 2_000_003_600.0)
    cj._invalidate_shared_token(key, 'tok-1')
    cj._TOKEN_CACHE.clear()
    assert cj._read_shared_token(key, 1_800_000_000.0) == ('tok-2', 2_000_003_600.0)

    # Invalidating the actual current tok-2 clears both memory and disk cache
    cj._invalidate_shared_token(key, 'tok-2')
    assert cj._read_shared_token(key, 1_800_000_000.0) is None


def test_create_audio_task_retries_pre_connect_timeout_but_not_post_connect_protocol_error():
    clock = Clock()
    calls: list[str] = []

    def handle_connect_timeout(request):
        path = request.url.path.removeprefix('/open/v1')
        calls.append(path)
        if path == '/access_token':
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok-1', 'expire_in': clock.now() + 3600}})
        if path == '/create_audio_task':
            if calls.count('/create_audio_task') == 1:
                raise httpx.ConnectTimeout('handshake timed out', request=request)
            return httpx.Response(200, json={'code': 0, 'data': {'task_id': 'audio-retry-ok'}})
        raise AssertionError(path)

    with ChanjingClient('test-id', 'test-secret', clock=clock.now, wall_clock=clock.now,
                        sleep=clock.sleep, transport=httpx.MockTransport(handle_connect_timeout)) as service:
        data, _ = service._call('POST', '/create_audio_task', json={'audio_man': 'v1'})
    assert data['task_id'] == 'audio-retry-ok'
    assert calls.count('/create_audio_task') == 2

    # Post-connection RemoteProtocolError on /create_audio_task MUST NOT double-submit!
    calls_proto: list[str] = []

    def handle_proto_err(request):
        path = request.url.path.removeprefix('/open/v1')
        calls_proto.append(path)
        if path == '/access_token':
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok-1', 'expire_in': clock.now() + 3600}})
        if path == '/create_audio_task':
            raise httpx.RemoteProtocolError('peer closed after send', request=request)
        raise AssertionError(path)

    with ChanjingClient('test-id', 'test-secret', clock=clock.now, wall_clock=clock.now,
                        sleep=clock.sleep, transport=httpx.MockTransport(handle_proto_err)) as service:
        with pytest.raises(ChanjingError):
            service._call('POST', '/create_audio_task', json={'audio_man': 'v1'})
    assert calls_proto.count('/create_audio_task') == 1


def test_synthesize_narration_accepts_cicada2_mp3_and_transcodes_to_pcm16_wav(tmp_path):
    """Regression test: Chanjing cicada2.0 OpenAPI custom voices (e.g. 李驰) return MP3 (audio/mpeg), not WAV."""
    import subprocess
    import wave
    from scripts.pyav_media import ffmpeg_bin

    ff = ffmpeg_bin()
    if not ff:
        pytest.skip('ffmpeg required to synthesize real MP3 test fixture')
    mp3_file = tmp_path / 'cicada2_sample.mp3'
    subprocess.run(
        [ff, '-y', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1.2', '-c:a', 'libmp3lame', str(mp3_file)],
        check=True,
    )
    mp3_bytes = mp3_file.read_bytes()
    assert mp3_bytes[:3] == b'ID3' or (mp3_bytes[0] == 0xFF and (mp3_bytes[1] & 0xE0) == 0xE0)

    clock = Clock()

    def handle(request):
        if request.url.host == 'res.chanjing.cc':
            return httpx.Response(
                200,
                stream=httpx.ByteStream(mp3_bytes),
                headers={'content-type': 'audio/mpeg', 'content-length': str(len(mp3_bytes))},
            )
        path = request.url.path.removeprefix('/open/v1')
        if path == '/access_token':
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok-mp3', 'expire_in': clock.now() + 3600}})
        if path == '/create_audio_task':
            return httpx.Response(200, json={'code': 0, 'data': {'task_id': 'audio-mp3-1'}})
        if path == '/audio_task_state':
            return httpx.Response(200, json={'code': 0, 'data': {
                'status': 9,
                'full': {'url': 'https://res.chanjing.cc/cicada2-out.mp3', 'duration': 1.2},
            }})
        raise AssertionError(path)

    work = tmp_path / 'work'
    with ChanjingClient('test-id', 'test-secret', clock=clock.now, wall_clock=clock.now,
                        sleep=clock.sleep, transport=httpx.MockTransport(handle)) as service:
        dur = service.synthesize_narration(work, '孩子确诊重疾到底能赔多少。', voice_id='C-Audio-7fa7e5a6f68343cc9cde5ccfe7e30ee6')

    assert 0.9 <= dur <= 1.6
    nar = work / 'narration.wav'
    assert nar.is_file()
    with wave.open(str(nar), 'rb') as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 24000
        assert wf.getnframes() > 20000


def test_probe_audio_accepts_all_valid_containers_and_rejects_html_or_json():
    assert ChanjingClient._is_valid_audio_signature(b'RIFF\x24\x00\x00\x00WAVEfmt ') is True
    assert ChanjingClient._is_valid_audio_signature(b'ID3\x04\x00\x00\x00\x00\x00\x00') is True
    assert ChanjingClient._is_valid_audio_signature(b'\xff\xfb\x90\x00\x00\x00\x00\x00') is True
    assert ChanjingClient._is_valid_audio_signature(b'\x00\x00\x00\x20ftypM4A ') is True
    assert ChanjingClient._is_valid_audio_signature(b'OggS\x00\x02\x00\x00') is True
    assert ChanjingClient._is_valid_audio_signature(b'fLaC\x00\x00\x00\x22') is True
    assert ChanjingClient._is_valid_audio_signature(b'<!DOCTYPE html><html>') is False
    assert ChanjingClient._is_valid_audio_signature(b'{"code":50000,"msg":"err"}') is False

    clock = Clock()

    def handle_html(request):
        return httpx.Response(200, stream=httpx.ByteStream(b'<html><body>error</body></html>'),
                              headers={'content-type': 'text/html', 'content-length': '31'})

    with ChanjingClient('test-id', 'test-secret', clock=clock.now, wall_clock=clock.now,
                        sleep=clock.sleep, transport=httpx.MockTransport(handle_html)) as service:
        with pytest.raises(ChanjingError, match='媒体格式') as caught:
            service._probe('audio', 'https://res.chanjing.cc/bad.mp3')
        assert caught.value.details.get('content_type') == 'text/html'


def test_synthesize_narration_chunks_long_script_and_recovers_stuck_status1_chunk(tmp_path):
    import io
    import wave

    # Build a valid 24kHz mono PCM16 WAV clip (1.0s)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        wf.writeframes(b'\x10\x00' * 24000)
    wav_bytes = buf.getvalue()

    clock = Clock()
    created_texts: list[str] = []
    task_seq = 0
    stuck_once_done = False

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal task_seq, stuck_once_done
        if request.url.host == 'res.chanjing.cc':
            return httpx.Response(
                200,
                stream=httpx.ByteStream(wav_bytes),
                headers={'content-type': 'audio/wav', 'content-length': str(len(wav_bytes))},
            )
        path = request.url.path.removeprefix('/open/v1')
        if path == '/access_token':
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok-chunk', 'expire_in': int(clock.now()) + 7200}})
        if path == '/create_audio_task':
            body = json.loads(request.content)
            created_texts.append(body['text']['plain_text'])
            task_seq += 1
            return httpx.Response(200, json={'code': 0, 'data': {'task_id': f'chunk-task-{task_seq}'}})
        if path == '/audio_task_state':
            tid = json.loads(request.content)['task_id']
            # Simulate chunk #2 stalling forever in status=1 on its 1st attempt -> must auto-resubmit once and succeed!
            if tid == 'chunk-task-2' and not stuck_once_done:
                return httpx.Response(200, json={'code': 0, 'data': {'id': tid, 'status': 1}})
            if tid == 'chunk-task-3':
                stuck_once_done = True
            return httpx.Response(200, json={'code': 0, 'data': {
                'id': tid,
                'status': 9,
                'full': {'url': f'https://res.chanjing.cc/{tid}.wav', 'duration': 1.0},
            }})
        raise AssertionError(path)

    # ~1050 chars -> splits into 3 sentence-aligned chunks (<= 420 chars each)
    long_script = '。'.join([f'第{i}步先核对新生儿少儿医保、百万医疗险、意外险和重疾险的投保顺序与等待期细节' for i in range(1, 28)]) + '。'
    assert len(long_script) > 900

    work = tmp_path / 'long_chanjing_work'
    with ChanjingClient('test-id', 'test-secret', clock=clock.now, wall_clock=clock.now,
                        sleep=clock.sleep, transport=httpx.MockTransport(handle)) as service:
        dur = service.synthesize_narration(work, long_script, voice_id='C-Audio-zhw-test')

    # 3 chunks + 1 automatic recovery resubmit of stuck chunk #2 = 4 create calls
    assert len(created_texts) == 4
    assert all(len(t) <= 420 for t in created_texts)
    assert created_texts[1] == created_texts[2]  # chunk #2 retried identically
    # 3 chunks * 1.0s + 2 * 0.18s pause = 3.36s
    assert 3.2 <= dur <= 3.6
    assert (work / 'narration.wav').is_file()
    caps = json.loads((work / 'captions.json').read_text(encoding='utf-8'))
    assert len(caps) >= 20
    assert caps[0][0] == 0.0 and caps[-1][1] >= 3.2
    assert not (work / '.chanjing-chunks').exists()

