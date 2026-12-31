"""Tests for WeChat dual-mode (news / newspic), auto cover crops, default cover fallback, and multi-article bundles."""
from __future__ import annotations

from io import BytesIO
import json
import httpx
from PIL import Image
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.operations.wechat_draft import (
    _compute_wechat_cover_crops,
    _format_wx_error,
    _render_default_wechat_cover,
    push_official_account_draft,
)


def _login(client: TestClient, username: str, password: str) -> None:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


def _make_png(w: int, h: int, color=(30, 110, 170)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def test_cover_crop_aspect_ratios():
    for w, h in ((1600, 900), (800, 800), (900, 1200)):
        c235, c11 = _compute_wechat_cover_crops(_make_png(w, h))
        assert c235 and c11
        x1, y1, x2, y2 = (float(v) for v in c235.split("_"))
        ratio_235 = ((x2 - x1) * w) / ((y2 - y1) * h)
        assert abs(ratio_235 - 2.35) < 0.01
        ax1, ay1, ax2, ay2 = (float(v) for v in c11.split("_"))
        ratio_11 = ((ax2 - ax1) * w) / ((ay2 - ay1) * h)
        assert abs(ratio_11 - 1.0) < 0.01


def test_wechat_newspic_multi_article_and_decoupled_tietu_media(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    sent_payloads: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if "cgi-bin/stable_token" in u:
            return httpx.Response(200, json={"access_token": "tok_orch", "expires_in": 7200})
        if "cgi-bin/material/add_material" in u:
            if "type=video" in u:
                return httpx.Response(200, json={"media_id": "PERM_VID_01"})
            return httpx.Response(200, json={"media_id": "PERM_IMG_01"})
        if "cgi-bin/media/uploadimg" in u:
            return httpx.Response(200, json={"url": "https://mmbiz.qpic.cn/uploaded_body.png"})
        if "cgi-bin/draft/add" in u:
            sent_payloads.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, json={"media_id": "DRAFT_ORCH_99"})
        return httpx.Response(200, json={"errcode": 0})

    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("backend.app.operations.wechat_draft.httpx.Client", mock_client)

    # 1. Direct push_official_account_draft test for `newspic` (Little Green Book)
    p1 = tmp_path / "slide1.png"
    p2 = tmp_path / "slide2.png"
    p1.write_bytes(_make_png(900, 1200))
    p2.write_bytes(_make_png(900, 1200, (120, 40, 80)))
    res_pic = push_official_account_draft(
        app_id="wx_demo",
        app_secret="sec_demo",
        title="小绿书测评合集",
        body="纯文本配文说明。",
        cover_path=p1,
        body_image_paths=[p2],
        need_open_comment=1,
        only_fans_can_comment=1,
        article_type="newspic",
    )
    assert res_pic.ok is True
    art_pic = sent_payloads[-1]["articles"][0]
    assert art_pic["article_type"] == "newspic"
    assert len(art_pic["image_info"]["image_list"]) == 2
    assert art_pic["only_fans_can_comment"] == 1

    # 2. Direct push_official_account_draft test for `news` with Mofang layout + body image CDN injection + multi-article bundle
    res_news = push_official_account_draft(
        app_id="wx_demo",
        app_secret="sec_demo",
        title="主头条文章",
        body="导语：主文章。\n\n正文内容。",
        cover_path=p1,
        body_image_paths=[p2],
        layout_config={"theme_id": "elegant-gold"},
        extra_articles=[{"title": "配套次条文章", "body": "次条正文内容。", "cover_path": p2}],
    )
    assert res_news.ok is True
    arts = sent_payloads[-1]["articles"]
    assert len(arts) == 2
    assert arts[0]["pic_crop_235_1"] and arts[0]["pic_crop_1_1"]
    assert "https://mmbiz.qpic.cn/uploaded_body.png" in arts[0]["content"]
    assert arts[1]["title"] == "配套次条文章"

    # 3. Decoupled check: gzh-writer saves via /api/mofang/generate -> complete; tietu-writer saves image/cover -> complete
    with TestClient(app) as client:
        _login(client, "admin", "admin")
        ip = client.post("/api/ips", json={"name": "解耦测试IP", "positioning": "保险规划"}).json()
        gzh = client.post("/api/drafts", json={
            "ip_id": ip["id"],
            "title": "公众号魔方排版演示",
            "skill": "gzh-writer",
            "body": "导语段落说明核心条款边界。\n\n一、核心拆解\n\n详细说明家庭配置步骤。",
            "fact_status": "none",
        }).json()
        assert client.post(f"/api/drafts/{gzh['id']}/approve", json={"version": 1}).status_code == 200
        gen = client.post("/api/mofang/generate", json={
            "draft_id": gzh["id"],
            "theme_id": "yuelu-zaowu",
            "save_to_draft": True,
        })
        assert gen.status_code == 200, gen.text
        pending = {d["id"]: d for d in client.get("/api/assets/pending-content").json()}
        assert pending[gzh["id"]]["media_status"] == "complete"
        assert pending[gzh["id"]]["wechat_layout"]["engine"] == "mofang_full"

        # tietu-writer cover-only asset falls back into schedule_images / content-options
        tietu = client.post("/api/drafts", json={
            "ip_id": ip["id"],
            "title": "图文贴宝玉出图演示",
            "skill": "tietu-writer",
            "body": "第一条核心要点。\n\n第二条核对动作。",
            "fact_status": "none",
        }).json()
        assert client.post(f"/api/drafts/{tietu['id']}/approve", json={"version": 1}).status_code == 200
        cov_up = client.post(
            "/api/assets",
            data={"draft_id": tietu["id"], "draft_version": "1", "media_role": "cover"},
            files={"file": ("AI封面-3x4.png", _make_png(600, 800), "image/png")},
        )
        assert cov_up.status_code in (200, 201), cov_up.text
        c_opts = client.get("/api/schedules/content-options", params={"draft_id": tietu["id"]}).json()
        assert c_opts["cover"] == "AI封面-3x4.png"
        assert "AI封面-3x4.png" in c_opts["images"]


def test_wechat_draft_auto_generates_theme_cover(tmp_path, monkeypatch):
    """Prevent errcode=40007 invalid media_id when primary or secondary WeChat news articles lack a cover."""
    fname, raw_png, mime = _render_default_wechat_cover(
        "给爸妈买医疗险，先分别查清两人的医保情况",
        layout_config={
            "theme_name": "薄荷清新",
            "palette": {"primary": "#1A7A5A", "accent": "#2BAE85", "bg_outer": "#D4ECE3"},
        },
        author="森系奶爸",
    )
    assert fname == "default-cover.png" and mime == "image/png" and len(raw_png) > 1000
    with Image.open(BytesIO(raw_png)) as im:
        assert im.size == (900, 383)

    msg, _ = _format_wx_error("推送公众号草稿箱失败", {"errcode": 40007, "errmsg": "invalid media_id"}, ())
    assert "40007" in msg and "封面" in msg

    uploaded_materials = []
    draft_payloads = []

    def handler(req: httpx.Request):
        u = str(req.url)
        if "cgi-bin/stable_token" in u:
            return httpx.Response(200, json={"access_token": "TOK_AUTO_COV"})
        if "cgi-bin/material/add_material" in u:
            uploaded_materials.append(req.content)
            return httpx.Response(200, json={"media_id": f"PERM_COVER_{len(uploaded_materials)}"})
        if "cgi-bin/draft/add" in u:
            payload = json.loads(req.content.decode("utf-8"))
            draft_payloads.append(payload)
            for art in payload["articles"]:
                if not art.get("thumb_media_id"):
                    return httpx.Response(200, json={"errcode": 40007, "errmsg": "invalid media_id"})
            return httpx.Response(200, json={"media_id": "DRAFT_AUTO_COV_OK"})
        return httpx.Response(404)

    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("backend.app.operations.wechat_draft.httpx.Client", mock_client)
    res = push_official_account_draft(
        app_id="wx_auto_cov",
        app_secret="sec_auto_cov",
        title="给爸妈买医疗险，先分别查清两人的医保情况",
        body="纯文本正文内容，没有预先上传封面图。",
        cover_path=None,
        layout_config={"theme_name": "薄荷清新", "palette": {"primary": "#1A7A5A"}},
        extra_articles=[
            {"title": "次条纯文本无图", "body": "另一条纯文本正文。", "cover_path": None},
        ],
        auto_default_cover=True,
    )
    assert res.ok is True, res.error_message
    assert res.media_id == "DRAFT_AUTO_COV_OK"
    assert res.auto_cover_count == 2
    assert len(uploaded_materials) == 2
    arts = draft_payloads[-1]["articles"]
    assert [a["thumb_media_id"] for a in arts] == ["PERM_COVER_1", "PERM_COVER_2"]
    assert all(a.get("pic_crop_235_1") and a.get("pic_crop_1_1") for a in arts)
