# 蓝书数字人口播 Implementation Plan

> **For agentic workers:** Test each task before local activation. Local inference fixture and final composition can run independently.

**Goal:** Turn a photo and an approved draft into an actual locally generated BlueBook presenter video.

**Architecture:** Reuse the existing media worker, local narration, scoped draft permissions, and preview/attach flow. A pinned local portrait runtime receives the normalized photo and exact narration; the BlueBook compositor locks captions and audio to that narration. No network inference or provider credentials.

**Tech Stack:** FastAPI, SQLAlchemy, SQLite, React/TypeScript, local inference runtime, FFmpeg, Pillow, pytest, Playwright.

- [x] Local portrait generation: implement `scripts/lanshu_portrait_runtime.py` exposing `ready()` and `--portrait --audio --output`. Test rejection of bad inputs and verify a real short sample with the local weights.
- [x] BlueBook composition: implement `scripts/lanshu_presenter.py --manifest job.json` using `presenter-source.mp4`, `narration.wav` and `captions.json`; output validated 9:16 MP4 and 3:4/4:3 covers. Exercise with FFmpeg fixtures.
- [x] API workflow: test admin-only `presenter.enabled` and runtime gate, only accept a real authorized JPG/PNG, create `queued → narrating → presenting → rendering → ready`, and connect existing ownership/version checks and attach routes.
- [x] UI: present photo chooser and authorization in `frontend/src/pages/PixelMediaPanel.tsx`; enable/disable in `SettingsPage.tsx`; show per-style 9:16 and progress. Test the photo form and forbidden cases.
- [x] Verify backend, frontend and local service; preserve existing data. Confirm whether the real local model is installed and exercised before reporting that generation is available.
