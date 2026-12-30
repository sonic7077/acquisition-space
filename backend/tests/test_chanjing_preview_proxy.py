"""Tests for same-origin Chanjing preview audio proxy (/api/chanjing/preview-audio)."""
from __future__ import annotations

from io import BytesIO
import wave

from fastapi.testclient import TestClient
import httpx

from backend.app.main import create_app


def _make_wav_bytes(frames: int = 8000) -> bytes:
    buf = BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b'\x00\x00' * frames)
    return buf.getvalue()


def test_chanjing_preview_audio_proxy_caches_sniffs_mime_and_supports_range(tmp_path):
    app = create_app(tmp_path)
    wav_bytes = _make_wav_bytes(8000)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        # Simulate Chanjing CDN returning generic application/octet-stream
        return httpx.Response(200, content=wav_bytes, headers={'Content-Type': 'application/octet-stream'})

    app.state.chanjing_preview_transport = httpx.MockTransport(handler)
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200

    sample_url = 'https://res.chanjing.cc/chanjing/res/upload/tts/2026-12-20/sample.wav'
    r1 = c.get('/api/chanjing/preview-audio', params={'url': sample_url})
    assert r1.status_code == 200
    assert r1.headers['content-type'].startswith('audio/wav')
    assert r1.headers.get('accept-ranges') == 'bytes'
    assert 'max-age=' in (r1.headers.get('cache-control') or '')
    assert r1.content == wav_bytes
    assert len(calls) == 1

    # Second call hits disk cache (no upstream fetch!) and supports HTTP 206 Range request for duration metadata
    r2 = c.get('/api/chanjing/preview-audio', params={'url': sample_url}, headers={'Range': 'bytes=0-127'})
    assert r2.status_code == 206
    assert r2.headers['content-type'].startswith('audio/wav')
    assert 'max-age=' in (r2.headers.get('cache-control') or '')
    assert len(r2.content) == 128
    assert len(calls) == 1


def test_chanjing_preview_audio_proxy_transcodes_ieee_float_wav_to_mp3(tmp_path):
    import struct

    # Build a minimal valid IEEE-float (fmt_tag=3) WAV like Chanjing's OpenAPI preview files
    sr = 24000
    n_samples = sr // 2
    pcm_f32 = b'\x00\x00\x00\x00' * n_samples
    fmt_chunk = struct.pack('<4sIHHIIHH', b'fmt ', 16, 3, 1, sr, sr * 4, 4, 32)
    data_chunk = struct.pack('<4sI', b'data', len(pcm_f32)) + pcm_f32
    float_wav = struct.pack('<4sI4s', b'RIFF', 4 + len(fmt_chunk) + len(data_chunk), b'WAVE') + fmt_chunk + data_chunk

    app = create_app(tmp_path)
    app.state.chanjing_preview_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, content=float_wav, headers={'Content-Type': 'audio/x-wav'}),
    )
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200

    sample_url = 'https://res.chanjing.cc/chanjing/res/upload/tts/2026-12-20/float-sample.wav'
    r = c.get('/api/chanjing/preview-audio', params={'url': sample_url})
    assert r.status_code == 200
    assert r.headers['content-type'].startswith('audio/mpeg')
    assert 'max-age=' in (r.headers.get('cache-control') or '')
    assert len(r.content) > 64


def test_chanjing_preview_audio_proxy_blocks_ssrf_and_non_chanjing_hosts(tmp_path):
    app = create_app(tmp_path)
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200

    for bad_url in (
        'http://res.chanjing.cc/a.wav',
        'https://127.0.0.1/a.wav',
        'https://evil.example.com/a.wav',
        'https://open-api.chanjing.cc/open/v1/secret',
        'https://res.chanjing.cc/a.wav?access_token=leak',
    ):
        r = c.get('/api/chanjing/preview-audio', params={'url': bad_url})
        assert r.status_code == 400, f'expected 400 for {bad_url}, got {r.status_code}'
