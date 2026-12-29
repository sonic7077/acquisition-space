"""Tests for self-contained full video runtime setup, discovery, and PyAV ffprobe shim."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import wave

import numpy as np
from PIL import Image

from backend.app import pixel_media, video_runtime_setup
from backend.tests.test_writer_profiles import env
from scripts import lanshu_runtime, lanshu_video, pixel_video, pyav_media


def _make_sample_wav(path: Path, seconds: float = 1.0, rate: int = 16000) -> None:
    samples = (np.sin(2.0 * np.pi * 440.0 * np.linspace(0, seconds, int(seconds * rate), endpoint=False)) * 8000).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())


def _make_sample_mp4(path: Path, seconds: float = 1.0) -> None:
    import av
    from fractions import Fraction

    with av.open(str(path), mode="w") as container:
        vstream = container.add_stream("h264", rate=24)
        vstream.width = 160
        vstream.height = 90
        vstream.pix_fmt = "yuv420p"
        vstream.time_base = Fraction(1, 24)
        frame_img = np.full((90, 160, 3), 80, dtype=np.uint8)
        for i in range(int(seconds * 24)):
            frame = av.VideoFrame.from_ndarray(frame_img, format="rgb24")
            frame.pts = i
            for pkt in vstream.encode(frame):
                container.mux(pkt)
        for pkt in vstream.encode():
            container.mux(pkt)


def test_pyav_ffprobe_shim_handles_mp4_wav_png_and_cli_flags(tmp_path):
    shim = tmp_path / "ffprobe"
    shim.write_text(video_runtime_setup.build_pyav_ffprobe_script(sys.executable), encoding="utf-8")
    shim.chmod(0o755)

    ver = subprocess.run([str(shim), "-version"], check=True, capture_output=True, text=True)
    assert "ffprobe version pyav-shim" in ver.stdout

    wav_path = tmp_path / "sample.wav"
    _make_sample_wav(wav_path, seconds=1.2)
    wav_dur = subprocess.run(
        [str(shim), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(wav_path)],
        check=True, capture_output=True, text=True,
    )
    assert 1.1 <= float(wav_dur.stdout.strip()) <= 1.3

    mp4_path = tmp_path / "sample.mp4"
    _make_sample_mp4(mp4_path, seconds=1.0)
    hf_json = subprocess.run(
        [str(shim), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "--", str(mp4_path)],
        check=True, capture_output=True, text=True,
    )
    parsed = json.loads(hf_json.stdout)
    assert parsed["streams"][0]["codec_type"] == "video"
    assert parsed["streams"][0]["width"] == 160
    assert parsed["streams"][0]["height"] == 90
    assert float(parsed["format"]["duration"]) > 0.8

    hf_dur = subprocess.run(
        [str(shim), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=duration:format=duration", "-of", "json", "--", str(mp4_path)],
        check=True, capture_output=True, text=True,
    )
    parsed_dur = json.loads(hf_dur.stdout)
    assert len(parsed_dur["streams"]) == 1
    assert float(parsed_dur["format"]["duration"]) > 0.8

    png_path = tmp_path / "still.png"
    Image.new("RGB", (64, 48), (12, 34, 56)).save(png_path)
    png_json = subprocess.run(
        [str(shim), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "--", str(png_path)],
        check=True, capture_output=True, text=True,
    )
    parsed_png = json.loads(png_json.stdout)
    assert parsed_png["format"]["format_name"] == "png_pipe"
    assert parsed_png["streams"][0]["width"] == 64


def test_managed_runtime_dir_discovery_and_explicit_override(tmp_path, monkeypatch):
    base = tmp_path / "video-runtime"
    (base / "bin").mkdir(parents=True)
    (base / "fonts").mkdir(parents=True)
    (base / "lanshu").mkdir(parents=True)
    whisper_snap = base / "hf-cache" / "hub" / "models--Systran--faster-whisper-base" / "snapshots" / "rev1"
    whisper_snap.mkdir(parents=True)
    (whisper_snap / "model.bin").write_bytes(b"fake-model")
    (whisper_snap / "config.json").write_text("{}", encoding="utf-8")

    fake_ffprobe = base / "bin" / "ffprobe"
    fake_ffprobe.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_ffprobe.chmod(0o755)

    fake_font = base / "fonts" / "NotoSansSC-Bold.otf"
    fake_font.write_bytes(b"OTTO-fake")

    (base / "lanshu" / "runtime.json").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("ACQUISITION_VIDEO_RUNTIME_DIR", str(base))
    monkeypatch.delenv("ACQUISITION_LANSHU_RUNTIME", raising=False)
    monkeypatch.delenv("ACQUISITION_LANSHU_FONT", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "empty-hf"))

    assert lanshu_runtime.runtime_root() == (base / "lanshu").resolve()
    assert str(base / "bin") in lanshu_runtime.augmented_path("")
    assert pyav_media._managed_bin("ffprobe") == str(fake_ffprobe)
    assert pixel_video.cached_whisper_model() == whisper_snap

    # Explicit ACQUISITION_LANSHU_RUNTIME must always win over managed dir.
    monkeypatch.setenv("ACQUISITION_LANSHU_RUNTIME", "/missing/override")
    assert lanshu_runtime.runtime_root() == Path("/missing/override").resolve()


def test_health_and_runtime_install_endpoints_enforce_admin_and_report_status(env, monkeypatch):
    app, client, _, _ = env

    health = client.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert "video_runtime" in body
    assert set(body["video_runtime"]) >= {"lanshu_engine", "word_align", "full_ready", "setup_state", "setup_progress"}

    cfg = client.get("/api/assets/pixel/config")
    assert cfg.status_code == 200
    assert "runtime_setup" in cfg.json()

    st = client.get("/api/assets/pixel/runtime-status")
    assert st.status_code == 200
    assert "log_tail" in st.json()  # admin receives log_tail

    triggered = []
    monkeypatch.setattr(
        pixel_media,
        "ensure_full_video_runtime_async",
        lambda data_dir, force=False: triggered.append((Path(data_dir), force)) or True,
    )
    resp = client.post("/api/assets/pixel/runtime-install")
    assert resp.status_code == 202
    assert resp.json()["started"] is True
    assert triggered == [(app.state.data_dir, True)]


def test_versioned_style_demos_invalidation_and_refresh_endpoint(env, monkeypatch):
    from scripts import style_demos

    app, client, _, users = env
    data_dir = app.state.data_dir
    demo_mp4 = data_dir / "video-style-demos" / "lanshu" / "editorial.mp4"
    demo_meta = data_dir / "video-style-demos" / "lanshu" / "editorial.meta.json"
    demo_mp4.parent.mkdir(parents=True, exist_ok=True)
    demo_mp4.write_bytes(b"0" * 4096)

    # Unversioned legacy demo is treated as stale
    assert style_demos.is_demo_fresh(data_dir, "lanshu", "editorial", require_hyperframes=True) is False

    # Builtin fallback demo is stale when HyperFrames is required
    demo_meta.write_text(json.dumps({"version": style_demos.DEMO_VERSION, "engine": "builtin"}), encoding="utf-8")
    assert style_demos.is_demo_fresh(data_dir, "lanshu", "editorial", require_hyperframes=True) is False
    assert style_demos.is_demo_fresh(data_dir, "lanshu", "editorial", require_hyperframes=False) is True

    # Matching version + hyperframes engine is fresh
    demo_meta.write_text(json.dumps({"version": style_demos.DEMO_VERSION, "engine": "hyperframes"}), encoding="utf-8")
    assert style_demos.is_demo_fresh(data_dir, "lanshu", "editorial", require_hyperframes=True) is True

    # Health & runtime-status expose video_demos summary (3 pixel + 10 lanshu + 1 markmap + 1 flat = 15)
    health = client.get("/api/health").json()
    assert health["video_demos"]["version"] == style_demos.PIXEL_DEMO_VERSION
    assert health["video_demos"]["total"] == 15
    assert "markmap_ready" in health["video_runtime"]
    assert "flat_ready" in health["video_runtime"]
    assert "jaycen_ready" in health["video_runtime"]
    assert "fresh_markmap" in health["video_demos"]
    assert "fresh_flat" in health["video_demos"]

    # Refresh endpoint is admin-only
    refreshed = []
    monkeypatch.setattr(
        style_demos,
        "ensure_all_style_demos_async",
        lambda d, *, skill_dir, force=False: refreshed.append((Path(d), force)) or True,
    )
    assert users["member"].post("/api/assets/pixel/demos/refresh").status_code == 403
    r = client.post("/api/assets/pixel/demos/refresh")
    assert r.status_code == 202
    assert r.json()["started"] is True
    assert refreshed == [(data_dir, True)]
