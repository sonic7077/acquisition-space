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
from pathlib import Path
import re

import httpx
from PIL import Image

WECHAT_API_BASE = "https://api.weixin.qq.com"

_WECHAT_ERR_HINTS = {
    40001: "AppSecret 无效或凭证已过期，请核对公众号基本配置中的 AppSecret",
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


def _prepare_wechat_image(path: Path) -> tuple[str, bytes, str]:
    """Read image file and convert WebP/unsupported formats to PNG for WeChat API compatibility."""
    raw = path.read_bytes()
    ext = path.suffix.lower()
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        fname = path.name if ext == ".png" else f"{path.stem}.png"
        return fname, raw, "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        fname = path.name if ext in (".jpg", ".jpeg") else f"{path.stem}.jpg"
        return fname, raw, "image/jpeg"
    # Convert WebP / BMP / other formats cleanly to PNG in memory
    try:
        with Image.open(BytesIO(raw)) as im:
            buf = BytesIO()
            im.convert("RGB").save(buf, format="PNG", optimize=True)
            return f"{path.stem}.png", buf.getvalue(), "image/png"
    except Exception:
        return (path.name if ext in (".png", ".jpg", ".jpeg") else f"{path.stem}.png"), raw, "image/png"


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


def render_wechat_html(body: str, image_urls: list[str] | None = None) -> str:
    """Convert plain/markdown draft copy + uploaded WeChat CDN image URLs into clean mobile HTML.

    All user text is HTML-escaped BEFORE wrapping in inline-styled WeChat tags.
    """
    urls = [u for u in (image_urls or []) if isinstance(u, str) and u.startswith(("http://", "https://"))]
    blocks: list[str] = []
    raw_lines = [ln.strip() for ln in (body or "").splitlines() if ln.strip()]

    for line in raw_lines:
        if line.startswith("### "):
            txt = _render_inline_md(html.escape(line[4:].strip()))
            blocks.append(
                f'<h3 style="margin:22px 0 10px;font-size:17px;font-weight:700;color:#111827;line-height:1.5;">{txt}</h3>'
            )
        elif line.startswith("## "):
            txt = _render_inline_md(html.escape(line[3:].strip()))
            blocks.append(
                f'<h2 style="margin:26px 0 12px;padding-left:10px;border-left:4px solid #2563eb;'
                f'font-size:18px;font-weight:700;color:#0f172a;line-height:1.45;">{txt}</h2>'
            )
        elif line.startswith("# "):
            txt = _render_inline_md(html.escape(line[2:].strip()))
            blocks.append(
                f'<h2 style="margin:26px 0 12px;padding-left:10px;border-left:4px solid #2563eb;'
                f'font-size:19px;font-weight:700;color:#0f172a;line-height:1.45;">{txt}</h2>'
            )
        elif line.startswith("> "):
            txt = _render_inline_md(html.escape(line[2:].strip()))
            blocks.append(
                f'<blockquote style="margin:16px 0;padding:12px 14px;background:#f8fafc;'
                f'border-left:3px solid #94a3b8;color:#334155;font-size:15px;line-height:1.75;">{txt}</blockquote>'
            )
        elif re.match(r"^(?:[一二三四五六七八九十]+[、.．]|第[一二三四五六七八九十0-9]+[步点条项部分])", line) and len(line) <= 28:
            txt = _render_inline_md(html.escape(line))
            blocks.append(
                f'<h2 style="margin:24px 0 10px;padding-left:10px;border-left:4px solid #2563eb;'
                f'font-size:18px;font-weight:700;color:#0f172a;line-height:1.45;">{txt}</h2>'
            )
        elif re.match(r"^[-*•·]\s+", line):
            txt = _render_inline_md(html.escape(re.sub(r"^[-*•·]\s+", "", line)))
            blocks.append(
                f'<p style="margin:10px 0;padding-left:12px;font-size:16px;color:#1f2937;line-height:1.8;">• {txt}</p>'
            )
        else:
            txt = _render_inline_md(html.escape(line))
            blocks.append(
                f'<p style="margin:14px 0;font-size:16px;color:#1f2937;line-height:1.85;letter-spacing:0.3px;">{txt}</p>'
            )

    if not blocks:
        blocks.append("<p></p>")

    if urls:
        # Interleave uploaded body images evenly across the article paragraphs
        n_blocks = len(blocks)
        n_imgs = len(urls)
        step = max(1, n_blocks // (n_imgs + 1))
        merged: list[str] = []
        img_idx = 0
        for idx, blk in enumerate(blocks, start=1):
            merged.append(blk)
            if img_idx < n_imgs and idx % step == 0 and idx < n_blocks:
                safe_url = html.escape(urls[img_idx], quote=True)
                merged.append(
                    f'<p style="margin:20px 0;text-align:center;">'
                    f'<img src="{safe_url}" style="max-width:100%;height:auto;border-radius:8px;display:block;margin:0 auto;" />'
                    f'</p>'
                )
                img_idx += 1
        while img_idx < n_imgs:
            safe_url = html.escape(urls[img_idx], quote=True)
            merged.append(
                f'<p style="margin:20px 0;text-align:center;">'
                f'<img src="{safe_url}" style="max-width:100%;height:auto;border-radius:8px;display:block;margin:0 auto;" />'
                f'</p>'
            )
            img_idx += 1
        blocks = merged

    inner = "".join(blocks)
    return f'<section style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Helvetica Neue\',sans-serif;">{inner}</section>'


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

            # 1. Upload cover image (thumb_media_id)
            thumb_media_id = ""
            if cover_path and cover_path.is_file():
                fname, img_bytes, mime = _prepare_wechat_image(cover_path)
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
                    return WechatDraftResult(ok=False, mode="official_api", error_message=err_msg)

            # 2. Upload body illustrations via /cgi-bin/media/uploadimg -> WeChat CDN URLs
            body_urls: list[str] = []
            for img_path in (body_image_paths or []):
                if not img_path or not img_path.is_file():
                    continue
                fname, img_bytes, mime = _prepare_wechat_image(img_path)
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
                    return WechatDraftResult(ok=False, mode="official_api", error_message=err_msg)
                body_urls.append(cdn_url)

            # 3. Render clean mobile-ready WeChat HTML and create draft
            html_content = render_wechat_html(body, body_urls)
            clean_digest = (digest or "").strip() or re.sub(r"\s+", " ", (body or "")).strip()[:120]
            article: dict[str, object] = {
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

            draft_resp = client.post(
                f"{WECHAT_API_BASE}/cgi-bin/draft/add",
                params={"access_token": access_token},
                json={"articles": [article]},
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
                        uploaded_body_images=len(body_urls),
                    )
                warn_msg, _ = _format_wx_error("草稿已入箱，但自动正式发表未成功", pub_data, (app_secret, access_token))
                return WechatDraftResult(
                    ok=True,
                    mode="official_api",
                    media_id=media_id,
                    publish_id=None,
                    published_state="draft",
                    uploaded_body_images=len(body_urls),
                    warning_message=warn_msg,
                )

            return WechatDraftResult(
                ok=True,
                mode="official_api",
                media_id=media_id,
                published_state="draft",
                uploaded_body_images=len(body_urls),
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
