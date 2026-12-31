"""Multi-image OCR extraction for Xiaohongshu carousel notes (and other multi-image materials).

Handles:
1. Ensuring the full ordered carousel `images` list is fetched via TikHub (`get_image_note_detail` / `get_note_detail`);
2. Downloading each slide with platform anti-hotlink headers, HEIF/WebP normalization & size optimization for Vision APIs;
3. Bounded concurrent per-page Vision LLM OCR (strictly preserving slide order `1..N`, handling expired CDN URL refresh,
   isolating individual page failures, and filtering pure decorative photos);
4. Caching structured `ocr_text` + `ocr_pages` directly on the material record and merging with note caption `body`.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from ..db import Record, now
from .common import IntegrationError, client as http_client

LOG = logging.getLogger(__name__)

MAX_OCR_IMAGES = 18
OCR_MAX_WORKERS = 3
_RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_EMPTY_PAGE_MARKERS = frozenset({
    '[无正文文字]', '无正文文字', '[无文字]', '无文字', '无可读文字', '纯配图', '（无文字）', '(无文字)',
})


def is_xhs_material(payload: dict[str, Any] | None) -> bool:
    p = payload if isinstance(payload, dict) else {}
    plat = str(p.get('platform') or '')
    src = str(p.get('source') or '').lower()
    return '小红书' in plat or 'xiaohongshu' in src or 'xhslink' in src


def is_xhs_image_note(payload: dict[str, Any] | None) -> bool:
    """Return True when a material is a non-video Xiaohongshu image/carousel note (or multi-image non-video note)."""
    p = payload if isinstance(payload, dict) else {}
    ctype = str(p.get('content_type') or '').strip().lower()
    if ctype == 'video':
        return False
    dur = p.get('duration')
    try:
        if dur is not None and float(dur) > 0:
            return False
    except (TypeError, ValueError):
        pass
    media_urls = p.get('media_urls')
    if isinstance(media_urls, list) and any(str(u or '').strip() for u in media_urls):
        return False
    if is_xhs_material(p):
        return True
    imgs = p.get('images')
    return isinstance(imgs, list) and len([u for u in imgs if str(u or '').strip()]) >= 1


def combined_material_reference(payload: dict[str, Any] | None, *, max_chars: int = 18500) -> str:
    """Combine a note's text caption (`body`) and cached multi-image OCR text (`ocr_text`) without redundancy."""
    p = payload if isinstance(payload, dict) else {}
    body = str(p.get('body') or '').strip()
    ocr_text = str(p.get('ocr_text') or '').strip()
    title = str(p.get('title') or '').strip()
    if not ocr_text:
        return body[:max_chars]
    if not body or body == title:
        return ocr_text[:max_chars]
    img_cnt = int(p.get('ocr_image_count') or len(p.get('ocr_pages') or []) or 0)
    hdr = f'【多图 OCR 识别文案（共 {img_cnt} 张配图）】' if img_cnt > 0 else '【多图 OCR 识别文案】'
    combined = f'【笔记文字简介】\n{body}\n\n{hdr}\n{ocr_text}'
    return combined[:max_chars]


def ensure_xhs_note_images(
    app,
    db,
    user_id: str,
    row: Record,
    *,
    force_refresh: bool = False,
    retry_single_image: bool = False,
) -> tuple[list[str], bool, str]:
    """Ensure a Xiaohongshu material has its full ordered carousel `images` list via multi-channel detail APIs.

    Tries TikHub App V2 (`get_image_note_detail`), TikHub Web V3 (`fetch_note_detail` with `xsec_token`),
    configured backup provider detail API (JustOneAPI / 302.ai), and finally `get_video_note_detail`.
    Never stops early when the first endpoint returns <=1 image, and never shrinks an existing multi-image list.

    Returns `(image_urls, refreshed, note_message)`.
    """
    from . import backup_providers
    from .link_import import XHS_IMAGE_DETAIL, XHS_WEB_DETAIL, _TikHubLinkClient, _parse_xhs_note
    from .transcript import XHS_DETAIL

    p = dict(row.payload or {})
    pid = str(p.get('platform_id') or '').strip()
    is_xhs = is_xhs_material(p)
    existing_images = [str(u).strip() for u in (p.get('images') or []) if str(u or '').strip()] if isinstance(p.get('images'), list) else []
    refreshed = False
    refresh_note = ''

    should_fetch = (
        is_xhs
        and bool(pid)
        and (
            force_refresh
            or (not existing_images and not p.get('_xhs_detail_fetched'))
            or (retry_single_image and len(existing_images) <= 1 and not p.get('_xhs_ocr_detail_tried'))
        )
    )
    if should_fetch:
        th = _TikHubLinkClient(app, db, user_id, '小红书多图详情拉取', str(p.get('title') or pid))
        backup_ready, backup_provider, _ = backup_providers.backup_provider_ready(th.settings, 'xiaohongshu')
        source_url = str(p.get('source') or '').strip()
        xsec_tok = str(p.get('xsec_token') or '').strip()
        is_video_note = str(p.get('content_type') or '').strip().lower() == 'video'

        if not th.enabled and not backup_ready:
            refresh_note = '管理员尚未启用采集服务，无法补拉小红书完整多图，当前展示采集时保存的封面。'
        else:
            best_mat: dict[str, Any] | None = None
            best_imgs: list[str] = []
            last_error = ''
            any_succeeded = False

            def _consider(raw_data: Any) -> bool:
                nonlocal best_mat, best_imgs, any_succeeded
                if not isinstance(raw_data, (dict, list)):
                    return False
                cand_mat, _ = _parse_xhs_note(
                    raw_data if isinstance(raw_data, dict) else {'data': raw_data},
                    source_url,
                )
                if not cand_mat:
                    return False
                cand_imgs = [str(u).strip() for u in (cand_mat.get('images') or []) if str(u or '').strip()]
                if not (cand_imgs or cand_mat.get('body') or cand_mat.get('xsec_token')):
                    return False
                any_succeeded = True
                if best_mat is None or len(cand_imgs) > len(best_imgs) or (
                    len(cand_imgs) == len(best_imgs)
                    and len(str(cand_mat.get('body') or '')) > len(str(best_mat.get('body') or ''))
                ):
                    best_mat = cand_mat
                    best_imgs = cand_imgs
                # Keep trying other channels unless we already obtained a true multi-image carousel (>=2)
                return len(best_imgs) >= 2

            try:
                if th.enabled:
                    tikhub_attempts: list[tuple[str, dict[str, Any]]] = [
                        (XHS_IMAGE_DETAIL, {'note_id': pid}),
                    ]
                    web_params: dict[str, Any] = {'note_id': pid}
                    if xsec_tok:
                        web_params['xsec_token'] = xsec_tok
                    tikhub_attempts.append((XHS_WEB_DETAIL, web_params))
                    if is_video_note:
                        tikhub_attempts.append((XHS_DETAIL, {'note_id': pid}))

                    for ep, ep_params in tikhub_attempts:
                        try:
                            data = th.request(ep, **ep_params)
                        except IntegrationError as exc:
                            last_error = str(exc)
                            continue
                        except Exception as exc:
                            last_error = f'{type(exc).__name__}'
                            continue
                        if _consider(data):
                            break

                    # If image endpoints all failed completely on a non-video note, try XHS_DETAIL as last TikHub resort
                    if not any_succeeded and not is_video_note:
                        try:
                            data = th.request(XHS_DETAIL, note_id=pid)
                            _consider(data)
                        except IntegrationError as exc:
                            last_error = str(exc)
                        except Exception as exc:
                            last_error = f'{type(exc).__name__}'

                # Fallback to configured backup provider (JustOneAPI / 302.ai) if still <= 1 image
                if len(best_imgs) < 2 and backup_ready:
                    try:
                        b_key = app.state.secrets.decrypt(th.settings['backup_api_key_encrypted'])
                        b_base = backup_providers.resolve_backup_base(th.settings, backup_provider)
                        b_data = backup_providers.fetch_xhs_note_detail(
                            th.http,
                            backup_provider,
                            b_base,
                            b_key,
                            pid,
                            xsec_token=xsec_tok,
                        )
                        _consider(b_data)
                    except IntegrationError as exc:
                        last_error = str(exc)
                    except Exception as exc:
                        last_error = f'{type(exc).__name__}'

                if best_mat:
                    prev_count = len(existing_images)
                    # Never shrink an existing multi-image gallery down to a single cover
                    if best_imgs and (len(best_imgs) >= prev_count or prev_count <= 1):
                        p['images'] = best_imgs
                        if not p.get('cover') and p['images']:
                            p['cover'] = p['images'][0]
                    if best_mat.get('body') and len(str(best_mat['body'])) > len(str(p.get('body') or '')):
                        p['body'] = best_mat['body']
                    if best_mat.get('xsec_token'):
                        p['xsec_token'] = best_mat['xsec_token']
                        p['source'] = best_mat['source']
                    p['_xhs_detail_fetched'] = True
                    if retry_single_image:
                        p['_xhs_ocr_detail_tried'] = True
                    row.payload = p
                    row.updated_at = now()
                    db.commit()
                    existing_images = list(p.get('images') or [])
                    if len(existing_images) > prev_count or len(existing_images) >= 2:
                        refreshed = True
                        if force_refresh:
                            refresh_note = f'已同步最新图文详情（共 {len(existing_images)} 张配图）。'
                    else:
                        refreshed = False
                        refresh_note = '已核验小红书原笔记详情，该笔记原帖仅含 1 张配图（正文文字已在上方完整展示）。'
                else:
                    if last_error:
                        refresh_note = f'补拉完整多图未成功（{last_error}），已保留采集时的原文与封面，可稍后重试。'
                    else:
                        refresh_note = '小红书详情接口暂未返回额外多图，已使用采集时保存的原文与封面。'
                    changed = False
                    if not p.get('_xhs_detail_fetched'):
                        p['_xhs_detail_fetched'] = True
                        changed = True
                    if retry_single_image and not p.get('_xhs_ocr_detail_tried'):
                        p['_xhs_ocr_detail_tried'] = True
                        changed = True
                    if changed:
                        row.payload = p
                        db.commit()
            except Exception:
                refresh_note = '当前网络拉取小红书详情超时，已使用系统已保存的原文与封面。'
            finally:
                try:
                    th.http.close()
                except Exception:
                    pass
        if not th.enabled and not backup_ready:
            try:
                th.http.close()
            except Exception:
                pass

    if not existing_images and p.get('cover'):
        cov = str(p.get('cover') or '').strip()
        if cov.startswith(('https://', 'http://')):
            existing_images = [cov]
    return existing_images[:MAX_OCR_IMAGES], refreshed, refresh_note


def _normalize_image_for_vision(raw_bytes: bytes, mime_type: str) -> tuple[bytes, str]:
    """Convert HEIF/WebP or oversized high-res images into clean <=2048px JPEG for reliable Vision OCR."""
    if not raw_bytes:
        return b'', mime_type
    ctype = (mime_type or 'image/jpeg').split(';')[0].strip().lower()
    head = raw_bytes[:32]
    is_heif = (
        'heif' in ctype
        or 'heic' in ctype
        or b'ftypheic' in head
        or b'ftypheix' in head
        or b'ftypmif1' in head
    )
    if is_heif:
        with tempfile.TemporaryDirectory(prefix='xhs-ocr-') as td:
            src_p = Path(td) / 'in.heic'
            dst_p = Path(td) / 'out.jpg'
            src_p.write_bytes(raw_bytes)
            sips_bin = shutil.which('sips')
            ffmpeg_bin = shutil.which('ffmpeg')
            if sips_bin:
                subprocess.run(
                    [sips_bin, '-s', 'format', 'jpeg', str(src_p), '--out', str(dst_p)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    check=False,
                )
            if (not dst_p.is_file() or dst_p.stat().st_size == 0) and ffmpeg_bin:
                subprocess.run(
                    [ffmpeg_bin, '-y', '-i', str(src_p), '-frames:v', '1', str(dst_p)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    check=False,
                )
            if dst_p.is_file() and dst_p.stat().st_size > 0:
                raw_bytes = dst_p.read_bytes()
                ctype = 'image/jpeg'
            else:
                return b'', ''

    # Normalize WebP or large images (> 2048px / > 2.5MB) via Pillow for universal Vision API compatibility
    needs_pil = ('webp' in ctype) or len(raw_bytes) > 2_500_000 or not ctype.startswith('image/')
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
            if needs_pil or max(w, h) > 2048:
                if max(w, h) > 2048:
                    ratio = 2048.0 / float(max(w, h))
                    img = img.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.Resampling.LANCZOS)
                if img.mode not in ('RGB', 'L'):
                    img = img.convert('RGB')
                buf = io.BytesIO()
                img.save(buf, format='JPEG', quality=88, optimize=True)
                return buf.getvalue(), 'image/jpeg'
    except Exception:
        # Keep raw bytes as-is if Pillow cannot decode (e.g. lightweight synthetic bytes in unit tests)
        pass
    return raw_bytes, (ctype if ctype.startswith('image/') else 'image/jpeg')


def download_note_image_bytes(app, url: str, *, platform: str = '小红书') -> tuple[bytes, str]:
    """Download one slide image with anti-hotlink headers and normalize it for Vision OCR."""
    raw_url = str(url or '').strip()
    if not raw_url.startswith(('https://', 'http://')):
        return b'', ''
    referer_map = {
        '小红书': 'https://www.xiaohongshu.com/',
        '抖音': 'https://www.douyin.com/',
        '视频号': 'https://channels.weixin.qq.com/',
    }
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
        'Accept': 'image/webp,image/apng,image/jpeg,image/png,image/*,*/*;q=0.8',
    }
    if platform in referer_map:
        headers['Referer'] = referer_map[platform]

    urls_to_try = [raw_url]
    if 'format/heif' in raw_url:
        urls_to_try.insert(0, raw_url.replace('format/heif', 'format/webp'))

    img_bytes = b''
    ctype = ''
    with http_client(app, timeout=15) as h:
        for cand in dict.fromkeys(urls_to_try):
            try:
                resp = h.get(cand, headers=headers, follow_redirects=True)
            except httpx.HTTPError:
                continue
            if resp.status_code == 200 and resp.content and len(resp.content) <= 15 * 1024 * 1024:
                rc_type = (resp.headers.get('content-type') or '').split(';')[0].strip().lower()
                if rc_type.startswith('image/') or resp.content[:12]:
                    img_bytes = resp.content
                    ctype = rc_type or 'image/jpeg'
                    if 'heif' not in ctype and 'heic' not in ctype and b'ftypheic' not in img_bytes[:32] and b'ftypmif1' not in img_bytes[:32]:
                        break
    if not img_bytes:
        return b'', ''
    return _normalize_image_for_vision(img_bytes, ctype)


def _call_vision_for_slide(
    app,
    vision_configs: list[dict[str, str]],
    *,
    image_bytes: bytes,
    mime_type: str,
    page_index: int,
    total_pages: int,
    note_title: str,
    user_id: str,
    user_role: str,
    action_key: str,
    material_id: str,
) -> tuple[str | None, str]:
    """Call configured Vision LLM candidate(s) for one carousel image. Returns `(ocr_text_or_none, model_used)`."""
    from ..credits import post_chat_completions
    from ..deai_pipeline import is_reasoning_model_name
    from ..net_proxy import system_proxy_url

    if not vision_configs or not image_bytes:
        return None, ''

    b64 = base64.b64encode(image_bytes).decode('ascii')
    role_hint = '（封面图）' if page_index == 1 else ''
    title_hint = f'《{note_title[:60]}》' if note_title else ''
    user_prompt = (
        f'这是小红书图文笔记{title_hint}的第 {page_index}/{total_pages} 张配图{role_hint}。\n'
        '请按阅读顺序，忠实、完整地识别并提取这张图片里的全部正文文案与关键信息：\n'
        '1. 原样保留大标题、副标题、分点清单、对比表格（按行整理为清晰文本）、年龄/保额/保费/天数/百分比等具体数字与条件；\n'
        '2. 忽略小红书平台水印、账号昵称水印、装饰贴纸和页码角标（如 1/8）；\n'
        '3. 只输出图片中真实存在的文字，绝不扩写、不总结改写、不编造不存在的内容；\n'
        '4. 如果这张图是纯风景/人物照片且没有任何有意义的文案，请仅回复：[无正文文字]'
    )
    transport = getattr(app.state, 'integration_transport', None)
    in_pytest = bool(os.environ.get('PYTEST_CURRENT_TEST'))
    max_attempts = 1 if in_pytest else 3

    for cfg in vision_configs:
        base_proxy = None if transport is not None else system_proxy_url(cfg['base_url'])
        model_name = cfg['model']
        model_low = model_name.lower()
        is_reasoning = is_reasoning_model_name(model_name)
        is_deepseek = model_low.startswith('deepseek')
        is_apikey_fan = urlsplit(cfg['base_url'] or '').hostname == 'api.apikey.fan'
        disable_thinking = is_deepseek or (is_reasoning and is_apikey_fan)
        eff_max_tokens = 2000 if (disable_thinking or not is_reasoning) else 5000

        req_payload: dict[str, Any] = {
            'model': model_name,
            'messages': [
                {
                    'role': 'system',
                    'content': '你是精准的中文图文笔记图片文字识别（OCR）引擎。忠实按阅读顺序提取图中全部文字、要点与表格内容，不加多余寒暄，不编造文字。',
                },
                {
                    'role': 'user',
                    'content': [
                        {'type': 'text', 'text': user_prompt},
                        {'type': 'image_url', 'image_url': {'url': f'data:{mime_type};base64,{b64}'}},
                    ],
                },
            ],
            'max_tokens': eff_max_tokens,
            'temperature': 0.1,
        }
        if disable_thinking:
            req_payload['thinking'] = {'type': 'disabled'}

        for attempt in range(max_attempts):
            cur_proxy = (None if (base_proxy and attempt % 2 == 1) else base_proxy) if transport is None else None
            client_kwargs: dict[str, Any] = {
                'timeout': httpx.Timeout(75.0, connect=20.0),
                'follow_redirects': False,
                'trust_env': False,
                'http2': False,
            }
            if transport is not None:
                client_kwargs['transport'] = transport
            elif cur_proxy:
                client_kwargs['proxy'] = cur_proxy
            try:
                with httpx.Client(**client_kwargs) as client:
                    resp = post_chat_completions(
                        app,
                        base_url=cfg['base_url'],
                        api_key=cfg['api_key'],
                        model=model_name,
                        payload=req_payload,
                        client=client,
                        user_id=user_id,
                        user_role=user_role,
                        action_key=action_key,
                        ref_kind='materials',
                        ref_id=material_id,
                    )
                    if resp.status_code in _RETRYABLE_STATUSES and attempt + 1 < max_attempts:
                        if not in_pytest:
                            time.sleep(0.8 * (attempt + 1))
                        continue
                    if not resp.is_success:
                        break
                    data = resp.json()
                    msg_obj = ((data.get('choices') or [{}])[0].get('message') or {})
                    content = msg_obj.get('content')
                    if isinstance(content, list):
                        content = '\n'.join(
                            str(part.get('text') or '') for part in content if isinstance(part, dict)
                        )
                    text_out = re.sub(r'<think>[\s\S]*?</think>', '', str(content or ''), flags=re.I).strip()
                    if text_out:
                        return text_out, model_name
            except Exception:
                if attempt + 1 < max_attempts and not in_pytest:
                    time.sleep(0.8 * (attempt + 1))
                    continue
                break
    return None, ''


def _clean_ocr_page_text(raw: str) -> str:
    s = re.sub(r'^```(?:text|markdown|md)?\s*|\s*```$', '', (raw or '').strip(), flags=re.I).strip()
    compact = re.sub(r'[\s。！!]+', '', s)
    if not compact or compact in _EMPTY_PAGE_MARKERS:
        return ''
    return s


def _build_ordered_ocr_text(pages: list[dict[str, Any]], *, max_chars: int = 18000) -> str:
    blocks: list[str] = []
    for pg in pages:
        txt = str(pg.get('text') or '').strip()
        if not txt:
            continue
        idx = int(pg.get('index') or 0)
        label = f'【图 {idx}（封面）】' if idx == 1 else f'【图 {idx}】'
        blocks.append(f'{label}\n{txt}')
    return '\n\n'.join(blocks)[:max_chars]


def ocr_xhs_material_images(
    app,
    db,
    user,
    material_row: Record,
    *,
    force: bool = False,
    max_images: int = MAX_OCR_IMAGES,
    action_key: str = 'biz_transcript_extract',
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Run multi-image OCR on a Xiaohongshu carousel note (or return cached OCR text when already completed)."""
    from ..crm.ai_pipeline import get_vision_llm_configs

    p = dict(material_row.payload or {})
    cached_status = str(p.get('ocr_status') or '')
    if not force and ((cached_status == 'completed' and str(p.get('ocr_text') or '').strip()) or cached_status == 'empty'):
        return {
            'ok': True,
            'cached': True,
            'ocr_status': cached_status,
            'ocr_text': str(p.get('ocr_text') or ''),
            'ocr_pages': list(p.get('ocr_pages') or []),
            'ocr_image_count': int(p.get('ocr_image_count') or len(p.get('ocr_pages') or [])),
            'ocr_success_count': int(p.get('ocr_success_count') or 0),
            'ocr_model': str(p.get('ocr_model') or ''),
            'ocr_at': p.get('ocr_at'),
            'ocr_error': None,
            'combined_text': combined_material_reference(p),
        }

    vision_configs = get_vision_llm_configs(app, db)
    if not vision_configs:
        err_msg = '管理员尚未在系统设置中配置并启用视觉识别（OCR）模型，暂时无法识别图片文案。'
        return {
            'ok': False,
            'cached': False,
            'ocr_status': 'failed',
            'ocr_text': str(p.get('ocr_text') or ''),
            'ocr_pages': list(p.get('ocr_pages') or []),
            'ocr_image_count': 0,
            'ocr_success_count': 0,
            'ocr_model': '',
            'ocr_at': p.get('ocr_at'),
            'ocr_error': err_msg,
            'combined_text': combined_material_reference(p),
        }

    user_id = str(getattr(user, 'id', None) or 'system')
    user_role = str(getattr(user, 'role', None) or 'member')
    mat_id = str(material_row.id)
    title = str(p.get('title') or '')
    platform = str(p.get('platform') or '小红书')

    # Step 1: Ensure we have the full ordered multi-image list (not just 1 search thumbnail!)
    image_urls, refreshed_once, _ = ensure_xhs_note_images(
        app,
        db,
        user_id,
        material_row,
        force_refresh=bool(force and is_xhs_material(p)),
        retry_single_image=True,
    )
    image_urls = image_urls[:max(1, min(MAX_OCR_IMAGES, max_images))]
    if not image_urls:
        err_msg = '该素材未获取到可识别的配图链接，请先点击「补拉完整多图」后重试。'
        p_cur = dict(material_row.payload or {})
        p_cur.update({'ocr_status': 'failed', 'ocr_error': err_msg, 'ocr_at': now()})
        material_row.payload = p_cur
        material_row.updated_at = now()
        db.commit()
        return {
            'ok': False,
            'cached': False,
            'ocr_status': 'failed',
            'ocr_text': '',
            'ocr_pages': [],
            'ocr_image_count': 0,
            'ocr_success_count': 0,
            'ocr_model': '',
            'ocr_at': p_cur['ocr_at'],
            'ocr_error': err_msg,
            'combined_text': combined_material_reference(p_cur),
        }

    def _run_batch(urls: list[str]) -> tuple[list[dict[str, Any]], int, str]:
        total = len(urls)
        results: dict[int, dict[str, Any]] = {}
        dl_failures = 0
        used_model = ''

        def _worker(idx_1based: int, img_url: str) -> tuple[int, dict[str, Any], bool, str]:
            img_bytes, mime_type = download_note_image_bytes(app, img_url, platform=platform)
            if not img_bytes:
                return (
                    idx_1based,
                    {'index': idx_1based, 'status': 'failed', 'text': '', 'error': '图片下载失败或链接已过期'},
                    True,
                    '',
                )
            raw_ocr, mdl = _call_vision_for_slide(
                app,
                vision_configs,
                image_bytes=img_bytes,
                mime_type=mime_type,
                page_index=idx_1based,
                total_pages=total,
                note_title=title,
                user_id=user_id,
                user_role=user_role,
                action_key=action_key,
                material_id=mat_id,
            )
            if raw_ocr is None:
                return (
                    idx_1based,
                    {'index': idx_1based, 'status': 'failed', 'text': '', 'error': '视觉模型识别超时或返回空内容'},
                    False,
                    mdl,
                )
            clean_txt = _clean_ocr_page_text(raw_ocr)
            if not clean_txt:
                return (
                    idx_1based,
                    {'index': idx_1based, 'status': 'empty', 'text': '', 'error': ''},
                    False,
                    mdl,
                )
            return (
                idx_1based,
                {'index': idx_1based, 'status': 'ok', 'text': clean_txt[:4000], 'error': ''},
                False,
                mdl,
            )

        workers = max(1, min(OCR_MAX_WORKERS, total))
        done_count = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_worker, i + 1, u) for i, u in enumerate(urls)]
            for fut in as_completed(futs):
                idx_1, page_res, is_dl_fail, mdl = fut.result()
                results[idx_1] = page_res
                if is_dl_fail:
                    dl_failures += 1
                if mdl and not used_model:
                    used_model = mdl
                done_count += 1
                if progress_cb is not None:
                    try:
                        progress_cb(done_count, total)
                    except Exception:
                        pass

        ordered_pages = [results[i + 1] for i in range(total) if (i + 1) in results]
        return ordered_pages, dl_failures, used_model

    # Release any SQLite read snapshot before multi-second Vision HTTP calls
    if db.in_transaction():
        db.commit()

    pages, dl_failures, used_model = _run_batch(image_urls)

    # Auto-recover from expired Xiaohongshu signed CDN URLs (`t=...`) by fetching fresh detail URLs once
    if dl_failures == len(image_urls) and is_xhs_material(p) and not refreshed_once:
        fresh_urls, did_refresh, _ = ensure_xhs_note_images(
            app,
            db,
            user_id,
            material_row,
            force_refresh=True,
        )
        fresh_urls = fresh_urls[:max(1, min(MAX_OCR_IMAGES, max_images))]
        if did_refresh and fresh_urls:
            image_urls = fresh_urls
            if db.in_transaction():
                db.commit()
            pages, dl_failures, used_model = _run_batch(image_urls)

    ocr_text = _build_ordered_ocr_text(pages)
    success_count = sum(1 for pg in pages if pg.get('status') == 'ok')
    empty_count = sum(1 for pg in pages if pg.get('status') == 'empty')
    failed_count = sum(1 for pg in pages if pg.get('status') == 'failed')
    ts_now = now()

    if ocr_text:
        ocr_status = 'completed'
        ocr_error = (
            f'共 {len(pages)} 张配图，成功识别 {success_count} 张'
            + (f'（{failed_count} 张图片下载或识别失败已跳过）' if failed_count else '')
            if failed_count
            else None
        )
    elif empty_count > 0 and failed_count == 0:
        ocr_status = 'empty'
        ocr_error = None
    else:
        ocr_status = 'failed'
        ocr_error = (
            '小红书配图链接已过期或无法访问，请点「补拉完整多图」后再试。'
            if dl_failures == len(image_urls)
            else '视觉模型未能识别出有效图片文案，请检查系统设置中的视觉识别模型配置后重试。'
        )

    # Re-fetch fresh material row and persist OCR results cleanly
    fresh_row = db.get(Record, mat_id) or material_row
    p_final = dict(fresh_row.payload or {})
    p_final.update({
        'ocr_status': ocr_status,
        'ocr_text': ocr_text,
        'ocr_pages': pages,
        'ocr_image_count': len(pages),
        'ocr_success_count': success_count,
        'ocr_model': used_model or (vision_configs[0]['model'] if vision_configs else ''),
        'ocr_at': ts_now,
        'ocr_error': ocr_error,
    })
    fresh_row.payload = p_final
    fresh_row.updated_at = ts_now
    db.commit()

    return {
        'ok': ocr_status in ('completed', 'empty'),
        'cached': False,
        'ocr_status': ocr_status,
        'ocr_text': ocr_text,
        'ocr_pages': pages,
        'ocr_image_count': len(pages),
        'ocr_success_count': success_count,
        'ocr_model': p_final['ocr_model'],
        'ocr_at': ts_now,
        'ocr_error': ocr_error,
        'combined_text': combined_material_reference(p_final),
    }
