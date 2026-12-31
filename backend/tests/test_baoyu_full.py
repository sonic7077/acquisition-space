"""Tests for the standalone Baoyu (宝玉) full-body graphic-post engine."""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
import time

from fastapi.testclient import TestClient
import httpx
from PIL import Image

from backend.app.main import create_app
from backend.app.db import Record, User, now


def _make_png_b64(color: tuple[int, int, int] = (50, 110, 190), size: tuple[int, int] = (1024, 1536)) -> str:
    img = Image.new("RGB", size, color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _login_admin(client: TestClient) -> None:
    res = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert res.status_code == 200, res.text


def _seed_tietu_draft_and_image_cfg(app, draft_id: str = "draft-tietu-by-1") -> str:
    ts = now()
    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        db.add(Record(
            id=draft_id,
            kind="drafts",
            owner_id=admin.id,
            payload={
                "title": "买医疗险避坑三步法",
                "version": 1,
                "skill": "tietu-writer",
                "status": "approved",
                "approved_version": 1,
                "body": (
                    "很多人买百万医疗险只看第一年便宜，其实核心看三条：\n"
                    "第一，保证续保年限是不是写进合同，20年和1年天差地别。\n"
                    "第二，院外抗癌特药清单能不能直接报销，别等用到才知道要自费。\n"
                    "第三，免赔额和增值服务，住院垫付和绿通非常关键。"
                ),
            },
            created_at=ts,
            updated_at=ts,
        ))
        sys_row = db.get(Record, "system-settings")
        payload = dict((sys_row.payload if sys_row else {}) or {})
        payload["image_generation"] = {
            "enabled": True,
            "base_url": "https://img.example.test/v1",
            "model": "test-img-v1",
            "api_key_encrypted": app.state.secrets.encrypt("test-secret-key"),
        }
        if sys_row:
            sys_row.payload = payload
            sys_row.updated_at = ts
        else:
            db.add(Record(id="system-settings", kind="settings", payload=payload, created_at=ts, updated_at=ts))
    return draft_id


def test_baoyu_full_catalog_has_zero_truncation(tmp_path: Path):
    app = create_app(tmp_path / "data")
    with TestClient(app) as client:
        _login_admin(client)
        res = client.get("/api/baoyu/catalog")
        assert res.status_code == 200
        cat = res.json()
        assert cat["installed_skills"]["baoyu-xhs-images"]["ready"] is True
        assert cat["installed_skills"]["baoyu-xhs-images"]["presets"] == 10
        assert cat["installed_skills"]["baoyu-infographic"]["ready"] is True
        assert cat["installed_skills"]["baoyu-infographic"]["layouts"] == 20
        assert cat["installed_skills"]["baoyu-infographic"]["styles"] == 17
        assert cat["installed_skills"]["baoyu-cover-image"]["ready"] is True
        assert cat["installed_skills"]["baoyu-cover-image"]["palettes"] == 9
        assert cat["installed_skills"]["baoyu-cover-image"]["renderings"] == 6
        assert len(cat["xhs"]["styles"]) == 10
        assert len(cat["xhs"]["layouts"]) == 8
        assert len(cat["infographic"]["layouts"]) == 20
        assert len(cat["infographic"]["styles"]) == 17
        assert len(cat["cover"]["types"]) == 6
        assert len(cat["cover"]["palettes"]) == 9
        assert len(cat["cover"]["renderings"]) == 6


def test_baoyu_xhs_infographic_cover_end_to_end_with_ref_chain_and_page_actions(tmp_path: Path):
    app = create_app(tmp_path / "data")
    draft_id = _seed_tietu_draft_and_image_cfg(app)
    b64_png = _make_png_b64()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"data": [{"b64_json": b64_png}]})

    app.state.integration_transport = httpx.MockTransport(handler)

    with TestClient(app) as client:
        _login_admin(client)

        # 1) XHS Steps 1–3: Analyze -> analysis.md + 3 strategies A/B/C
        an_res = client.post(f"/api/baoyu/xhs/{draft_id}/analyze", json={"version": 1, "page_count": 3})
        assert an_res.status_code == 200, an_res.text
        sess = an_res.json()["session"]
        assert len(sess["xhs"]["strategies"]) == 3
        assert len(sess["xhs"]["pages"]) == 3
        xhs_dir = tmp_path / "data" / "baoyu_sessions" / f"{draft_id}_v1" / "xhs"
        assert (xhs_dir / "analysis.md").is_file()
        assert (xhs_dir / "outline-strategy-a.md").is_file()
        assert (xhs_dir / "outline-strategy-b.md").is_file()
        assert (xhs_dir / "outline-strategy-c.md").is_file()

        # 2) XHS Step 5: Generate 3 images with Reference Image Chain (--ref -> /images/edits for pages 2+)
        gen_res = client.post(
            f"/api/baoyu/xhs/{draft_id}/generate",
            json={
                "version": 1,
                "selected_strategy": "b",
                "style": "notion",
                "layout": "dense",
                "watermark": "@保单笔记",
            },
        )
        assert gen_res.status_code == 202, gen_res.text
        for _ in range(40):
            st = client.get(f"/api/baoyu/drafts/{draft_id}/state?version=1").json()["session"]
            if st["xhs"]["status"] in ("ready", "failed"):
                break
            time.sleep(0.05)
        assert st["xhs"]["status"] == "ready", st["xhs"]
        assert len(st["xhs"]["pages"]) == 3
        assert st["xhs"]["pages"][0]["ref_used"] is False
        assert st["xhs"]["pages"][1]["ref_used"] is True
        assert st["xhs"]["pages"][2]["ref_used"] is True
        assert any(p.endswith("/images/edits") for p in calls)

        # Verify preview endpoint
        first_url = st["xhs"]["pages"][0]["preview_url"]
        prev_res = client.get(first_url)
        assert prev_res.status_code == 200
        assert prev_res.headers["content-type"].startswith("image/png")

        # 3) Single-page prompt-first edit + add + delete
        edit_res = client.post(
            f"/api/baoyu/xhs/{draft_id}/page-action",
            json={"version": 1, "action": "edit", "page": 2, "edit_instruction": "把重点数字放大"},
        )
        assert edit_res.status_code == 200, edit_res.text
        assert "把重点数字放大" in edit_res.json()["session"]["xhs"]["pages"][1]["prompt_text"]

        add_res = client.post(
            f"/api/baoyu/xhs/{draft_id}/page-action",
            json={"version": 1, "action": "add", "position": 4, "title": "核保补充提示", "points": ["先查体检报告"]},
        )
        assert add_res.status_code == 200, add_res.text
        assert len(add_res.json()["session"]["xhs"]["pages"]) == 4

        del_res = client.post(
            f"/api/baoyu/xhs/{draft_id}/page-action",
            json={"version": 1, "action": "delete", "page": 4},
        )
        assert del_res.status_code == 200
        assert len(del_res.json()["session"]["xhs"]["pages"]) == 3

        # 4) Attach generated XHS images to draft assets
        sid = st["session_id"]
        filenames = [pg["filename"] for pg in del_res.json()["session"]["xhs"]["pages"]]
        att_res = client.post(f"/api/baoyu/sessions/{sid}/attach", json={"bucket": "xhs", "filenames": filenames})
        assert att_res.status_code == 200, att_res.text
        assert len(att_res.json()["assets"]) == 3
        assert att_res.json()["assets"][0]["type"] == "cover"
        assert att_res.json()["assets"][1]["type"] == "image"

        # 5) Infographic verbatim plan + generate
        inf_plan = client.post(f"/api/baoyu/infographic/{draft_id}/plan", json={"version": 1})
        assert inf_plan.status_code == 200
        inf_gen = client.post(
            f"/api/baoyu/infographic/{draft_id}/generate",
            json={"version": 1, "layout": "comparison-matrix", "style": "corporate-memphis", "aspect": "portrait"},
        )
        assert inf_gen.status_code == 202
        for _ in range(40):
            st2 = client.get(f"/api/baoyu/drafts/{draft_id}/state?version=1").json()["session"]
            if st2["infographic"]["status"] in ("ready", "failed"):
                break
            time.sleep(0.05)
        assert st2["infographic"]["status"] == "ready"
        assert st2["infographic"]["result"]["filename"] == "infographic.png"

        # 6) Cover 6-dimension generate with reference image
        ref_res = client.post(
            f"/api/baoyu/cover/{draft_id}/reference?version=1",
            files={"file": ("ref.png", base64.b64decode(b64_png), "image/png")},
        )
        assert ref_res.status_code == 200
        cov_gen = client.post(
            f"/api/baoyu/cover/{draft_id}/generate",
            json={
                "version": 1,
                "title": "买医疗险避坑三步法",
                "dimensions": {
                    "type": "conceptual",
                    "palette": "elegant",
                    "rendering": "flat-vector",
                    "text_level": "title-subtitle",
                    "mood": "balanced",
                    "font": "clean",
                    "aspect": "3:4",
                },
            },
        )
        assert cov_gen.status_code == 202
        for _ in range(40):
            st3 = client.get(f"/api/baoyu/drafts/{draft_id}/state?version=1").json()["session"]
            if st3["cover"]["status"] in ("ready", "failed"):
                break
            time.sleep(0.05)
        assert st3["cover"]["status"] == "ready"
        assert st3["cover"]["result"]["filename"] == "cover.png"
