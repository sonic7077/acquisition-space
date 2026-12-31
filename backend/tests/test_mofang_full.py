"""Tests for the standalone 42-魔方排版 (mofang) full-body WeChat skill."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from PIL import Image
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.db import Record, User, now
from backend.app import mofang_skill as mf
from backend.app.operations.wechat_draft import render_wechat_html


def _login_admin(client: TestClient) -> None:
    res = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert res.status_code == 200, res.text


def _seed_wechat_draft(app, draft_id: str = "draft-wx-mf-1") -> str:
    ts = now()
    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        db.add(Record(
            id=draft_id,
            kind="drafts",
            owner_id=admin.id,
            payload={
                "title": "60岁父母买百万医疗险，每年两千够不够？",
                "version": 1,
                "skill": "gzh-writer",
                "status": "approved",
                "approved_version": 1,
                "body": (
                    "导语：爸妈过了六十岁，预算有限怎么把医疗保障配踏实？\n\n"
                    "## 先看今年能不能买\n"
                    "先核对**健康告知**和==免赔额==，__别只看第一年保费__。\n\n"
                    "| 维度 | 百万医疗险 | 防癌医疗险 |\n"
                    "| --- | --- | --- |\n"
                    "| 保障范围 | 意外与疾病住院 | 恶性肿瘤专项 |\n\n"
                    "第一步：调出完整费率表。\n"
                    "第二步：把今年、三年后、十年后保费加总。\n\n"
                    "问：院外购药能报吗？\n"
                    "答：需要核对合同里的外购药清单与报销比例。\n\n"
                    "结论：先算十年总账，再看续保条款。"
                ),
            },
            created_at=ts,
            updated_at=ts,
        ))
    return draft_id


def test_mofang_loads_all_50_official_yaml_themes_and_saves_custom(tmp_path: Path):
    themes = mf.list_official_and_custom_themes(tmp_path)
    assert len(themes) == 50
    ids = {t["id"] for t in themes}
    assert {"yuelu-zaowu", "monochrome", "elegant-gold", "minimal-navy", "nyt-classic", "apple"}.issubset(ids)

    saved = mf.save_custom_theme(
        tmp_path,
        name="my-insurance-gold",
        display="我的保险定制金",
        palette={"primary": "#b68944", "text_main": "#2c2823", "bg_main": "#fbf9f5"},
    )
    assert Path(saved["file_path"]).is_file()
    themes_after = mf.list_official_and_custom_themes(tmp_path)
    assert len(themes_after) == 51
    assert themes_after[0]["id"] == "my-insurance-gold"
    assert themes_after[0]["custom"] is True


def test_mofang_skeleton_and_four_dim_red_green_feasibility():
    clean_html = (
        '<div id="js_content">'
        '<section style="background-color:#3e3830;padding:20px;"><p style="color:#f4efe6;">这是一段较长的开头引言卡片内容，用来验证官方骨架抽取脚本对深色引言块的识别能力，以及四维可行性绿灯评分。</p></section>'
        '<section><h2>一、先算清家庭预算</h2></section>'
        '<p style="color:#3e3830;">正文第一段内容，说明百万医疗险的年龄费率变化。</p>'
        '<section style="background-color:#eee8dc;border:1px solid #c8b89c;padding:16px;"><p style="color:#b8623a;">要点</p><p>第一条</p></section>'
        '<section style="background-color:#b8623a;padding:20px;"><p style="color:#f4efe6;">记住这一句话。</p></section>'
        '</div>'
    )
    res = mf.analyze_reference_with_mofang(html_source=clean_html)
    assert res["ok"] is True
    assert res["feasibility"]["level"] == "green"
    assert res["feasibility"]["similarity_pct"] >= 70
    assert any(it["type"] == "section_heading" for it in res["skeleton"])
    assert res["extracted_palette"]["primary"].startswith("#")

    svg_heavy_html = (
        '<div id="js_content">'
        + "".join('<section><svg viewBox="0 0 100 100"><filter id="f"></filter><foreignObject></foreignObject></svg></section>' for _ in range(10))
        + "</div>"
    )
    red_res = mf.analyze_reference_with_mofang(html_source=svg_heavy_html)
    assert red_res["feasibility"]["level"] == "red"
    assert red_res["feasibility"]["similarity_pct"] <= 36
    assert any("SVG" in r for r in red_res["feasibility"]["risks"])


def test_mofang_all_5_palette_modes_and_end_to_end_api_and_wechat_draft_bridge(tmp_path: Path):
    app = create_app(tmp_path / "data")
    draft_id = _seed_wechat_draft(app)

    with TestClient(app) as client:
        _login_admin(client)

        # 1) Themes + recommendation (insurance domain)
        t_res = client.get(f"/api/mofang/themes?draft_id={draft_id}")
        assert t_res.status_code == 200
        t_data = t_res.json()
        assert t_data["total"] == 50
        assert t_data["recommendation"]["domain"] == "保险/金融/商务"
        assert len(t_data["recommendation"]["recommendations"]) == 3

        # 2) Brand derive palette
        d_res = client.post("/api/mofang/palette/derive", json={"primary": "#1f4f8a"})
        assert d_res.status_code == 200
        pal = d_res.json()["palette"]
        assert set(pal.keys()) == set(mf.PALETTE_KEYS)

        # 3) Image color extraction
        img = Image.new("RGB", (80, 80), (184, 98, 58))
        buf = BytesIO()
        img.save(buf, format="PNG")
        img_res = client.post(
            "/api/mofang/palette/from-image",
            files={"file": ("cover.png", buf.getvalue(), "image/png")},
        )
        assert img_res.status_code == 200
        assert img_res.json()["palette"]["primary"].startswith("#")
        assert len(img_res.json()["swatches"]) >= 1

        # 4) Style description palette
        desc_res = client.post("/api/mofang/palette/from-description", json={"description": "性冷淡黑白灰"})
        assert desc_res.status_code == 200
        assert len(desc_res.json()["candidates"]) >= 1

        # 5) Generate 18-component pure Mofang HTML and save to draft
        gen_res = client.post(
            "/api/mofang/generate",
            json={
                "draft_id": draft_id,
                "theme_id": "yuelu-zaowu",
                "palette_mode": "theme",
                "save_to_draft": True,
            },
        )
        assert gen_res.status_code == 200, gen_res.text
        g_data = gen_res.json()
        assert g_data["saved"] is True
        assert g_data["layout"]["engine"] == "mofang_full"
        html_out = g_data["html"]
        assert "<style" not in html_out.lower()
        assert "data-mf-block=" in html_out
        assert "健康告知" in html_out
        assert "免赔额" in html_out
        assert "第一步" in html_out
        assert "院外购药能报吗" in html_out

        # 6) Verify WeChat draft bridge consumes saved mofang_full HTML seamlessly
        bridged = render_wechat_html(
            "fallback body",
            image_urls=["https://mmbiz.qpic.cn/demo.png"],
            layout_config=g_data["layout"],
        )
        assert "健康告知" in bridged
        assert "#b8623a" in bridged.lower()


def test_wechat_schedule_accepts_mofang_layout_and_compresses_oversized_images(tmp_path: Path):
    """WeChat schedule accepts mofang_full wechat_layout without 422, XSS is escaped, and >1MB images compress <=950KB."""
    from datetime import datetime, timezone
    import random
    from backend.app.operations.wechat_draft import _prepare_wechat_image

    # 1) XSS escaping in pure Mofang template HTML
    xss_html = render_wechat_html("导语：防止<script>alert(1)</script>注入。\n\n正文安全展示。", layout_config={"theme_id": "yuelu-zaowu"})
    assert "<script>" not in xss_html.lower()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in xss_html

    # 2) Oversized noisy PNG (>1MB) compresses <=950KB for WeChat uploadimg
    rng = random.Random(42)
    img = Image.frombytes("RGB", (1600, 900), rng.randbytes(1600 * 900 * 3))
    big_png = tmp_path / "封面测试.png"
    img.save(big_png, format="PNG")
    assert big_png.stat().st_size > 1_000_000
    fname, data, mime = _prepare_wechat_image(big_png, max_bytes=950_000)
    assert fname.endswith(".jpg") and mime == "image/jpeg"
    assert data.startswith(b"\xff\xd8\xff") and len(data) <= 950_000

    # 3) POST /api/schedules for 公众号 accepts mofang wechat_layout
    app = create_app(tmp_path / "sched_data")
    with TestClient(app) as client:
        _login_admin(client)
        ip = client.post("/api/ips", json={"name": "魔方排期IP", "positioning": "保险规划"}).json()
        acc = client.post("/api/ops/accounts/wechat", json={
            "nickname": "测试公众号",
            "app_id": "wx_test_mf_001",
            "app_secret": "wx_secret_mf_001",
            "certified": False,
            "verify": False,
        }).json()
        draft = client.post("/api/drafts", json={
            "ip_id": ip["id"],
            "title": "康乐一生癌症特药金说明",
            "skill": "gzh-writer",
            "body": "导语：核对条款责任。\n\n正文说明给付条件。",
            "fact_status": "none",
        }).json()
        assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": 1}).status_code == 200
        gen = client.post("/api/mofang/generate", json={
            "draft_id": draft["id"],
            "theme_id": "focus-red",
            "save_to_draft": True,
        })
        assert gen.status_code == 200, gen.text

        buf = BytesIO()
        Image.new("RGB", (600, 400), (40, 100, 160)).save(buf, format="PNG")
        assert client.post(
            "/api/assets",
            data={"draft_id": draft["id"], "draft_version": "1", "asset_type": "cover"},
            files={"file": ("cover.png", buf.getvalue(), "image/png")},
        ).status_code in (200, 201)

        sched = client.post("/api/schedules", json={
            "draft_id": draft["id"],
            "draft_version": 1,
            "platform": "公众号",
            "account_id": acc["id"],
            "mode": "draft",
            "schedule_mode": "immediate_draft",
            "schedule_owner": "server",
            "content_type": "wechat_draft",
            "planned_at": datetime.now(timezone.utc).isoformat(),
            "platform_options": {
                "need_open_comment": False,
                "theme_id": "focus-red",
                "wechat_layout": {"engine": "mofang_full", "theme_id": "focus-red"},
            },
        })
        assert sched.status_code in (200, 201), sched.text

