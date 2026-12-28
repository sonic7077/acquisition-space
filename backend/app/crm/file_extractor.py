"""Universal attachment text extractor + local OCR / multimodal Vision LLM for CRM exchanged files & images."""
from __future__ import annotations

import gc
import html
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import threading
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

# Serialize heavy Pillow full-bitmap decodes so concurrent thumbnail requests + OCR on 20,000px WeChat screenshots
# never spike RAM above ~90 MB on 2GB/4GB cloud servers.
IMAGE_DECODE_SEMAPHORE = threading.BoundedSemaphore(1)

MAX_ZIP_INNER_FILES = 25
MAX_ZIP_INNER_IMAGES = 6
MAX_ZIP_TOTAL_UNCOMPRESSED = 30 * 1024 * 1024
MAX_DOC_UNCOMPRESSED = 80 * 1024 * 1024
MAX_PDF_OCR_PAGES = 20
MAX_PDF_OCR_IMAGES = 25

IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}
TEXT_EXTENSIONS = {'.txt', '.md', '.csv', '.tsv', '.json'}
EXTRACTABLE_FILE_EXTENSIONS = (
    TEXT_EXTENSIONS
    | IMAGE_EXTENSIONS
    | {'.pdf', '.docx', '.doc', '.rtf', '.xlsx', '.xlsm', '.xls', '.pptx', '.zip'}
)

EXTRACT_METHOD_LABELS: dict[str, str] = {
    'text': '纯文本/CSV提取',
    'pdf_text': 'PDF 正文提取',
    'pdf_ocr': '扫描 PDF 图像 OCR 识别',
    'pdf_vision': '扫描 PDF 视觉模型识别',
    'docx': 'Word (.docx) 正文与表格提取',
    'doc_textutil': 'Word (.doc) 正文提取',
    'doc_fallback': 'Word (.doc) 兼容文本提取',
    'rtf': 'RTF 文档正文提取',
    'xlsx': 'Excel 多工作表提取',
    'xls_fallback': 'Excel (.xls) 兼容表格提取',
    'pptx': 'PPT 幻灯片正文提取',
    'zip_extract': 'ZIP 压缩包解包与内容提取',
    'tesseract': '本地 OCR 文字识别',
    'vision_llm': 'AI 视觉多模态识别',
    'tesseract+vision_llm': '本地 OCR + AI 视觉补全',
    'ocr_low_confidence': '图片文字较少或无可读文字',
    'unsupported': '暂不支持正文解析的格式',
    'empty': '未提取到可读文本',
}

_OS_JUNK_NAMES = {'.ds_store', 'thumbs.db', 'desktop.ini'}
_TESSERACT_BIN_CACHE: str | None = None
_TESSERACT_LANG_CACHE: str | None = None
_TESSERACT_PROBED = False


def _is_os_junk(rel_path: str) -> bool:
    parts = PurePosixPath(rel_path.replace('\\', '/')).parts
    if not parts:
        return True
    if any(p == '__MACOSX' or p.startswith('.') for p in parts):
        return True
    low = parts[-1].lower()
    return low in _OS_JUNK_NAMES or low.startswith('._')


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def _decode_zip_filename(info: zipfile.ZipInfo) -> str:
    """Fix GBK/GB18030 Chinese filenames inside Windows/WeChat ZIP archives lacking UTF-8 flag."""
    raw_name = info.filename
    if info.flag_bits & 0x800:
        return raw_name
    try:
        return raw_name.encode('cp437').decode('gb18030')
    except (UnicodeEncodeError, UnicodeDecodeError):
        return raw_name


def _verify_zip_uncompressed(z: zipfile.ZipFile, max_total: int) -> None:
    total = 0
    for info in z.infolist():
        if info.is_dir():
            continue
        with z.open(info) as stream:
            while chunk := stream.read(65536):
                total += len(chunk)
                if total > max_total:
                    raise ValueError('压缩包/文档解压体积超限')


def _meaningful_char_stats(text: str) -> tuple[int, int, float]:
    """Return `(cjk_count, alnum_word_chars, quality_ratio)` for OCR & scan quality detection."""
    if not text:
        return 0, 0, 0.0
    cjk_count = len(re.findall(r'[\u4e00-\u9fff]', text))
    # Only count ASCII words/numbers of length >= 2 so isolated OCR noise letters ('e', 'i', 'r') don't inflate score
    alnum_tokens = re.findall(r'[A-Za-z0-9]{2,}', text)
    alnum_chars = sum(len(tok) for tok in alnum_tokens)
    non_space = re.sub(r'\s+', '', text)
    if not non_space:
        return 0, 0, 0.0
    # Common Chinese/English punctuation is acceptable alongside real words
    good_chars = cjk_count + alnum_chars + len(re.findall(r'[，。！？：；、（）().,:%￥¥/\-+—–《》【】\[\]"\']', non_space))
    ratio = good_chars / max(1, len(non_space))
    return cjk_count, alnum_chars, ratio


def _clean_ocr_text(raw: str) -> str:
    """Normalize Tesseract output: drop pure noise lines and collapse spurious intra-CJK spaces."""
    if not raw:
        return ''
    out_lines: list[str] = []
    for ln in raw.splitlines():
        s = ln.strip()
        if not s:
            continue
        # Remove spaces inserted by Tesseract between adjacent Chinese characters
        s = re.sub(r'(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])', '', s)
        s = re.sub(r'\s{2,}', ' ', s)
        # Drop pure symbol / pipe / single-char garbage lines
        cjk, alnum, ratio = _meaningful_char_stats(s)
        if (cjk + alnum) == 0:
            continue
        if len(s) <= 2 and cjk == 0:
            continue
        if cjk == 0 and alnum < 3 and ratio < 0.6:
            continue
        if ratio < 0.35 and cjk < 2:
            continue
        out_lines.append(s)
    return '\n'.join(out_lines).strip()


def _is_ocr_text_usable(text: str) -> bool:
    """Decide whether local Tesseract output is already clean & complete enough without calling Vision LLM."""
    if not text:
        return False
    cjk, alnum, ratio = _meaningful_char_stats(text)
    if cjk >= 28 and ratio >= 0.58:
        return True
    if cjk >= 14 and (cjk + alnum) >= 40 and ratio >= 0.62:
        return True
    if alnum >= 45 and ratio >= 0.68:
        return True
    return False


def _probe_tesseract() -> tuple[str | None, str]:
    global _TESSERACT_BIN_CACHE, _TESSERACT_LANG_CACHE, _TESSERACT_PROBED
    if _TESSERACT_PROBED:
        return _TESSERACT_BIN_CACHE, (_TESSERACT_LANG_CACHE or 'eng')
    _TESSERACT_PROBED = True
    bin_path = shutil.which('tesseract')
    if not bin_path:
        for cand in ('/opt/homebrew/bin/tesseract', '/usr/local/bin/tesseract', '/usr/bin/tesseract'):
            if Path(cand).is_file():
                bin_path = cand
                break
    _TESSERACT_BIN_CACHE = bin_path
    lang = 'eng'
    if bin_path:
        try:
            r = subprocess.run([bin_path, '--list-langs'], capture_output=True, text=True, timeout=5)
            langs = {ln.strip() for ln in (r.stdout + '\n' + r.stderr).splitlines() if ln.strip()}
            if 'chi_sim' in langs and 'eng' in langs:
                lang = 'chi_sim+eng'
            elif 'chi_sim' in langs:
                lang = 'chi_sim'
        except Exception:
            lang = 'eng'
    _TESSERACT_LANG_CACHE = lang
    return _TESSERACT_BIN_CACHE, lang


def _open_normalized_rgb_image(raw_bytes: bytes):
    """Open an image (including ultra-tall WeChat stitched long-screenshots), honor EXIF orientation, and flatten alpha onto white RGB."""
    from PIL import Image, ImageOps

    cur_limit = getattr(Image, 'MAX_IMAGE_PIXELS', None)
    if cur_limit is not None and cur_limit < 120_000_000:
        Image.MAX_IMAGE_PIXELS = 120_000_000

    with Image.open(io.BytesIO(raw_bytes)) as im:
        im.load()
        if getattr(im, 'is_animated', False):
            try:
                im.seek(0)
            except Exception:
                pass
        try:
            oriented = ImageOps.exif_transpose(im)
        except Exception:
            oriented = im
        if oriented.mode in ('RGBA', 'LA') or (oriented.mode == 'P' and 'transparency' in oriented.info):
            bg = Image.new('RGB', oriented.size, (255, 255, 255))
            rgba = oriented.convert('RGBA')
            bg.paste(rgba, mask=rgba.split()[3])
            return bg
        if oriented.mode != 'RGB':
            return oriented.convert('RGB')
        return oriented.copy()


def _encode_pil_image(
    work,
    *,
    max_edge: int = 2048,
    min_width_upscale: int = 0,
    autocontrast: bool = False,
    out_format: str = 'PNG',
    jpeg_quality: int = 90,
) -> bytes | None:
    from PIL import Image, ImageOps

    w, h = work.size
    if w <= 0 or h <= 0:
        return None
    img = work
    if min_width_upscale and w < min_width_upscale and max(w, h) < max_edge:
        scale = min(2.0, min_width_upscale / float(w))
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    elif max(w, h) > max_edge:
        scale = max_edge / float(max(w, h))
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    if autocontrast:
        try:
            img = ImageOps.autocontrast(img, cutoff=1)
        except Exception:
            pass
    buf = io.BytesIO()
    if out_format == 'JPEG':
        img.save(buf, format='JPEG', quality=jpeg_quality, optimize=True)
    else:
        img.save(buf, format='PNG')
    return buf.getvalue()


def _prepare_image_bytes(
    raw_bytes: bytes,
    *,
    max_edge: int = 2048,
    min_width_upscale: int = 0,
    autocontrast: bool = False,
    out_format: str = 'PNG',
) -> bytes | None:
    """Validate and normalize an image with Pillow (EXIF transpose, RGB on white bg, optional upscale/downscale)."""
    try:
        work = _open_normalized_rgb_image(raw_bytes)
        return _encode_pil_image(
            work,
            max_edge=max_edge,
            min_width_upscale=min_width_upscale,
            autocontrast=autocontrast,
            out_format=out_format,
        )
    except Exception:
        return None


def _compute_tile_boxes(w: int, h: int, *, max_tiles: int = 16) -> list[tuple[int, int, int, int]]:
    """Compute `(x0, y0, x1, y1)` boxes covering 100% of tall or panoramic images with zero bottom/right cutoff."""
    import math

    if w <= 0 or h <= 0:
        return []
    if h > w * 2.1 and h > 2200:
        base_tile_h = max(1600, min(2500, int(w * 1.9)))
        overlap = min(180, base_tile_h // 10)
        min_needed_tile_h = math.ceil((h + max(0, max_tiles - 1) * overlap) / max(1, max_tiles))
        tile_h = max(base_tile_h, min_needed_tile_h)
        step = max(400, tile_h - overlap)
        boxes: list[tuple[int, int, int, int]] = []
        y = 0
        while y < h and len(boxes) < max_tiles:
            y_end = h if (len(boxes) + 1 == max_tiles or h - (y + tile_h) < overlap * 2) else min(h, y + tile_h)
            boxes.append((0, y, w, y_end))
            if y_end >= h:
                break
            y += step
        return boxes
    if w > h * 2.4 and w > 2400:
        base_tile_w = max(1600, min(2500, int(h * 1.9)))
        overlap = min(180, base_tile_w // 10)
        min_needed_tile_w = math.ceil((w + max(0, max_tiles - 1) * overlap) / max(1, max_tiles))
        tile_w = max(base_tile_w, min_needed_tile_w)
        step = max(400, tile_w - overlap)
        boxes = []
        x = 0
        while x < w and len(boxes) < max_tiles:
            x_end = w if (len(boxes) + 1 == max_tiles or w - (x + tile_w) < overlap * 2) else min(w, x + tile_w)
            boxes.append((x, 0, x_end, h))
            if x_end >= w:
                break
            x += step
        return boxes
    return [(0, 0, w, h)]


def _slice_image_tiles(raw_bytes: bytes, *, max_tiles: int = 16) -> list[Any]:
    """Split tall WeChat long-screenshots (or ultra-wide strips) into readable overlapping tiles covering 100% of the image without bottom cutoff."""
    with IMAGE_DECODE_SEMAPHORE:
        try:
            work = _open_normalized_rgb_image(raw_bytes)
        except Exception:
            return []
        boxes = _compute_tile_boxes(work.size[0], work.size[1], max_tiles=max_tiles)
        if not boxes:
            work.close()
            return []
        if len(boxes) == 1:
            return [work]
        tiles = [work.crop(box) for box in boxes]
        work.close()
        return tiles


def _slice_and_encode_jpeg_tiles_low_mem(
    raw_bytes: bytes,
    *,
    max_tiles: int = 14,
    max_edge: int = 2240,
    jpeg_quality: int = 88,
) -> list[bytes]:
    """Decode a potentially 20,000px tall image ONCE under `IMAGE_DECODE_SEMAPHORE`, stream-encode each tile to compact JPEG bytes,
    and immediately release the full RGB bitmap so peak RAM stays under ~90 MB even on multi-file batches.
    """
    with IMAGE_DECODE_SEMAPHORE:
        work = None
        try:
            work = _open_normalized_rgb_image(raw_bytes)
            boxes = _compute_tile_boxes(work.size[0], work.size[1], max_tiles=max_tiles)
            out_jpegs: list[bytes] = []
            for box in boxes:
                tile = work.crop(box) if len(boxes) > 1 else work
                try:
                    jb = _encode_pil_image(
                        tile,
                        max_edge=max_edge,
                        min_width_upscale=760,
                        out_format='JPEG',
                        jpeg_quality=jpeg_quality,
                    )
                    if jb:
                        out_jpegs.append(jb)
                finally:
                    if tile is not work:
                        tile.close()
            return out_jpegs
        except Exception:
            return []
        finally:
            if work is not None:
                try:
                    work.close()
                except Exception:
                    pass
                del work
            gc.collect()


def _ocr_encoded_bytes_tesseract(img_bytes: bytes) -> str:
    bin_path, lang = _probe_tesseract()
    if not bin_path or not img_bytes:
        return ''
    best = ''
    best_score = 0
    for psm in ('6', '3'):
        try:
            proc = subprocess.run(
                [bin_path, 'stdin', 'stdout', '-l', lang, '--psm', psm],
                input=img_bytes,
                capture_output=True,
                timeout=18,
            )
            if proc.returncode != 0:
                continue
            cleaned = _clean_ocr_text(proc.stdout.decode('utf-8', errors='replace'))
            cjk, alnum, ratio = _meaningful_char_stats(cleaned)
            score = cjk * 2 + alnum
            if score > best_score and (ratio >= 0.35 or cjk >= 4):
                best = cleaned
                best_score = score
            if _is_ocr_text_usable(cleaned):
                return cleaned
        except Exception:
            continue
    return best


def _ocr_pil_tile_tesseract(tile) -> str:
    png_bytes = _encode_pil_image(tile, max_edge=2240, min_width_upscale=760, autocontrast=True, out_format='PNG')
    return _ocr_encoded_bytes_tesseract(png_bytes or b'')


def _ocr_image_tesseract(raw_bytes: bytes) -> str:
    jpeg_tiles = _slice_and_encode_jpeg_tiles_low_mem(raw_bytes, max_tiles=8, max_edge=2240, jpeg_quality=90)
    if not jpeg_tiles:
        return ''
    parts = [t for t in (_ocr_encoded_bytes_tesseract(jb) for jb in jpeg_tiles) if t]
    return '\n'.join(parts).strip()


def extract_image_text(
    app,
    db,
    *,
    raw_bytes: bytes,
    filename: str = 'image.png',
    enable_vision: bool = True,
    prefer_vision: bool = False,
    max_chars: int = 48000,
) -> dict[str, Any]:
    """Recognize text & visual facts from an image (including rotated photos & ultra-tall WeChat screenshots) via low-RAM tiled Vision LLM + OCR."""
    from concurrent.futures import ThreadPoolExecutor

    jpeg_tiles = _slice_and_encode_jpeg_tiles_low_mem(
        raw_bytes,
        max_tiles=14,
        max_edge=2240,
        jpeg_quality=88,
    )
    if not jpeg_tiles:
        return {
            'text': '',
            'method': 'ocr_low_confidence',
            'inner_files': [],
            'pages_ocr': 0,
        }

    total_tiles = len(jpeg_tiles)
    vision_available = False
    if enable_vision and app is not None and db is not None:
        from .ai_pipeline import get_vision_llm_configs

        vision_available = bool(get_vision_llm_configs(app, db))

    # For medical reports / clinical long-screenshots (`prefer_vision=True`), NEVER short-circuit to Tesseract
    # because Tesseract loses colored abnormal arrows (↑/↓), scrambles multi-column lab tables, and garbles red stamps.
    ocr_parts: list[str] = []
    ocr_text = ''
    if not (prefer_vision and vision_available):
        for jb in jpeg_tiles:
            t_txt = _ocr_encoded_bytes_tesseract(jb)
            if t_txt:
                ocr_parts.append(t_txt)
        ocr_text = '\n'.join(ocr_parts).strip()

        if not prefer_vision:
            if total_tiles == 1 and _is_ocr_text_usable(ocr_text):
                return {
                    'text': ocr_text[:max_chars],
                    'method': 'tesseract',
                    'inner_files': [],
                    'pages_ocr': 1,
                }
            if total_tiles > 1 and all(_is_ocr_text_usable(p) for p in ocr_parts) and len(ocr_parts) == total_tiles:
                return {
                    'text': ocr_text[:max_chars],
                    'method': 'tesseract',
                    'inner_files': [],
                    'pages_ocr': total_tiles,
                }

    vision_parts: list[str] = []
    if vision_available:
        from .ai_pipeline import call_crm_vision_llm

        med_prompt_tpl = (
            '请逐行完整识别医疗/体检图片「{tname}」中的所有文字、表格数据与印章旁结论，切勿遗漏任何一项异常！\n'
            '必须完整保留：\n'
            '1. 受检人/患者本人真实姓名（重点识别表头或正文中的“姓名：XXX / 患者姓名：XXX / 受检人：XXX”，注意区分并保留“报告者/审核者/检验者/申请医生”原始标签，切勿混淆）、性别、年龄、医院/申请科室（如家庭病床科/门诊/住院）、报告日期时间、检查/检验单类别；\n'
            '2. 所有带 ↑、↓、+、阳性、弱阳性、偏高、偏低、异常颜色高亮的检验项目（逐项写出：项目名称、检测结果、箭头/标记、单位、参考范围），以及关键器官/阴性筛查结论；\n'
            '3. 诊断证明、出院/入院记录、门诊病历、影像超声描述与结论、医嘱建议及红色公章覆盖区域的全部可辨认诊断文字。'
        )
        encoded_tiles: list[tuple[int, str, bytes]] = [
            (idx, (filename if total_tiles == 1 else f'{filename}（分段{idx}/{total_tiles}）'), jb)
            for idx, jb in enumerate(jpeg_tiles, start=1)
        ]

        session_cls = getattr(getattr(app, 'state', None), 'Session', None)
        if len(encoded_tiles) > 1 and session_cls is not None:
            def _run_tile_vision(item: tuple[int, str, bytes]) -> tuple[int, str]:
                t_idx, t_name, j_bytes = item
                with session_cls() as tile_db:
                    res_txt = (
                        call_crm_vision_llm(
                            app,
                            tile_db,
                            image_bytes=j_bytes,
                            mime_type='image/jpeg',
                            filename=t_name,
                            prompt=med_prompt_tpl.format(tname=t_name) if prefer_vision else '',
                            max_tokens=3200,
                        )
                        or ''
                    ).strip()
                    if not res_txt:
                        res_txt = _ocr_encoded_bytes_tesseract(j_bytes)
                    return t_idx, res_txt

            with ThreadPoolExecutor(max_workers=min(2, len(encoded_tiles))) as pool:
                ordered = sorted(pool.map(_run_tile_vision, encoded_tiles), key=lambda x: x[0])
            vision_parts = [(f'【分段 {i}/{total_tiles}】\n{txt}' if total_tiles > 1 else txt) for i, txt in ordered if txt]
        else:
            for t_idx, t_name, j_bytes in encoded_tiles:
                v_txt = (
                    call_crm_vision_llm(
                        app,
                        db,
                        image_bytes=j_bytes,
                        mime_type='image/jpeg',
                        filename=t_name,
                        prompt=med_prompt_tpl.format(tname=t_name) if prefer_vision else '',
                        max_tokens=3200,
                    )
                    or ''
                ).strip()
                if not v_txt:
                    v_txt = _ocr_encoded_bytes_tesseract(j_bytes)
                if v_txt:
                    vision_parts.append(f'【分段 {t_idx}/{total_tiles}】\n{v_txt}' if total_tiles > 1 else v_txt)

    vision_text = '\n\n'.join(vision_parts).strip()
    if vision_text:
        method = 'vision_llm' if prefer_vision or not ocr_text else 'tesseract+vision_llm'
        return {
            'text': vision_text[:max_chars],
            'method': method,
            'inner_files': [],
            'pages_ocr': len(vision_parts),
        }

    if not ocr_text:
        for jb in jpeg_tiles:
            t_txt = _ocr_encoded_bytes_tesseract(jb)
            if t_txt:
                ocr_parts.append(t_txt)
        ocr_text = '\n'.join(ocr_parts).strip()

    # If Vision LLM is unavailable, keep Tesseract output when it captured plausible words/numbers
    cjk, alnum, ratio = _meaningful_char_stats(ocr_text)
    if ocr_text and (cjk >= 4 or alnum >= 8) and ratio >= 0.36:
        return {
            'text': ocr_text[:max_chars],
            'method': 'tesseract',
            'inner_files': [],
            'pages_ocr': max(1, len(ocr_parts)),
        }
    return {
        'text': '',
        'method': 'ocr_low_confidence',
        'inner_files': [],
        'pages_ocr': 0,
    }


def _clean_pdf_text(raw: str) -> str:
    if not raw:
        return ''
    # Strip unmapped CID font placeholders (\ufffd, \uffff, Private Use Area \ue000-\uf8ff) and control chars
    cleaned = re.sub(r'[\ufffd\ufffe\uffff\ue000-\uf8ff\x00-\x08\x0b\x0c\x0e-\x1f]+', ' ', raw)
    cleaned = re.sub(r'[·.。…_\-—]{8,}', ' ', cleaned)
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned)
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    return '\n'.join(lines).strip()


def _rasterize_pdf_pages_pdftoppm(raw_bytes: bytes, max_pages: int) -> list[tuple[int, bytes]]:
    """Render first `max_pages` of a scanned/custom-font PDF to PNG bytes via `pdftoppm` when installed."""
    pdftoppm_bin = shutil.which('pdftoppm')
    if not pdftoppm_bin:
        for cand in ('/opt/homebrew/bin/pdftoppm', '/usr/local/bin/pdftoppm', '/usr/bin/pdftoppm'):
            if Path(cand).is_file():
                pdftoppm_bin = cand
                break
    if not pdftoppm_bin:
        return []
    out: list[tuple[int, bytes]] = []
    try:
        with tempfile.TemporaryDirectory() as td:
            pdf_p = Path(td) / 'input.pdf'
            pdf_p.write_bytes(raw_bytes)
            prefix = Path(td) / 'page'
            subprocess.run(
                [pdftoppm_bin, '-png', '-r', '160', '-f', '1', '-l', str(max_pages), str(pdf_p), str(prefix)],
                capture_output=True,
                timeout=max(45, min(120, max_pages * 4)),
            )
            for idx, png_p in enumerate(sorted(Path(td).glob('page-*.png'))[:max_pages], start=1):
                data = png_p.read_bytes()
                if data:
                    out.append((idx, data))
    except Exception:
        return []
    return out


def _extract_pdf_text(
    app,
    db,
    *,
    filename: str,
    raw_bytes: bytes,
    enable_vision: bool,
    max_chars: int,
    max_pdf_pages: int | None = None,
) -> dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    total_pdf_pages = len(reader.pages)
    if total_pdf_pages > 500:
        raise ValueError('PDF页数超过500页')
    page_texts: list[str] = []
    raw_garbled_count = 0
    raw_nonspace_count = 0
    acc_len = 0
    for p in reader.pages:
        raw_page = p.extract_text() or ''
        raw_nonspace_count += len(re.sub(r'\s+', '', raw_page))
        raw_garbled_count += len(re.findall(r'[\ufffd\ufffe\uffff\ue000-\uf8ff]', raw_page))
        t = _clean_pdf_text(raw_page)
        if t:
            page_texts.append(t)
            acc_len += len(t)
            if acc_len >= max_chars + 2000:
                break
    combined = '\n\n'.join(page_texts).strip()
    cjk, alnum, _ = _meaningful_char_stats(combined)
    garbled_ratio = raw_garbled_count / float(max(1, raw_nonspace_count))
    if (cjk + alnum) >= 40 and garbled_ratio < 0.22:
        return {
            'text': combined[:max_chars],
            'method': 'pdf_text',
            'inner_files': [],
            'pages_ocr': 0,
            'total_pdf_pages': total_pdf_pages,
            'pdf_full_read': True,
        }

    # Scanned / image-only / custom-font garbled PDF fallback:
    # 1) Try full-page rasterization via `pdftoppm` (works even for vector-glyph / CCITT / tiled PDFs)
    # 2) Fall back to inspecting embedded `page.images` via pypdf
    eff_max_pages = max(1, min(40, int(max_pdf_pages or MAX_PDF_OCR_PAGES)))
    eff_max_images = max(eff_max_pages, MAX_PDF_OCR_IMAGES, eff_max_pages + 6)
    ocr_sections: list[str] = []
    if combined and garbled_ratio < 0.5:
        ocr_sections.append(combined)
    images_processed = 0
    used_vision = False

    raster_pages = _rasterize_pdf_pages_pdftoppm(raw_bytes, eff_max_pages)
    session_cls = getattr(getattr(app, 'state', None), 'Session', None)
    if raster_pages:
        per_page_chars = max(2400, max_chars // max(4, min(len(raster_pages), 16)))

        def _ocr_raster_page(item: tuple[int, bytes]) -> tuple[int, dict[str, Any]]:
            p_idx, png_b = item
            if session_cls is not None:
                with session_cls() as page_db:
                    return p_idx, extract_image_text(
                        app,
                        page_db,
                        raw_bytes=png_b,
                        filename=f'{filename}#第{p_idx}页.png',
                        enable_vision=enable_vision,
                        prefer_vision=bool(enable_vision),
                        max_chars=per_page_chars,
                    )
            return p_idx, extract_image_text(
                app,
                db,
                raw_bytes=png_b,
                filename=f'{filename}#第{p_idx}页.png',
                enable_vision=enable_vision,
                prefer_vision=bool(enable_vision),
                max_chars=per_page_chars,
            )

        images_processed = len(raster_pages)
        if enable_vision and session_cls is not None and len(raster_pages) > 1:
            with ThreadPoolExecutor(max_workers=min(3, len(raster_pages))) as pool:
                page_results = list(pool.map(_ocr_raster_page, raster_pages))
        else:
            page_results = [_ocr_raster_page(it) for it in raster_pages]
        for page_idx, res in sorted(page_results, key=lambda x: x[0]):
            if res.get('method') in ('vision_llm', 'tesseract+vision_llm'):
                used_vision = True
            if res.get('text'):
                ocr_sections.append(f'### 第 {page_idx} 页（页面图像识别）\n{res["text"]}')
    else:
        embedded_jobs: list[tuple[int, str, bytes]] = []
        for page_idx, page in enumerate(reader.pages[:eff_max_pages], start=1):
            if len(embedded_jobs) >= eff_max_images:
                break
            try:
                page_imgs = list(page.images)
            except Exception:
                continue
            for img_obj in page_imgs:
                if len(embedded_jobs) >= eff_max_images:
                    break
                data = getattr(img_obj, 'data', None)
                if not isinstance(data, (bytes, bytearray)) or len(data) < 2048:
                    continue
                embedded_jobs.append((page_idx, str(getattr(img_obj, 'name', 'img')), bytes(data)))

        per_img_chars = max(2400, max_chars // max(4, min(len(embedded_jobs), 16)))

        def _ocr_embedded(job: tuple[int, str, bytes]) -> tuple[int, dict[str, Any]]:
            p_idx, img_nm, img_b = job
            if session_cls is not None:
                with session_cls() as page_db:
                    return p_idx, extract_image_text(
                        app,
                        page_db,
                        raw_bytes=img_b,
                        filename=f'{filename}#p{p_idx}_{img_nm}',
                        enable_vision=enable_vision,
                        prefer_vision=bool(enable_vision),
                        max_chars=per_img_chars,
                    )
            return p_idx, extract_image_text(
                app,
                db,
                raw_bytes=img_b,
                filename=f'{filename}#p{p_idx}_{img_nm}',
                enable_vision=enable_vision,
                prefer_vision=bool(enable_vision),
                max_chars=per_img_chars,
            )

        images_processed = len(embedded_jobs)
        if enable_vision and session_cls is not None and len(embedded_jobs) > 1:
            with ThreadPoolExecutor(max_workers=min(3, len(embedded_jobs))) as pool:
                emb_results = list(pool.map(_ocr_embedded, embedded_jobs))
        else:
            emb_results = [_ocr_embedded(j) for j in embedded_jobs]

        by_page: dict[int, list[str]] = {}
        for page_idx, res in emb_results:
            if res.get('method') in ('vision_llm', 'tesseract+vision_llm'):
                used_vision = True
            if res.get('text'):
                by_page.setdefault(page_idx, []).append(res['text'])
        for page_idx in sorted(by_page):
            ocr_sections.append(f'### 第 {page_idx} 页（扫描件识别）\n' + '\n'.join(by_page[page_idx]))

    final_txt = '\n\n'.join(ocr_sections).strip()
    full_read = total_pdf_pages <= eff_max_pages
    if final_txt and images_processed > 0:
        return {
            'text': final_txt[:max_chars],
            'method': 'pdf_vision' if used_vision else 'pdf_ocr',
            'inner_files': [],
            'pages_ocr': images_processed,
            'total_pdf_pages': total_pdf_pages,
            'pdf_full_read': full_read,
        }
    return {
        'text': combined[:max_chars],
        'method': 'pdf_text' if combined else 'empty',
        'inner_files': [],
        'pages_ocr': 0,
        'total_pdf_pages': total_pdf_pages,
        'pdf_full_read': full_read,
    }


def _extract_docx_text(raw_bytes: bytes, max_chars: int) -> dict[str, Any]:
    from docx import Document

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
        _verify_zip_uncompressed(z, MAX_DOC_UNCOMPRESSED)
    doc = Document(io.BytesIO(raw_bytes))
    lines: list[str] = []
    for p in doc.paragraphs:
        t = p.text.strip()
        if t:
            lines.append(t)
    for tbl in doc.tables:
        for row in tbl.rows:
            cells = [c.text.strip().replace('\n', ' ') for c in row.cells]
            if any(cells):
                lines.append(' | '.join(cells))
    text = '\n'.join(lines).strip()
    return {'text': text[:max_chars], 'method': 'docx' if text else 'empty', 'inner_files': [], 'pages_ocr': 0}


def _format_excel_cell(val: Any) -> str:
    if val is None:
        return ''
    if isinstance(val, bool):
        return '是' if val else '否'
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return f'{val:.4f}'.rstrip('0').rstrip('.')
    s = str(val).strip()
    return re.sub(r'\s+', ' ', s)


def _extract_xlsx_text(raw_bytes: bytes, max_chars: int) -> dict[str, Any]:
    import openpyxl

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
        _verify_zip_uncompressed(z, MAX_DOC_UNCOMPRESSED)
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    sections: list[str] = []
    total_len = 0
    try:
        for sheet_name in wb.sheetnames[:15]:
            ws = wb[sheet_name]
            rows_out: list[str] = []
            for row in ws.iter_rows(values_only=True):
                cells = [_format_excel_cell(c) for c in list(row)[:30]]
                # Trim trailing empty cells
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    rows_out.append(' | '.join(cells))
                if len(rows_out) >= 250:
                    rows_out.append('…（后续行已省略）')
                    break
            if rows_out:
                block = f'### 工作表：{sheet_name}\n' + '\n'.join(rows_out)
                sections.append(block)
                total_len += len(block)
                if total_len >= max_chars:
                    break
    finally:
        wb.close()
    text = '\n\n'.join(sections).strip()
    return {'text': text[:max_chars], 'method': 'xlsx' if text else 'empty', 'inner_files': [], 'pages_ocr': 0}


def _extract_html_table_fallback(decoded: str) -> str:
    rows: list[str] = []
    for tr in re.findall(r'<tr[^>]*>([\s\S]*?)</tr>', decoded, flags=re.I):
        cells = [
            re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', td))).strip()
            for td in re.findall(r'<t[hd][^>]*>([\s\S]*?)</t[hd]>', tr, flags=re.I)
        ]
        if any(cells):
            rows.append(' | '.join(cells))
    if rows:
        return '\n'.join(rows)
    plain = re.sub(r'<[^>]+>', ' ', decoded)
    return re.sub(r'\s+', ' ', html.unescape(plain)).strip()


def _extract_ole_binary_strings(raw_bytes: bytes, max_chars: int) -> str:
    """Safe pure-Python fallback to recover Chinese/English text runs from legacy OLE2 .doc/.xls files."""
    chunks: list[str] = []
    # UTF-16LE sequences (used natively by MS Word .doc & BIFF8 .xls Unicode strings)
    for m in re.finditer(rb'(?:[\x20-\x7e]\x00|[\x00-\xff][\x4e-\x9f]|[\x00-\xff][\x30-\x30]){4,}', raw_bytes):
        try:
            s = m.group(0).decode('utf-16le', errors='ignore').strip()
        except Exception:
            continue
        s = re.sub(r'\s+', ' ', s)
        cjk, alnum, ratio = _meaningful_char_stats(s)
        if (cjk >= 2 or alnum >= 6) and ratio >= 0.65 and not re.search(
            r'^(Root Entry|Workbook|WordDocument|CompObj|SummaryInformation|Microsoft|Times New Roman|Calibri|SimSun|Arial)',
            s,
            flags=re.I,
        ):
            chunks.append(s)
    deduped = list(dict.fromkeys(chunks))
    return '\n'.join(deduped)[:max_chars].strip()


def _extract_xls_text(raw_bytes: bytes, max_chars: int) -> dict[str, Any]:
    # Some `.xls` files are actually XLSX zips, HTML tables, XML spreadsheets, or CSV/TSV
    if raw_bytes[:2] == b'PK':
        try:
            return _extract_xlsx_text(raw_bytes, max_chars)
        except Exception:
            pass
    head = raw_bytes[:1024].lstrip()
    if head.startswith(b'<') or b'<table' in raw_bytes[:4096].lower():
        decoded = _decode_text_bytes(raw_bytes)
        txt = _extract_html_table_fallback(decoded)
        if txt:
            return {'text': txt[:max_chars], 'method': 'xls_fallback', 'inner_files': [], 'pages_ocr': 0}
    if not raw_bytes.startswith(b'\xd0\xcf\x11\xe0'):
        decoded = _decode_text_bytes(raw_bytes).strip()
        cjk, alnum, ratio = _meaningful_char_stats(decoded[:2000])
        if (cjk + alnum) >= 10 and ratio >= 0.55:
            return {'text': decoded[:max_chars], 'method': 'xls_fallback', 'inner_files': [], 'pages_ocr': 0}
    txt = _extract_ole_binary_strings(raw_bytes, max_chars)
    return {'text': txt[:max_chars], 'method': 'xls_fallback' if txt else 'empty', 'inner_files': [], 'pages_ocr': 0}


def _extract_pptx_xml_paragraphs(xml_bytes: bytes) -> list[str]:
    root = ET.fromstring(xml_bytes)
    lines: list[str] = []
    # Collect paragraphs (`{...}p`) so text runs inside a bullet/line stay joined naturally
    for elem in root.iter():
        tag = elem.tag.split('}')[-1]
        if tag == 'p':
            runs = [
                child.text
                for child in elem.iter()
                if child.tag.split('}')[-1] == 't' and child.text
            ]
            line = ''.join(runs).strip()
            if line:
                lines.append(line)
    return lines


def _extract_pptx_text(raw_bytes: bytes, max_chars: int) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
        _verify_zip_uncompressed(z, MAX_DOC_UNCOMPRESSED)
        names = z.namelist()
        slide_pairs: list[tuple[int, str]] = []
        notes_map: dict[int, str] = {}
        for nm in names:
            m_slide = re.fullmatch(r'ppt/slides/slide(\d+)\.xml', nm)
            if m_slide:
                slide_pairs.append((int(m_slide.group(1)), nm))
            m_note = re.fullmatch(r'ppt/notesSlides/notesSlide(\d+)\.xml', nm)
            if m_note:
                notes_map[int(m_note.group(1))] = nm
        slide_pairs.sort(key=lambda x: x[0])

        sections: list[str] = []
        total_len = 0
        for slide_no, slide_path in slide_pairs[:100]:
            try:
                lines = _extract_pptx_xml_paragraphs(z.read(slide_path))
            except Exception:
                lines = []
            note_lines: list[str] = []
            if slide_no in notes_map:
                try:
                    note_lines = _extract_pptx_xml_paragraphs(z.read(notes_map[slide_no]))
                except Exception:
                    note_lines = []
            if lines or note_lines:
                block_parts = [f'### 幻灯片第 {slide_no} 页']
                if lines:
                    block_parts.append('\n'.join(lines))
                if note_lines:
                    block_parts.append('【备注】' + ' '.join(note_lines))
                block = '\n'.join(block_parts)
                sections.append(block)
                total_len += len(block)
                if total_len >= max_chars:
                    break
    text = '\n\n'.join(sections).strip()
    return {'text': text[:max_chars], 'method': 'pptx' if text else 'empty', 'inner_files': [], 'pages_ocr': 0}


def _strip_rtf_pure_python(raw_bytes: bytes) -> str:
    """Decode Chinese/English RTF without external tools."""
    src = raw_bytes.decode('latin-1', errors='ignore')
    # Remove known non-content header groups like fonttbl / colortbl / stylesheet / pict
    src = re.sub(r'\{\\\*?(?:fonttbl|colortbl|stylesheet|info|pict|header|footer|object)[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', '', src, flags=re.I)

    # Decode consecutive `\'hh` hex bytes as GB18030
    def _decode_hex_run(m: re.Match[str]) -> str:
        hex_pairs = re.findall(r"\\'([0-9a-fA-F]{2})", m.group(0))
        b = bytes(int(h, 16) for h in hex_pairs)
        return _decode_text_bytes(b)

    src = re.sub(r"(?:\\'[0-9a-fA-F]{2})+", _decode_hex_run, src)
    # Decode `\uNNNN?` Unicode escapes
    def _decode_uni(m: re.Match[str]) -> str:
        code = int(m.group(1))
        if code < 0:
            code += 65536
        try:
            return chr(code)
        except ValueError:
            return ''

    src = re.sub(r'\\u(-?\d+)\??', _decode_uni, src)
    src = re.sub(r'\\(?:par|line)\b\s?', '\n', src)
    src = re.sub(r'\\tab\b\s?', '\t', src)
    src = re.sub(r'\\[a-zA-Z]+-?\d*\s?', '', src)
    src = src.replace('{', '').replace('}', '').replace('\\~', ' ')
    lines = [re.sub(r'\s+', ' ', ln).strip() for ln in src.splitlines()]
    return '\n'.join(ln for ln in lines if ln).strip()


def _extract_doc_or_rtf_text(raw_bytes: bytes, ext: str, max_chars: int) -> dict[str, Any]:
    if ext == '.doc' and raw_bytes[:2] == b'PK':
        try:
            return _extract_docx_text(raw_bytes, max_chars)
        except Exception:
            pass
    is_rtf = ext == '.rtf' or raw_bytes[:8].lstrip().startswith(b'{\\rtf')
    # Prefer macOS built-in `textutil` when available (handles .doc and .rtf accurately)
    textutil_bin = shutil.which('textutil')
    if textutil_bin:
        suffix = '.rtf' if is_rtf else '.doc'
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
                tmp.write(raw_bytes)
                tmp.flush()
                proc = subprocess.run(
                    [textutil_bin, '-convert', 'txt', '-stdout', tmp.name],
                    capture_output=True,
                    timeout=15,
                )
                if proc.returncode == 0:
                    txt = proc.stdout.decode('utf-8', errors='replace').strip()
                    if txt:
                        return {
                            'text': txt[:max_chars],
                            'method': 'rtf' if is_rtf else 'doc_textutil',
                            'inner_files': [],
                            'pages_ocr': 0,
                        }
        except Exception:
            pass
    # Linux `antiword` / `catdoc` fallback for `.doc`
    if not is_rtf:
        for tool in ('antiword', 'catdoc'):
            tbin = shutil.which(tool)
            if not tbin:
                continue
            try:
                with tempfile.NamedTemporaryFile(suffix='.doc', delete=True) as tmp:
                    tmp.write(raw_bytes)
                    tmp.flush()
                    proc = subprocess.run([tbin, tmp.name], capture_output=True, timeout=15)
                    if proc.returncode == 0:
                        txt = _decode_text_bytes(proc.stdout).strip()
                        if txt:
                            return {'text': txt[:max_chars], 'method': 'doc_textutil', 'inner_files': [], 'pages_ocr': 0}
            except Exception:
                pass
    if is_rtf:
        txt = _strip_rtf_pure_python(raw_bytes)
        return {'text': txt[:max_chars], 'method': 'rtf' if txt else 'empty', 'inner_files': [], 'pages_ocr': 0}
    if b'<html' in raw_bytes[:2048].lower() or b'<body' in raw_bytes[:2048].lower():
        txt = _extract_html_table_fallback(_decode_text_bytes(raw_bytes))
        return {'text': txt[:max_chars], 'method': 'doc_fallback' if txt else 'empty', 'inner_files': [], 'pages_ocr': 0}
    txt = _extract_ole_binary_strings(raw_bytes, max_chars)
    return {'text': txt[:max_chars], 'method': 'doc_fallback' if txt else 'empty', 'inner_files': [], 'pages_ocr': 0}


def _extract_zip_text(
    app,
    db,
    *,
    filename: str,
    raw_bytes: bytes,
    enable_vision: bool,
    max_chars: int,
    depth: int,
) -> dict[str, Any]:
    if depth > 2:
        return {'text': '', 'method': 'zip_extract', 'inner_files': [], 'pages_ocr': 0}
    inner_files: list[str] = []
    sections: list[str] = []
    total_uncompressed = 0
    total_ocr = 0
    images_done = 0

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            rel = _decode_zip_filename(info).replace('\\', '/').lstrip('/')
            if not rel or '..' in PurePosixPath(rel).parts or _is_os_junk(rel):
                continue
            inner_files.append(rel)
            if len(inner_files) > MAX_ZIP_INNER_FILES:
                continue
            inner_ext = PurePosixPath(rel).suffix.lower()
            if inner_ext not in EXTRACTABLE_FILE_EXTENSIONS:
                continue
            if inner_ext in IMAGE_EXTENSIONS and images_done >= MAX_ZIP_INNER_IMAGES:
                continue
            remaining = MAX_ZIP_TOTAL_UNCOMPRESSED - total_uncompressed
            if remaining <= 0:
                break
            try:
                with z.open(info) as stream:
                    inner_bytes = stream.read(min(15 * 1024 * 1024, remaining) + 1)
            except Exception:
                continue
            if len(inner_bytes) > min(15 * 1024 * 1024, remaining):
                continue
            total_uncompressed += len(inner_bytes)
            if inner_ext in IMAGE_EXTENSIONS:
                images_done += 1
            sub = extract_attachment_text(
                app,
                db,
                filename=PurePosixPath(rel).name,
                raw_bytes=inner_bytes,
                enable_vision=enable_vision,
                max_chars=max(1200, max_chars // 3),
                _depth=depth + 1,
            )
            total_ocr += int(sub.get('pages_ocr') or 0)
            sub_txt = str(sub.get('text') or '').strip()
            if sub_txt:
                tag = '（图片识别）' if inner_ext in IMAGE_EXTENSIONS else ''
                sections.append(f'### 压缩包内文件：{rel}{tag}\n{sub_txt}')

    header_lines: list[str] = []
    if inner_files:
        shown = inner_files[:MAX_ZIP_INNER_FILES]
        header_lines.append(f'压缩包内文件清单（共 {len(inner_files)} 个）：')
        for idx, nm in enumerate(shown, start=1):
            header_lines.append(f'- {idx}. {nm}')
        if len(inner_files) > MAX_ZIP_INNER_FILES:
            header_lines.append(f'- …其余 {len(inner_files) - MAX_ZIP_INNER_FILES} 个文件已省略')
    combined_parts = []
    if header_lines:
        combined_parts.append('\n'.join(header_lines))
    combined_parts.extend(sections)
    combined = '\n\n'.join(combined_parts).strip()
    return {
        'text': combined[:max_chars],
        'method': 'zip_extract' if combined else 'empty',
        'inner_files': inner_files[:50],
        'pages_ocr': total_ocr,
    }


def extract_attachment_text(
    app,
    db,
    *,
    filename: str,
    raw_bytes: bytes,
    enable_vision: bool = True,
    prefer_vision: bool = False,
    max_chars: int = 24000,
    max_pdf_pages: int | None = None,
    _depth: int = 0,
) -> dict[str, Any]:
    """Extract readable text from any supported CRM attachment (docs, spreadsheets, decks, ZIPs, scanned PDFs, images)."""
    if not raw_bytes:
        return {'text': '', 'method': 'empty', 'inner_files': [], 'pages_ocr': 0}
    ext = PurePosixPath(str(filename or '').replace('\\', '/')).suffix.lower()
    try:
        if ext in IMAGE_EXTENSIONS:
            return extract_image_text(
                app,
                db,
                raw_bytes=raw_bytes,
                filename=filename,
                enable_vision=enable_vision,
                prefer_vision=prefer_vision,
                max_chars=min(max_chars, 48000),
            )
        if ext in TEXT_EXTENSIONS:
            txt = _decode_text_bytes(raw_bytes)
            if ext == '.json':
                try:
                    txt = json.dumps(json.loads(txt), ensure_ascii=False, indent=2)
                except Exception:
                    pass
            txt = txt.strip()
            return {'text': txt[:max_chars], 'method': 'text' if txt else 'empty', 'inner_files': [], 'pages_ocr': 0}
        if ext == '.pdf':
            return _extract_pdf_text(
                app,
                db,
                filename=filename,
                raw_bytes=raw_bytes,
                enable_vision=enable_vision,
                max_chars=max_chars,
                max_pdf_pages=max_pdf_pages,
            )
        if ext == '.docx':
            return _extract_docx_text(raw_bytes, max_chars)
        if ext in ('.xlsx', '.xlsm'):
            return _extract_xlsx_text(raw_bytes, max_chars)
        if ext == '.xls':
            return _extract_xls_text(raw_bytes, max_chars)
        if ext == '.pptx':
            return _extract_pptx_text(raw_bytes, max_chars)
        if ext in ('.doc', '.rtf'):
            return _extract_doc_or_rtf_text(raw_bytes, ext, max_chars)
        if ext == '.zip':
            return _extract_zip_text(
                app,
                db,
                filename=filename,
                raw_bytes=raw_bytes,
                enable_vision=enable_vision,
                max_chars=max_chars,
                depth=_depth,
            )
        return {'text': '', 'method': 'unsupported', 'inner_files': [], 'pages_ocr': 0}
    except Exception:
        return {'text': '', 'method': 'empty', 'inner_files': [], 'pages_ocr': 0}
