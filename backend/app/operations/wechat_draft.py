"""Official WeChat Official Account (公众号) REST API adapter.

Supports:
  - Credential & IP-whitelist connectivity verification (`stable_token` + `draft/count`)
  - Cover upload (`material/add_material?type=image`, auto-converting WebP -> PNG)
  - Body image upload (`media/uploadimg`) with automatic clean WeChat HTML layout
  - Draft creation (`draft/add`) -> `DRAFT_PUSHED`
  - Certified Official Account formal publishing (`freepublish/submit`) -> `PUBLISHING`
  - Publish status reconciliation (`freepublish/get`) -> `PUBLISHED` + public article URL
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import html
from io import BytesIO
import json
from pathlib import Path
import re

import httpx
from PIL import Image, ImageDraw, ImageFont

WECHAT_API_BASE = "https://api.weixin.qq.com"

_WECHAT_ERR_HINTS = {
    40001: "AppSecret 无效或凭证已过期，请核对公众号基本配置中的 AppSecret",
    40007: "公众号封面或媒体素材 media_id 无效（微信草稿箱要求每条图文均具备有效的永久封面素材），请检查封面图后重试",
    40013: "AppID 无效，请核对公众号基本配置中的 AppID",
    40125: "AppSecret 无效，请核对公众号基本配置中的 AppSecret",
    40164: "服务器出口 IP 未加入微信公众平台 IP 白名单",
    45009: "今日公众号接口调用次数已达上限，请明日重试",
    45007: "正文或标题长度超过微信公众号限制",
    48001: "当前公众号无此接口权限（未认证订阅号仅支持推送草稿箱，无法调用正式发表接口）",
    53500: "当前公众号发布功能已被微信封禁，请前往公众平台后台查看",
    53501: "今日公众号发布次数已达上限",
    53502: "无效的草稿 media_id，请重新推送草稿后再发表",
}

_PUBLISH_FAIL_REASONS = {
    2: "原创校验未通过",
    3: "常规发布失败",
    4: "微信平台审核不通过",
    5: "发布成功后被作者删除",
    6: "发布成功后被系统封禁",
}


@dataclass(frozen=True)
class WechatVerifyResult:
    ok: bool
    draft_count: int | None = None
    error_message: str | None = None
    ip_hint: str | None = None


@dataclass(frozen=True)
class WechatDraftResult:
    ok: bool
    mode: str  # official_api | manual_draft
    media_id: str | None = None
    publish_id: str | None = None
    published_state: str = "draft"  # draft | submitted
    uploaded_body_images: int = 0
    auto_cover_count: int = 0
    warning_message: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class WechatPublishResult:
    ok: bool
    publish_id: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class WechatPublishStatusResult:
    ok: bool
    status: str  # published | publishing | failed
    article_url: str | None = None
    article_id: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class WechatStatsResult:
    ok: bool
    fans_total: int | None = None
    likes: int | None = None
    favorites: int | None = None
    daily: list[dict] = field(default_factory=list)
    unauthorized: bool = False
    error_message: str | None = None


@dataclass(frozen=True)
class WechatPostsResult:
    ok: bool
    items: list[dict] = field(default_factory=list)
    unauthorized: bool = False
    error_message: str | None = None


def _extract_ip_from_errmsg(errmsg: str) -> str | None:
    m = re.search(r"invalid ip\s+([0-9a-fA-F:.]+)", errmsg or "")
    return m.group(1) if m else None


def _sanitize_error(msg: str, secrets: tuple[str, ...] = ()) -> str:
    clean = str(msg or "未知错误")
    for sec in secrets:
        if sec and len(sec) >= 4:
            clean = clean.replace(sec, "***")
    clean = re.sub(r"access_token=[^&\s\"']+", "access_token=***", clean)
    return clean


def _format_wx_error(prefix: str, data: dict, secrets: tuple[str, ...] = ()) -> tuple[str, str | None]:
    code = data.get("errcode")
    errmsg = str(data.get("errmsg") or "未知错误")
    ip_hint = _extract_ip_from_errmsg(errmsg)
    hint = _WECHAT_ERR_HINTS.get(int(code)) if isinstance(code, int) else None
    if code == 40164 and ip_hint:
        msg = f"{prefix}：服务器出口 IP（{ip_hint}）未加入微信公众平台 IP 白名单，请在「设置与开发 → 基本配置 → IP白名单」中添加该 IP"
    elif hint:
        msg = f"{prefix}：{hint}（errcode={code}）"
    elif code:
        msg = f"{prefix}：{_sanitize_error(errmsg, secrets)}（errcode={code}）"
    else:
        msg = f"{prefix}：{_sanitize_error(errmsg, secrets)}"
    return _sanitize_error(msg, secrets), ip_hint


def _prepare_wechat_image(path: Path, *, max_bytes: int | None = None) -> tuple[str, bytes, str]:
    """Read image file, convert WebP/unsupported formats, and compress if exceeding WeChat API limits."""
    raw = path.read_bytes()
    ext = path.suffix.lower()
    is_png = raw.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpeg = raw.startswith(b"\xff\xd8\xff")
    needs_compress = bool(max_bytes and len(raw) > max_bytes)
    if not needs_compress:
        if is_png:
            fname = path.name if ext == ".png" else f"{path.stem}.png"
            return fname, raw, "image/png"
        if is_jpeg:
            fname = path.name if ext in (".jpg", ".jpeg") else f"{path.stem}.jpg"
            return fname, raw, "image/jpeg"
    # Convert WebP / BMP / oversized images cleanly in memory so WeChat uploadimg (<=1MB) / add_material never fail
    try:
        with Image.open(BytesIO(raw)) as im:
            rgb = im.convert("RGB")
            if not needs_compress:
                buf = BytesIO()
                rgb.save(buf, format="PNG", optimize=True)
                data = buf.getvalue()
                if not max_bytes or len(data) <= max_bytes:
                    return f"{path.stem}.png", data, "image/png"
            limit = int(max_bytes or 950_000)
            cur = rgb
            best: bytes | None = None
            for _ in range(6):
                for quality in (88, 80, 72, 62):
                    buf = BytesIO()
                    cur.save(buf, format="JPEG", quality=quality, optimize=True)
                    data = buf.getvalue()
                    best = data
                    if len(data) <= limit:
                        return f"{path.stem}.jpg", data, "image/jpeg"
                w, h = cur.size
                if max(w, h) <= 480:
                    break
                cur = cur.resize((max(1, int(w * 0.78)), max(1, int(h * 0.78))), Image.Resampling.LANCZOS)
            if best is not None:
                return f"{path.stem}.jpg", best, "image/jpeg"
    except Exception:
        pass
    if is_jpeg:
        return (path.name if ext in (".jpg", ".jpeg") else f"{path.stem}.jpg"), raw, "image/jpeg"
    return (path.name if ext == ".png" else f"{path.stem}.png"), raw, "image/png"


def _get_stable_token(client: httpx.Client, app_id: str, app_secret: str) -> tuple[str | None, str | None, str | None]:
    tok_resp = client.post(
        f"{WECHAT_API_BASE}/cgi-bin/stable_token",
        json={
            "grant_type": "client_credential",
            "appid": app_id,
            "secret": app_secret,
            "force_refresh": False,
        },
    )
    try:
        from ..credits import record_provider_call
        record_provider_call(
            None,
            provider="wechat_official",
            endpoint="/cgi-bin/stable_token",
            http_status=tok_resp.status_code,
            action_key="non_billable_ops_wechat",
        )
    except Exception:
        pass
    tok_resp.raise_for_status()
    tok_data = tok_resp.json()
    access_token = tok_data.get("access_token")
    if not access_token:
        err, ip_hint = _format_wx_error("获取公众号 token 失败", tok_data, (app_secret,))
        return None, err, ip_hint
    return str(access_token), None, None


def _render_inline_md(escaped_text: str) -> str:
    """Apply safe inline bold formatting on ALREADY HTML-escaped text."""
    return re.sub(r"\*\*([^*]{1,80})\*\*", r'<strong style="color:#111827;font-weight:700;">\1</strong>', escaped_text)


_COVER_FONT_CANDIDATES = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
)


def _find_cjk_font_path() -> str | None:
    for cand in _COVER_FONT_CANDIDATES:
        if Path(cand).is_file():
            return cand
    for base in (Path("/usr/share/fonts"), Path("/usr/local/share/fonts")):
        if not base.is_dir():
            continue
        for pat in ("**/*CJK*.ttc", "**/*NotoSansSC*.otf", "**/*NotoSansSC*.ttf", "**/*wqy*.ttc"):
            hit = next(base.glob(pat), None)
            if hit and hit.is_file():
                return str(hit)
    return None


def _parse_hex_rgb(value: str | None, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    raw = str(value or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return fallback
    try:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
    except ValueError:
        return fallback


def _render_default_wechat_cover(
    title: str,
    *,
    layout_config: dict | None = None,
    author: str = "",
) -> tuple[str, bytes, str]:
    """Generate a clean 900x383 (2.35:1) editorial cover PNG matching the article's theme palette.

    WeChat `/cgi-bin/draft/add` strictly requires a permanent `thumb_media_id` on every `news` article;
    synthesizing a theme-matched cover prevents errcode=40007 when users push text-only drafts.
    """
    w, h = 900, 383
    pal = None
    if isinstance(layout_config, dict):
        pal = layout_config.get("palette") or layout_config.get("custom_palette")
    if not isinstance(pal, dict):
        pal = {}
    primary = _parse_hex_rgb(pal.get("primary"), (26, 122, 90))
    accent = _parse_hex_rgb(pal.get("accent"), (43, 174, 133))
    bg_outer = _parse_hex_rgb(pal.get("bg_outer"), (234, 243, 239))
    card_bg = _parse_hex_rgb(pal.get("bg_main"), (255, 255, 255))
    ink = _parse_hex_rgb(pal.get("text_main"), (31, 41, 55))

    img = Image.new("RGB", (w, h), bg_outer)
    draw = ImageDraw.Draw(img)

    # Outer soft frame + inner card (content stays well inside both 2.35:1 headline & central 1:1 share crop)
    pad = 22
    draw.rounded_rectangle((pad, pad, w - pad, h - pad), radius=18, fill=card_bg, outline=primary, width=2)
    draw.rectangle((pad + 2, pad + 2, w - pad - 2, pad + 14), fill=primary)
    draw.rectangle((pad + 2, pad + 14, w - pad - 2, pad + 18), fill=accent)

    font_path = _find_cjk_font_path()
    def _load_font(size: int):
        if font_path:
            try:
                return ImageFont.truetype(font_path, size)
            except OSError:
                pass
        return ImageFont.load_default()

    clean_title = re.sub(r"\s+", " ", (title or "精选专栏文章")).strip()[:44]
    title_font = _load_font(42 if len(clean_title) <= 22 else 36)
    tag_font = _load_font(20)

    # Wrap title to fit cleanly within central safe width (centered for 1:1 crop compatibility)
    max_text_w = 720
    lines: list[str] = []
    cur = ""
    for ch in clean_title:
        trial = cur + ch
        bbox = draw.textbbox((0, 0), trial, font=title_font)
        if cur and (bbox[2] - bbox[0]) > max_text_w:
            lines.append(cur)
            cur = ch
            if len(lines) >= 3:
                break
        else:
            cur = trial
    if cur and len(lines) < 3:
        lines.append(cur)
    if not lines:
        lines = ["精选专栏文章"]

    line_heights = []
    line_widths = []
    for ln in lines:
        bb = draw.textbbox((0, 0), ln, font=title_font)
        line_widths.append(bb[2] - bb[0])
        line_heights.append(max(44, bb[3] - bb[1]))
    gap = 14
    total_h = sum(line_heights) + gap * max(0, len(lines) - 1)
    y = max(pad + 54, (h - total_h) // 2 - 6)
    for ln, lw, lh in zip(lines, line_widths, line_heights):
        x = (w - lw) // 2
        draw.text((x, y), ln, fill=ink, font=title_font)
        y += lh + gap

    # Subtle accent bar + theme/author caption at bottom
    bar_w = 64
    bar_y = min(h - pad - 48, y + 8)
    draw.rounded_rectangle(((w - bar_w) // 2, bar_y, (w + bar_w) // 2, bar_y + 5), radius=3, fill=accent)
    theme_label = str((layout_config or {}).get("theme_name") or "").strip() if isinstance(layout_config, dict) else ""
    caption = " · ".join(part for part in ((author or "").strip()[:12], theme_label) if part) or "专栏精选"
    cbb = draw.textbbox((0, 0), caption, font=tag_font)
    cw = cbb[2] - cbb[0]
    draw.text(((w - cw) // 2, min(h - pad - 34, bar_y + 12)), caption, fill=primary, font=tag_font)

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return "default-cover.png", buf.getvalue(), "image/png"


def _compute_wechat_cover_crops(raw: bytes) -> tuple[str | None, str | None]:
    """Compute exact centered 2.35:1 (headline) and 1:1 (share/secondary) crop coordinates in [0,1].

    Guarantees aspect-ratio fidelity so WeChat never rejects with errcode 53401.
    """
    try:
        with Image.open(BytesIO(raw)) as im:
            w, h = im.size
    except Exception:
        return None, None
    if w < 200 or h < 200:
        return None, None

    def _box(target_ratio: float) -> str | None:
        cur_ratio = w / float(h)
        if cur_ratio >= target_ratio:
            y1, y2 = 0.0, 1.0
            fw = max(0.05, min(1.0, target_ratio / cur_ratio))
            x1 = (1.0 - fw) / 2.0
            x2 = x1 + fw
            if fw * w < 120:
                return None
        else:
            x1, x2 = 0.0, 1.0
            fh = max(0.05, min(1.0, cur_ratio / target_ratio))
            y1 = (1.0 - fh) / 2.0
            y2 = y1 + fh
            if fh * h < 85:
                return None
        return f"{x1:.6f}_{y1:.6f}_{x2:.6f}_{y2:.6f}"

    return _box(2.35), _box(1.0)


def _strip_plain_newspic_text(body: str) -> str:
    txt = re.sub(r"<[^>]+>", "", body or "")
    txt = re.sub(r"[#*`_~]+", "", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
    return txt[:1000]


def render_wechat_html(
    body: str,
    image_urls: list[str] | None = None,
    layout_config: dict | None = None,
    *,
    preview_mode: bool = False,
) -> str:
    """Render WeChat Official Account HTML strictly via standalone 42-魔方排版 (mofang_full)."""
    from ..mofang_skill import (
        DEFAULT_THEME_ID,
        apply_wechat_cdn_images_to_mofang_html,
        render_mofang_template_html,
        sanitize_wechat_html,
    )

    cfg = layout_config if isinstance(layout_config, dict) else {}
    if cfg.get("engine") == "mofang_full" and isinstance(cfg.get("html"), str) and cfg["html"].strip():
        saved_html = sanitize_wechat_html(cfg["html"])
        if not preview_mode:
            saved_html = apply_wechat_cdn_images_to_mofang_html(saved_html, image_urls)
        return saved_html

    rendered = render_mofang_template_html(
        body or "",
        palette=cfg.get("palette") if isinstance(cfg.get("palette"), dict) else (cfg.get("custom_palette") if isinstance(cfg.get("custom_palette"), dict) else None),
        theme_id=str(cfg.get("theme_id") or DEFAULT_THEME_ID),
        skeleton=cfg.get("skeleton") if isinstance(cfg.get("skeleton"), list) else None,
        image_urls=image_urls,
    )
    return str(rendered["html"])


def verify_official_account(*, app_id: str, app_secret: str) -> WechatVerifyResult:
    app_id = (app_id or "").strip()
    app_secret = (app_secret or "").strip()
    if not app_id or not app_secret:
        return WechatVerifyResult(ok=False, error_message="请填写微信公众号 AppID 和 AppSecret")
    try:
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
            access_token, err, ip_hint = _get_stable_token(client, app_id, app_secret)
            if not access_token:
                return WechatVerifyResult(ok=False, error_message=err, ip_hint=ip_hint)
            cnt_resp = client.get(
                f"{WECHAT_API_BASE}/cgi-bin/draft/count",
                params={"access_token": access_token},
            )
            cnt_resp.raise_for_status()
            cnt_data = cnt_resp.json()
            if cnt_data.get("errcode") and cnt_data.get("errcode") != 0:
                err_msg, ip_h = _format_wx_error("草稿箱权限校验失败", cnt_data, (app_secret, access_token))
                return WechatVerifyResult(ok=False, error_message=err_msg, ip_hint=ip_h)
            return WechatVerifyResult(ok=True, draft_count=int(cnt_data.get("total_count") or 0))
    except httpx.HTTPStatusError as exc:
        return WechatVerifyResult(ok=False, error_message=f"公众号接口返回 HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        return WechatVerifyResult(ok=False, error_message=f"公众号接口网络异常（{type(exc).__name__}）")
    except Exception as exc:
        return WechatVerifyResult(ok=False, error_message=f"公众号接口校验异常（{type(exc).__name__}）")


def _build_wechat_article_payload(
    client: httpx.Client,
    access_token: str,
    app_secret: str,
    *,
    title: str,
    body: str,
    cover_path: Path | None,
    author: str = "",
    body_image_paths: list[Path] | None = None,
    digest: str = "",
    content_source_url: str = "",
    need_open_comment: int = 0,
    only_fans_can_comment: int = 0,
    layout_config: dict | None = None,
    article_type: str = "news",
    blocks_assets: dict[str, Path] | None = None,
    auto_default_cover: bool = False,
) -> tuple[dict[str, object] | None, str | None, int, bool]:
    """Upload media assets and assemble one WeChat `draft/add` article dict (supports news & newspic)."""
    effective_type = "newspic" if str(article_type or "").strip().lower() == "newspic" else "news"
    if effective_type == "newspic":
        candidates: list[Path] = []
        seen_paths: set[str] = set()
        for p in ([cover_path] if cover_path else []) + list(body_image_paths or []):
            if p and p.is_file():
                key = str(p.resolve())
                if key not in seen_paths:
                    seen_paths.add(key)
                    candidates.append(p)
        if not candidates:
            return None, "小绿书图片消息至少需要 1 张图片素材", 0, False
        image_list: list[dict[str, str]] = []
        for img_path in candidates[:20]:
            fname, img_bytes, mime = _prepare_wechat_image(img_path, max_bytes=2 * 1024 * 1024)
            up_resp = client.post(
                f"{WECHAT_API_BASE}/cgi-bin/material/add_material",
                params={"type": "image", "access_token": access_token},
                files={"media": (fname, img_bytes, mime)},
            )
            up_resp.raise_for_status()
            up_data = up_resp.json()
            mid = str(up_data.get("media_id") or "")
            if not mid:
                err_msg, _ = _format_wx_error("上传小绿书图片素材失败", up_data, (app_secret, access_token))
                return None, err_msg, 0, False
            image_list.append({"image_media_id": mid})
        article: dict[str, object] = {
            "article_type": "newspic",
            "title": (title or "未命名图文").strip()[:32],
            "content": _strip_plain_newspic_text(body),
            "need_open_comment": 1 if need_open_comment else 0,
            "only_fans_can_comment": 1 if only_fans_can_comment else 0,
            "image_info": {"image_list": image_list},
        }
        return article, None, len(image_list), False

    # Standard long-form WeChat article (`news`)
    effective_cover = cover_path if (cover_path and cover_path.is_file()) else None
    # Fallback 1: if no explicit cover was attached, look for the first valid image asset in layout blocks
    if effective_cover is None and isinstance(layout_config, dict) and blocks_assets:
        for blk in (layout_config.get("blocks") or []):
            if not isinstance(blk, dict):
                continue
            btype = str(blk.get("type") or "").lower()
            cand_ids: list[str] = []
            if btype == "image" and blk.get("asset_id"):
                cand_ids.append(str(blk["asset_id"]).strip())
            elif btype == "swipe_gallery" and isinstance(blk.get("asset_ids"), list):
                cand_ids.extend(str(gid or "").strip() for gid in blk["asset_ids"])
            for cid in cand_ids:
                cp = blocks_assets.get(cid)
                if cp and cp.is_file():
                    effective_cover = cp
                    break
            if effective_cover is not None:
                break

    thumb_media_id = ""
    crop_235: str | None = None
    crop_11: str | None = None
    used_auto_cover = False
    cover_payload: tuple[str, bytes, str] | None = None
    if effective_cover is not None:
        cover_payload = _prepare_wechat_image(effective_cover, max_bytes=2 * 1024 * 1024)
    elif auto_default_cover:
        cover_payload = _render_default_wechat_cover(title, layout_config=layout_config, author=author)
        used_auto_cover = True

    if cover_payload is not None:
        fname, img_bytes, mime = cover_payload
        crop_235, crop_11 = _compute_wechat_cover_crops(img_bytes)
        up_resp = client.post(
            f"{WECHAT_API_BASE}/cgi-bin/material/add_material",
            params={"type": "image", "access_token": access_token},
            files={"media": (fname, img_bytes, mime)},
        )
        up_resp.raise_for_status()
        up_data = up_resp.json()
        thumb_media_id = str(up_data.get("media_id") or "")
        if not thumb_media_id:
            err_msg, _ = _format_wx_error("上传公众号封面素材失败", up_data, (app_secret, access_token))
            return None, err_msg, 0, False

    def _upload_body_img(img_path: Path) -> tuple[str | None, str | None]:
        fname, img_bytes, mime = _prepare_wechat_image(img_path, max_bytes=950_000)
        img_resp = client.post(
            f"{WECHAT_API_BASE}/cgi-bin/media/uploadimg",
            params={"access_token": access_token},
            files={"media": (fname, img_bytes, mime)},
        )
        img_resp.raise_for_status()
        img_data = img_resp.json()
        cdn_url = str(img_data.get("url") or "").strip()
        if not cdn_url:
            err_msg, _ = _format_wx_error("上传公众号正文配图失败", img_data, (app_secret, access_token))
            return None, err_msg
        return cdn_url, None

    resolved_layout = dict(layout_config) if isinstance(layout_config, dict) else {}
    raw_blocks = resolved_layout.get("blocks")
    uploaded_img_count = 0
    has_explicit_images = False
    if isinstance(raw_blocks, list) and raw_blocks:
        resolved_blocks: list[dict] = []
        asset_map = blocks_assets or {}
        uploaded_cache: dict[str, str] = {}
        for blk in raw_blocks:
            if not isinstance(blk, dict):
                continue
            item = dict(blk)
            btype = str(item.get("type") or "").lower()
            aid = str(item.get("asset_id") or "").strip()
            if btype == "image":
                has_explicit_images = True
                if aid and aid in asset_map and asset_map[aid].is_file():
                    if aid not in uploaded_cache:
                        cdn_url, err = _upload_body_img(asset_map[aid])
                        if err:
                            return None, err, uploaded_img_count, False
                        uploaded_cache[aid] = cdn_url or ""
                        uploaded_img_count += 1
                    item["url"] = uploaded_cache[aid]
            elif btype == "miniprogram" and item.get("mode") == "card" and aid and aid in asset_map and asset_map[aid].is_file():
                if aid not in uploaded_cache:
                    cdn_url, err = _upload_body_img(asset_map[aid])
                    if err:
                        return None, err, uploaded_img_count, False
                    uploaded_cache[aid] = cdn_url or ""
                    uploaded_img_count += 1
                item["image_url"] = uploaded_cache[aid]
            elif btype == "video" and item.get("source") == "asset" and aid and aid in asset_map and asset_map[aid].is_file():
                vpath = asset_map[aid]
                v_title = str(item.get("title") or title or "讲解视频")[:30]
                v_desc = json.dumps({"title": v_title, "introduction": v_title}, ensure_ascii=False)
                v_resp = client.post(
                    f"{WECHAT_API_BASE}/cgi-bin/material/add_material",
                    params={"type": "video", "access_token": access_token},
                    files={"media": (f"{vpath.stem}.mp4", vpath.read_bytes(), "video/mp4")},
                    data={"description": v_desc},
                )
                v_resp.raise_for_status()
                v_data = v_resp.json()
                vmid = str(v_data.get("media_id") or "").strip()
                if not vmid:
                    err_msg, _ = _format_wx_error("上传公众号正文视频素材失败", v_data, (app_secret, access_token))
                    return None, err_msg, uploaded_img_count, False
                item["video_media_id"] = vmid
            elif btype == "swipe_gallery":
                gal_urls: list[str] = []
                for gid in (item.get("asset_ids") or []):
                    gaid = str(gid or "").strip()
                    if not gaid or gaid not in asset_map or not asset_map[gaid].is_file():
                        continue
                    if gaid not in uploaded_cache:
                        cdn_url, err = _upload_body_img(asset_map[gaid])
                        if err:
                            return None, err, uploaded_img_count, False
                        uploaded_cache[gaid] = cdn_url or ""
                        uploaded_img_count += 1
                    if uploaded_cache[gaid]:
                        gal_urls.append(uploaded_cache[gaid])
                if gal_urls:
                    item["urls"] = gal_urls
                    has_explicit_images = True
            resolved_blocks.append(item)
        resolved_layout["blocks"] = resolved_blocks

    body_urls: list[str] = []
    if not has_explicit_images:
        for img_path in (body_image_paths or []):
            if not img_path or not img_path.is_file():
                continue
            cdn_url, err = _upload_body_img(img_path)
            if err:
                return None, err, uploaded_img_count, False
            if cdn_url:
                body_urls.append(cdn_url)
                uploaded_img_count += 1

    html_content = render_wechat_html(body, body_urls, layout_config=resolved_layout, preview_mode=False)
    clean_digest = (digest or "").strip() or re.sub(r"\s+", " ", (body or "")).strip()[:120]
    article = {
        "article_type": "news",
        "title": (title or "未命名草稿").strip()[:64],
        "author": (author or "").strip()[:8],
        "digest": clean_digest[:120],
        "content": html_content,
        "need_open_comment": 1 if need_open_comment else 0,
        "only_fans_can_comment": 1 if only_fans_can_comment else 0,
    }
    if content_source_url and content_source_url.strip().startswith(("http://", "https://")):
        article["content_source_url"] = content_source_url.strip()[:500]
    if thumb_media_id:
        article["thumb_media_id"] = thumb_media_id
        if crop_235:
            article["pic_crop_235_1"] = crop_235
        if crop_11:
            article["pic_crop_1_1"] = crop_11
    return article, None, uploaded_img_count, used_auto_cover


def push_official_account_draft(
    *,
    app_id: str,
    app_secret: str,
    title: str,
    body: str,
    cover_path: Path | None,
    author: str = "",
    body_image_paths: list[Path] | None = None,
    digest: str = "",
    content_source_url: str = "",
    need_open_comment: int = 0,
    only_fans_can_comment: int = 0,
    auto_publish: bool = False,
    layout_config: dict | None = None,
    article_type: str = "news",
    blocks_assets: dict[str, Path] | None = None,
    extra_articles: list[dict] | None = None,
    auto_default_cover: bool = False,
) -> WechatDraftResult:
    app_id = (app_id or "").strip()
    app_secret = (app_secret or "").strip()
    if not app_id or not app_secret:
        return WechatDraftResult(
            ok=True,
            mode="manual_draft",
            media_id=None,
            error_message=None,
        )

    access_token = ""
    try:
        with httpx.Client(timeout=30, follow_redirects=False, trust_env=False) as client:
            token, err, _ = _get_stable_token(client, app_id, app_secret)
            if not token:
                return WechatDraftResult(ok=False, mode="official_api", error_message=err)
            access_token = token

            primary_article, err, total_imgs, primary_auto_cover = _build_wechat_article_payload(
                client,
                access_token,
                app_secret,
                title=title,
                body=body,
                cover_path=cover_path,
                author=author,
                body_image_paths=body_image_paths,
                digest=digest,
                content_source_url=content_source_url,
                need_open_comment=need_open_comment,
                only_fans_can_comment=only_fans_can_comment,
                layout_config=layout_config,
                article_type=article_type,
                blocks_assets=blocks_assets,
                auto_default_cover=auto_default_cover,
            )
            if err or not primary_article:
                return WechatDraftResult(ok=False, mode="official_api", error_message=err or "构造公众号草稿失败")

            auto_cover_count = 1 if primary_auto_cover else 0
            articles_payload: list[dict[str, object]] = [primary_article]
            if primary_article.get("article_type") != "newspic" and extra_articles:
                for extra in extra_articles[:7]:
                    if not isinstance(extra, dict):
                        continue
                    sub_art, sub_err, sub_imgs, sub_auto_cover = _build_wechat_article_payload(
                        client,
                        access_token,
                        app_secret,
                        title=str(extra.get("title") or ""),
                        body=str(extra.get("body") or ""),
                        cover_path=extra.get("cover_path"),
                        author=str(extra.get("author") or author),
                        body_image_paths=extra.get("body_image_paths"),
                        digest="",
                        content_source_url=str(extra.get("content_source_url") or ""),
                        need_open_comment=need_open_comment,
                        only_fans_can_comment=only_fans_can_comment,
                        layout_config=extra.get("layout_config"),
                        article_type="news",
                        blocks_assets=extra.get("blocks_assets"),
                        auto_default_cover=auto_default_cover,
                    )
                    if sub_err or not sub_art:
                        return WechatDraftResult(ok=False, mode="official_api", error_message=sub_err or "构造次条草稿失败")
                    articles_payload.append(sub_art)
                    total_imgs += sub_imgs
                    if sub_auto_cover:
                        auto_cover_count += 1
                if len(articles_payload) > 1:
                    articles_payload[0]["digest"] = ""

            draft_resp = client.post(
                f"{WECHAT_API_BASE}/cgi-bin/draft/add",
                params={"access_token": access_token},
                content=json.dumps({"articles": articles_payload}, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
            draft_resp.raise_for_status()
            draft_data = draft_resp.json()
            media_id = str(draft_data.get("media_id") or "")
            if not media_id:
                err_msg, _ = _format_wx_error("推送公众号草稿箱失败", draft_data, (app_secret, access_token))
                return WechatDraftResult(ok=False, mode="official_api", error_message=err_msg)

            # 4. Optionally trigger formal freepublish/submit for certified Official Accounts
            if auto_publish:
                pub_resp = client.post(
                    f"{WECHAT_API_BASE}/cgi-bin/freepublish/submit",
                    params={"access_token": access_token},
                    json={"media_id": media_id},
                )
                pub_resp.raise_for_status()
                pub_data = pub_resp.json()
                publish_id = str(pub_data.get("publish_id") or "")
                if publish_id and (not pub_data.get("errcode") or pub_data.get("errcode") == 0):
                    return WechatDraftResult(
                        ok=True,
                        mode="official_api",
                        media_id=media_id,
                        publish_id=publish_id,
                        published_state="submitted",
                        uploaded_body_images=total_imgs,
                        auto_cover_count=auto_cover_count,
                    )
                warn_msg, _ = _format_wx_error("草稿已入箱，但自动正式发表未成功", pub_data, (app_secret, access_token))
                return WechatDraftResult(
                    ok=True,
                    mode="official_api",
                    media_id=media_id,
                    publish_id=None,
                    published_state="draft",
                    uploaded_body_images=total_imgs,
                    auto_cover_count=auto_cover_count,
                    warning_message=warn_msg,
                )

            return WechatDraftResult(
                ok=True,
                mode="official_api",
                media_id=media_id,
                published_state="draft",
                uploaded_body_images=total_imgs,
                auto_cover_count=auto_cover_count,
            )
    except httpx.HTTPStatusError as exc:
        return WechatDraftResult(
            ok=False,
            mode="official_api",
            error_message=f"公众号接口返回 HTTP {exc.response.status_code}",
        )
    except httpx.HTTPError as exc:
        return WechatDraftResult(
            ok=False,
            mode="official_api",
            error_message=f"公众号接口网络异常（{type(exc).__name__}）",
        )
    except Exception as exc:
        return WechatDraftResult(
            ok=False,
            mode="official_api",
            error_message=_sanitize_error(f"公众号接口调用异常（{type(exc).__name__}）", (app_secret, access_token)),
        )


def submit_official_account_publish(
    *,
    app_id: str,
    app_secret: str,
    media_id: str,
) -> WechatPublishResult:
    app_id = (app_id or "").strip()
    app_secret = (app_secret or "").strip()
    media_id = (media_id or "").strip()
    if not app_id or not app_secret:
        return WechatPublishResult(ok=False, error_message="未配置微信公众号 AppID/AppSecret，请先在「账号与授权」或「系统设置」配置")
    if not media_id:
        return WechatPublishResult(ok=False, error_message="缺少公众号草稿 media_id")
    access_token = ""
    try:
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
            token, err, _ = _get_stable_token(client, app_id, app_secret)
            if not token:
                return WechatPublishResult(ok=False, error_message=err)
            access_token = token
            resp = client.post(
                f"{WECHAT_API_BASE}/cgi-bin/freepublish/submit",
                params={"access_token": access_token},
                json={"media_id": media_id},
            )
            resp.raise_for_status()
            data = resp.json()
            publish_id = str(data.get("publish_id") or "")
            if publish_id and (not data.get("errcode") or data.get("errcode") == 0):
                return WechatPublishResult(ok=True, publish_id=publish_id)
            err_msg, _ = _format_wx_error("公众号正式发表失败", data, (app_secret, access_token))
            return WechatPublishResult(ok=False, error_message=err_msg)
    except httpx.HTTPStatusError as exc:
        return WechatPublishResult(ok=False, error_message=f"公众号正式发表接口返回 HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        return WechatPublishResult(ok=False, error_message=f"公众号正式发表网络异常（{type(exc).__name__}）")
    except Exception as exc:
        return WechatPublishResult(
            ok=False,
            error_message=_sanitize_error(f"公众号正式发表异常（{type(exc).__name__}）", (app_secret, access_token)),
        )


def get_official_account_publish_status(
    *,
    app_id: str,
    app_secret: str,
    publish_id: str,
) -> WechatPublishStatusResult:
    app_id = (app_id or "").strip()
    app_secret = (app_secret or "").strip()
    publish_id = (publish_id or "").strip()
    if not app_id or not app_secret or not publish_id:
        return WechatPublishStatusResult(ok=False, status="failed", error_message="缺少微信公众号凭证或 publish_id")
    access_token = ""
    try:
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
            token, err, _ = _get_stable_token(client, app_id, app_secret)
            if not token:
                return WechatPublishStatusResult(ok=False, status="failed", error_message=err)
            access_token = token
            resp = client.post(
                f"{WECHAT_API_BASE}/cgi-bin/freepublish/get",
                params={"access_token": access_token},
                json={"publish_id": publish_id},
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errcode") and data.get("errcode") != 0:
                err_msg, _ = _format_wx_error("查询公众号发表状态失败", data, (app_secret, access_token))
                return WechatPublishStatusResult(ok=False, status="failed", error_message=err_msg)
            p_status = int(data.get("publish_status", 1))
            if p_status == 0:
                article_id = str(data.get("article_id") or "")
                items = (data.get("article_detail") or {}).get("item") or []
                article_url = str(items[0].get("article_url") or "").strip() if items and isinstance(items[0], dict) else ""
                return WechatPublishStatusResult(
                    ok=True,
                    status="published",
                    article_url=article_url or None,
                    article_id=article_id or None,
                )
            if p_status == 1:
                return WechatPublishStatusResult(ok=True, status="publishing")
            reason = _PUBLISH_FAIL_REASONS.get(p_status, f"发表未通过（状态码 {p_status}）")
            return WechatPublishStatusResult(ok=True, status="failed", error_message=reason)
    except httpx.HTTPStatusError as exc:
        return WechatPublishStatusResult(ok=False, status="failed", error_message=f"查询发表状态返回 HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        return WechatPublishStatusResult(ok=False, status="failed", error_message=f"查询发表状态网络异常（{type(exc).__name__}）")
    except Exception as exc:
        return WechatPublishStatusResult(
            ok=False,
            status="failed",
            error_message=_sanitize_error(f"查询发表状态异常（{type(exc).__name__}）", (app_secret, access_token)),
        )


def fetch_official_account_stats(*, app_id: str, app_secret: str) -> WechatStatsResult:
    """Fetch follower and article summary metrics via Official WeChat REST API."""
    app_id = (app_id or "").strip()
    app_secret = (app_secret or "").strip()
    if not app_id or not app_secret:
        return WechatStatsResult(ok=False, error_message="尚未配置微信公众号 AppID 与 AppSecret")
    access_token = ""
    try:
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
            token, err, _ = _get_stable_token(client, app_id, app_secret)
            if not token:
                return WechatStatsResult(ok=False, error_message=err)
            access_token = token

            tz_bj = timezone(timedelta(hours=8))
            yesterday = (datetime.now(tz_bj) - timedelta(days=1)).date()
            begin_str = (yesterday - timedelta(days=6)).isoformat()
            end_str = yesterday.isoformat()

            daily_map: dict[str, dict] = {}
            fans_total: int | None = None
            likes_sum: int | None = None
            fav_sum: int | None = None
            got_any = False
            saw_unauth = False
            last_err: str | None = None

            # 1. Cumulative follower count (up to 7-day range)
            r_cum = client.post(
                f"{WECHAT_API_BASE}/datacube/getusercumulate",
                params={"access_token": access_token},
                json={"begin_date": begin_str, "end_date": end_str},
            )
            r_cum.raise_for_status()
            d_cum = r_cum.json()
            if not d_cum.get("errcode"):
                got_any = True
                for item in d_cum.get("list") or []:
                    ref = str(item.get("ref_date") or "")[:10]
                    val = item.get("cumulate_user")
                    if isinstance(val, (int, float)):
                        fans_total = int(val)
                        if ref:
                            daily_map.setdefault(ref, {"date": ref})["fansTotal"] = int(val)
            elif int(d_cum.get("errcode") or 0) == 48001:
                saw_unauth = True
            else:
                last_err, _ = _format_wx_error("读取粉丝统计失败", d_cum, (app_secret, access_token))

            # 2. Daily new followers
            r_sum = client.post(
                f"{WECHAT_API_BASE}/datacube/getusersummary",
                params={"access_token": access_token},
                json={"begin_date": begin_str, "end_date": end_str},
            )
            r_sum.raise_for_status()
            d_sum = r_sum.json()
            if not d_sum.get("errcode"):
                got_any = True
                for item in d_sum.get("list") or []:
                    ref = str(item.get("ref_date") or "")[:10]
                    if not ref:
                        continue
                    slot = daily_map.setdefault(ref, {"date": ref})
                    slot["fansAdd"] = int(slot.get("fansAdd") or 0) + int(item.get("new_user") or 0)
            elif int(d_sum.get("errcode") or 0) == 48001:
                saw_unauth = True

            # 3. Yesterday article daily summary (API supports max 1-day range)
            r_art = client.post(
                f"{WECHAT_API_BASE}/datacube/getarticlesummary",
                params={"access_token": access_token},
                json={"begin_date": end_str, "end_date": end_str},
            )
            r_art.raise_for_status()
            d_art = r_art.json()
            if not d_art.get("errcode"):
                got_any = True
                l_acc = 0
                f_acc = 0
                for item in d_art.get("list") or []:
                    ref = str(item.get("ref_date") or end_str)[:10]
                    slot = daily_map.setdefault(ref, {"date": ref})
                    slot["view"] = int(slot.get("view") or 0) + int(item.get("int_page_read_count") or 0)
                    slot["like"] = int(slot.get("like") or 0) + int(item.get("like_num") or 0)
                    slot["forward"] = int(slot.get("forward") or 0) + int(item.get("share_count") or 0)
                    slot["favorite"] = int(slot.get("favorite") or 0) + int(item.get("add_to_fav_count") or 0)
                    l_acc += int(item.get("like_num") or 0)
                    f_acc += int(item.get("add_to_fav_count") or 0)
                if d_art.get("list"):
                    likes_sum = l_acc
                    fav_sum = f_acc
            elif int(d_art.get("errcode") or 0) == 48001:
                saw_unauth = True

            # 4. Fallback to /cgi-bin/user/get total count if datacube unavailable
            if fans_total is None:
                r_usr = client.get(
                    f"{WECHAT_API_BASE}/cgi-bin/user/get",
                    params={"access_token": access_token},
                )
                r_usr.raise_for_status()
                d_usr = r_usr.json()
                if not d_usr.get("errcode") and isinstance(d_usr.get("total"), (int, float)):
                    fans_total = int(d_usr["total"])
                    got_any = True
                elif int(d_usr.get("errcode") or 0) == 48001:
                    saw_unauth = True

            if got_any:
                daily = [daily_map[k] for k in sorted(daily_map.keys())]
                return WechatStatsResult(
                    ok=True,
                    fans_total=fans_total,
                    likes=likes_sum,
                    favorites=fav_sum,
                    daily=daily,
                )
            if saw_unauth:
                return WechatStatsResult(
                    ok=False,
                    unauthorized=True,
                    error_message="当前公众号为未认证订阅号，微信官方 API 未开放粉丝与阅读统计接口（errcode=48001）。如需自动同步统计数据，可使用已认证公众号，或在本机执行端登录该公众号后再同步。",
                )
            return WechatStatsResult(ok=False, error_message=last_err or "读取公众号统计失败")
    except httpx.HTTPStatusError as exc:
        return WechatStatsResult(ok=False, error_message=f"公众号统计接口返回 HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        return WechatStatsResult(ok=False, error_message=f"公众号统计接口网络异常（{type(exc).__name__}）")
    except Exception as exc:
        return WechatStatsResult(
            ok=False,
            error_message=_sanitize_error(f"公众号统计接口异常（{type(exc).__name__}）", (app_secret, access_token)),
        )


def fetch_official_account_posts(*, app_id: str, app_secret: str, limit: int = 20) -> WechatPostsResult:
    """Fetch published articles via Official WeChat REST API (`freepublish/batchget`)."""
    app_id = (app_id or "").strip()
    app_secret = (app_secret or "").strip()
    if not app_id or not app_secret:
        return WechatPostsResult(ok=False, error_message="尚未配置微信公众号 AppID 与 AppSecret")
    access_token = ""
    try:
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
            token, err, _ = _get_stable_token(client, app_id, app_secret)
            if not token:
                return WechatPostsResult(ok=False, error_message=err)
            access_token = token
            resp = client.post(
                f"{WECHAT_API_BASE}/cgi-bin/freepublish/batchget",
                params={"access_token": access_token},
                json={"offset": 0, "count": max(1, min(int(limit or 20), 20)), "no_content": 1},
            )
            resp.raise_for_status()
            data = resp.json()
            code = int(data.get("errcode") or 0)
            if code == 48001:
                return WechatPostsResult(
                    ok=False,
                    unauthorized=True,
                    error_message="当前公众号为未认证订阅号，微信官方 API 未开放已发布作品拉取接口（errcode=48001）。可在「发布任务」点击「确认群发链接」手动登记已发文章，或在本机执行端登录该公众号后再同步。",
                )
            if code != 0:
                err_msg, _ = _format_wx_error("拉取公众号已发布文章失败", data, (app_secret, access_token))
                return WechatPostsResult(ok=False, error_message=err_msg)

            out: list[dict] = []
            for entry in data.get("item") or []:
                if not isinstance(entry, dict):
                    continue
                art_id = str(entry.get("article_id") or "").strip()
                upd_ts = entry.get("update_time")
                post_time_utc = None
                if isinstance(upd_ts, (int, float)) and upd_ts > 0:
                    post_time_utc = datetime.fromtimestamp(int(upd_ts), tz=timezone.utc).isoformat()
                news_items = (entry.get("content") or {}).get("news_item") or []
                for idx, news in enumerate(news_items, start=1):
                    if not isinstance(news, dict):
                        continue
                    title = str(news.get("title") or "").strip()
                    url = str(news.get("url") or "").strip()
                    pid = f"{art_id}_{idx}" if art_id else (url or f"wx_{idx}")
                    out.append({
                        "postId": pid,
                        "title": title,
                        "url": url,
                        "postTime": post_time_utc,
                        "publishStatus": "published",
                    })
            return WechatPostsResult(ok=True, items=out)
    except httpx.HTTPStatusError as exc:
        return WechatPostsResult(ok=False, error_message=f"拉取公众号作品返回 HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        return WechatPostsResult(ok=False, error_message=f"拉取公众号作品网络异常（{type(exc).__name__}）")
    except Exception as exc:
        return WechatPostsResult(
            ok=False,
            error_message=_sanitize_error(f"拉取公众号作品异常（{type(exc).__name__}）", (app_secret, access_token)),
        )
