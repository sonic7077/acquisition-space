#!/usr/bin/env python3
"""聊天往来文件提取与智能分类归档（prepare_files.py · v1.2.7）：
定位会话中互发的文件消息、视频消息与分享链接 -> 按「业务语义 + 文件类型」双层规则自动分类 ->
从 xwechat_files/<账号>/msg/{file,video}/ 提取本地已缓存原件 ->
针对聊天中的客户资料 .zip 压缩包（含历史遗留未解压压缩包）自动安全解压（兼容 Windows GBK 中文文件名与一层嵌套压缩包），将压缩包内每份文件单独识别并按真实类别归入 <out-dir>/files/<分类目录>/，并清理只读原压缩包 ->
产出 <out-dir>/files/manifest.json 与 <out-dir>/files/文件分类归档清单.md。

原理（微信 4.x Windows / macOS 通用）：
  * 文件消息：(local_type & 0xFFFFFFFF) == 49 且 (local_type >> 32) == 6
    XML 含 <title>原文件名</title>、<totallen>字节数</totallen>、<md5>文件md5</md5>、<des>说明</des>
    原件缓存：<微信数据根>/xwechat_files/<账号>/msg/file/<YYYY-MM>/（明文未加密）
  * 视频消息：(local_type & 0xFFFFFFFF) == 43
    XML 含 <videomsg md5="..." rawmd5="..." length="..." rawlength="..." playlength="..." />
    原件缓存：<微信数据根>/xwechat_files/<账号>/msg/video/<YYYY-MM>/*.mp4
  * 链接/小程序/合并转发：(local_type & 0xFFFFFFFF) == 49 且 sub in (5, 19, 33, 36, 51)
    自动提取标题、URL、摘要并按业务类别归入清单。

十类归档目录（优先按业务语义识别，兜底按文件形态归类）：
  1. 体检与医疗     (medical)          — 体检报告、病历、门诊/出院小结、超声/CT/核磁/化验单、复查记录
  2. 保单与核保理赔 (policy)           — 电子保单、保险合同、批单、条款、健告、核保结论、理赔材料
  3. 方案与计划书   (proposal)         — 保障配置方案、计划书、保费测算表、产品对比表、家庭保障规划
  4. 身份与资质证件 (identity_cert)    — 身份证、户口本、出生证、在职/收入证明、流水、营业执照、认证材料
  5. 合同与财务票据 (contract_finance) — 协议合同、发票、收据、账单、报价单、付款回单、税单
  6. 表格与数据     (spreadsheet)      — .xlsx / .xls / .csv / .tsv / .numbers / .et
  7. 演示与讲义     (presentation)     — .pptx / .ppt / .key / .dps
  8. 文档与资料     (document)         — .pdf / .docx / .doc / .txt / .md / .rtf / .wps / .ofd / .pages
  9. 音视频与媒体   (media_av)         — 聊天视频消息及 .mp4 / .mov / .avi / .mkv / .mp3 / .m4a / .wav
  10. 压缩包与附件  (archive_other)    — .zip / .rar / .7z / .tar / .gz 及其他未知格式附件
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import html
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import zipfile

SKILL_VERSION = "1.2.7"

ZIP_MAX_FILES = 60
ZIP_MAX_SINGLE_BYTES = 30 * 1024 * 1024
ZIP_MAX_TOTAL_BYTES = 120 * 1024 * 1024
ZIP_CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".bat", ".cmd", ".ps1",
    ".go", ".rs", ".java", ".c", ".cpp", ".h", ".hpp", ".rb", ".php",
    ".css", ".scss", ".yaml", ".yml", ".toml", ".ini", ".lock", ".gitignore",
}
ZIP_DOC_MEDIA_EXTS = {
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".csv", ".pptx", ".ppt",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".tif", ".tiff",
    ".mp4", ".mov", ".mp3", ".m4a", ".wav", ".ofd", ".rtf", ".wps",
    ".pages", ".numbers", ".key",
}
BUSINESS_CATEGORY_KEYS = {"medical", "policy", "proposal", "identity_cert", "contract_finance"}

try:
    import zstandard
    DZ = zstandard.ZstdDecompressor()
except ImportError:
    DZ = None

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

CATEGORY_ORDER: list[tuple[str, str]] = [
    ("medical", "体检与医疗"),
    ("policy", "保单与核保理赔"),
    ("proposal", "方案与计划书"),
    ("identity_cert", "身份与资质证件"),
    ("contract_finance", "合同与财务票据"),
    ("spreadsheet", "表格与数据"),
    ("presentation", "演示与讲义"),
    ("document", "文档与资料"),
    ("media_av", "音视频与媒体"),
    ("archive_other", "压缩包与附件"),
]
CATEGORY_LABELS: dict[str, str] = dict(CATEGORY_ORDER)

BUSINESS_KEYWORD_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "proposal",
        (
            "方案", "计划书", "建议书", "保障配置", "家庭配置", "配置表",
            "测算", "保费测算", "对比表", "产品对比", "保障清单", "保障规划",
            "家庭保障", "报价方案", "预算规划", "1.0方案", "2.0方案", "配置建议",
        ),
    ),
    (
        "policy",
        (
            "保单", "电子保单", "电子保险单", "保险合同", "保险明细", "家庭保险",
            "医疗保险", "百万医疗", "长期医疗", "重大疾病保险", "重疾险", "意外险",
            "意外伤害保险", "定期寿险", "终身寿险", "年金保险", "批单", "保全",
            "理赔", "核保", "投保单", "投保确认", "健告", "健康告知", "免责",
            "保险条款", "产品条款", "条款", "费率表", "现金价值", "退保", "续保",
            "回执", "受益人", "赔付", "拒赔", "除外", "加费", "平安e生保", "e生保",
            "蓝医保", "好医保", "长相安", "尊享e生", "金医保", "人寿", "太平洋保险",
            "友邦", "同方全球", "中意人寿", "复星联合", "众安", "泰康", "信泰",
            "弘康", "大白", "新华保险", "人保",
        ),
    ),
    (
        "medical",
        (
            "体检", "病历", "门诊", "住院", "入院记录", "出院记录", "出院小结", "小结",
            "超声", "b超", "彩超", "核磁", "mri", "病理", "胃镜", "肠镜",
            "血常规", "尿常规", "生化", "肝功", "肾功", "甲功", "甲状腺", "乳腺",
            "乳癌", "肿瘤", "肺结节", "结节", "囊肿", "息肉", "肌瘤", "心电图",
            "化验", "检验报告", "检查单", "检查报告", "影像报告", "健康报告",
            "健康管理", "医学报告", "复查", "诊断", "处方", "就诊", "美年",
            "爱康", "慈铭", "瑞慈", "胸部ct", "头颅ct", "低剂量ct",
        ),
    ),
    (
        "identity_cert",
        (
            "身份证", "户口", "护照", "通行证", "出生证明", "出生医学证明",
            "结婚证", "营业执照", "在职证明", "工作证明", "收入证明",
            "银行流水", "工资流水", "银行卡", "资质", "执业证", "资格证",
            "证书", "认证材料", "授权书", "委托书", "监管截图",
        ),
    ),
    (
        "contract_finance",
        (
            "合同", "协议", "合作协议", "服务协议", "发票", "电子发票",
            "收据", "账单", "对账单", "报价单", "结算单", "付款回单",
            "转账凭证", "报销单", "完税证明", "税单",
        ),
    ),
]

SPREADSHEET_EXTS = {".xlsx", ".xls", ".csv", ".tsv", ".numbers", ".et"}
PRESENTATION_EXTS = {".pptx", ".ppt", ".key", ".dps"}
MEDIA_AV_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".dmg", ".pkg", ".exe", ".apk"}
DOCUMENT_EXTS = {
    ".pdf", ".docx", ".doc", ".txt", ".md", ".rtf", ".wps", ".pages", ".ofd",
    ".epub", ".html", ".htm", ".json", ".xml", ".png", ".jpg", ".jpeg", ".webp", ".gif",
}

LINK_SUBTYPES = {
    4: "视频链接",
    5: "链接",
    19: "合并转发",
    33: "小程序",
    36: "小程序",
    51: "视频号",
}


def classify_wechat_file(
    file_name: str,
    *,
    desc: str = "",
    context: str = "",
    msg_kind: str = "file",
) -> tuple[str, str]:
    """Classify a WeChat exchanged file/video/link into `(category_key, category_label)`.

    Priority:
      1. Filename + XML description matches business domain keywords (high precision)
      2. Neighboring chat context matches business domain keywords (when filename is generic like `scan01.pdf` or `文档.xlsx`)
      3. File extension / message kind fallback (`spreadsheet`, `presentation`, `media_av`, `archive_other`, `document`)
    """
    ext = os.path.splitext(file_name or "")[1].lower()
    primary_text = f"{file_name or ''} {desc or ''}".lower()
    context_text = (context or "").lower()

    # Check explicit CT medical scan mention in filename/desc
    if re.search(r"(?<![a-z0-9])ct(?![a-z0-9])", primary_text) and any(
        w in primary_text for w in ("报告", "检查", "影像", "肺", "胸", "头", "腹", "医院")
    ):
        return "medical", CATEGORY_LABELS["medical"]

    for cat_key, kw_tuple in BUSINESS_KEYWORD_RULES:
        if any(kw in primary_text for kw in kw_tuple):
            return cat_key, CATEGORY_LABELS[cat_key]

    # Secondary check on neighboring chat messages if filename itself was generic
    if context_text:
        for cat_key, kw_tuple in BUSINESS_KEYWORD_RULES:
            if any(kw in context_text for kw in kw_tuple):
                # Do not override pure video message to text doc category unless filename also exists
                if msg_kind == "video" and cat_key not in ("medical", "policy", "identity_cert"):
                    break
                return cat_key, CATEGORY_LABELS[cat_key]

    if msg_kind == "video" or ext in MEDIA_AV_EXTS:
        return "media_av", CATEGORY_LABELS["media_av"]
    if ext in SPREADSHEET_EXTS:
        return "spreadsheet", CATEGORY_LABELS["spreadsheet"]
    if ext in PRESENTATION_EXTS:
        return "presentation", CATEGORY_LABELS["presentation"]
    if ext in ARCHIVE_EXTS:
        return "archive_other", CATEGORY_LABELS["archive_other"]
    if ext in DOCUMENT_EXTS or msg_kind == "link":
        return "document", CATEGORY_LABELS["document"]
    return "archive_other", CATEGORY_LABELS["archive_other"]


def open_ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def find_msg_table(root: str, session: str):
    want = "Msg_" + hashlib.md5(session.encode()).hexdigest()
    for p in sorted(glob.glob(os.path.join(root, "**", "*.db"), recursive=True)):
        try:
            con = open_ro(p)
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (want,)
            ).fetchone()
            con.close()
            if row:
                return p, want
        except sqlite3.Error:
            continue
    return None, None


def load_name2id(db_path: str) -> dict[int, str]:
    con = open_ro(db_path)
    out: dict[int, str] = {}
    try:
        cols = [c[1] for c in con.execute('PRAGMA table_info("Name2Id")')]
        name_col = next((c for c in cols if c.lower() in ("user_name", "username", "name")), None)
        if name_col:
            for row in con.execute(f'SELECT rowid,"{name_col}" FROM Name2Id'):
                out[int(row[0])] = row[1]
    except sqlite3.Error:
        pass
    con.close()
    return out


def decompress(v, ct) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    raw = bytes(v)
    if (ct == 4 or raw[:4] == ZSTD_MAGIC) and DZ is not None:
        try:
            return DZ.decompress(raw, max_output_size=1 << 22).decode("utf-8", "replace")
        except Exception:
            try:
                return DZ.stream_reader(raw).read().decode("utf-8", "replace")
            except Exception:
                return ""
    return raw.decode("utf-8", "replace")


def pick_xml(xml: str, *names: str) -> str:
    for n in names:
        m = re.search(rf"<{n}>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{n}>", xml, re.S)
        if m and m.group(1).strip():
            return html.unescape(m.group(1)).strip()
        m2 = re.search(rf'{n}\s*=\s*"([^"]*)"', xml)
        if m2 and m2.group(1).strip():
            return html.unescape(m2.group(1)).strip()
    return ""


def _clean_wxid(name: str) -> str:
    """Strip ONLY the 4-hex account-dir suffix (`wxid_xxx_f6ce` -> `wxid_xxx`).

    NOTE: must be exactly 4 hex chars; a wider `{4,16}` wrongly turns `wxid_4400664007112` into `wxid`
    (the numeric body is valid hex), which breaks cache-dir matching and 我/对方 detection.
    """
    name = (name or "").rstrip("/\\")
    m = re.match(r"^(.+)_[0-9a-fA-F]{4}$", name)
    return m.group(1) if m else name


def _discover_wechat_roots(wechat_root: str = "") -> list[str]:
    if wechat_root:
        return [os.path.expanduser(wechat_root)]
    roots: list[str] = []
    try:
        import find_wechat
        roots = list(find_wechat.data_roots())
    except Exception:
        roots = []
    fallbacks = (
        (
            "~/Library/Containers/com.tencent.xinWeChat/Data/Documents",
            "~/Library/Containers/com.tencent.xinWeChat/Data/Library/Application Support/com.tencent.xinWeChat",
            "~/Documents",
        )
        if sys.platform == "darwin"
        else (r"D:\WeChat\信息存储", "~/Documents")
    )
    for d in fallbacks:
        ed = os.path.expanduser(d)
        if os.path.isdir(ed) and ed not in roots:
            roots.append(ed)
    return roots


def find_media_cache_dirs(
    wechat_root: str = "",
    self_wxid: str = "",
    session: str = "",
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Locate `(file_dirs, video_dirs)` across WeChat 4.x data roots."""
    roots = _discover_wechat_roots(wechat_root)
    clean_self = _clean_wxid(self_wxid) if self_wxid else ""
    sess_md5 = hashlib.md5(session.encode()).hexdigest() if session else ""

    def _collect(filter_self: bool) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        file_dirs: list[tuple[str, str]] = []
        video_dirs: list[tuple[str, str]] = []
        seen_f: set[str] = set()
        seen_v: set[str] = set()
        seen_acc: set[str] = set()

        for r in roots:
            # Handle both `<root>/xwechat_files/<account>` AND `<root>` already pointing directly to `xwechat_files`
            acc_candidates: list[str] = []
            if os.path.basename(r.rstrip("/\\")).lower() == "xwechat_files":
                acc_candidates.extend(sorted(glob.glob(os.path.join(r, "*"))))
            else:
                acc_candidates.extend(sorted(glob.glob(os.path.join(r, "xwechat_files", "*"))))
                acc_candidates.extend(sorted(glob.glob(os.path.join(r, "WeChat Files", "*"))))

            for acc in acc_candidates:
                if not os.path.isdir(acc) or acc in seen_acc:
                    continue
                seen_acc.add(acc)
                acc_wxid = _clean_wxid(os.path.basename(acc))
                if filter_self and clean_self and acc_wxid != clean_self:
                    continue
                f_cands = [
                    os.path.join(acc, "msg", "file"),
                    os.path.join(acc, "FileStorage", "File"),
                ]
                v_cands = [
                    os.path.join(acc, "msg", "video"),
                    os.path.join(acc, "FileStorage", "Video"),
                ]
                if sess_md5:
                    att_base = os.path.join(acc, "msg", "attach", sess_md5)
                    if os.path.isdir(att_base):
                        for sub_f in (
                            glob.glob(os.path.join(att_base, "*", "File"))
                            + glob.glob(os.path.join(att_base, "*", "file"))
                            + glob.glob(os.path.join(att_base, "*", "Rec"))
                        ):
                            f_cands.append(sub_f)
                        for sub_v in (
                            glob.glob(os.path.join(att_base, "*", "Video"))
                            + glob.glob(os.path.join(att_base, "*", "video"))
                        ):
                            v_cands.append(sub_v)
                for cand in f_cands:
                    if os.path.isdir(cand) and cand not in seen_f:
                        seen_f.add(cand)
                        file_dirs.append((cand, acc_wxid))
                for cand in v_cands:
                    if os.path.isdir(cand) and cand not in seen_v:
                        seen_v.add(cand)
                        video_dirs.append((cand, acc_wxid))
        return file_dirs, video_dirs

    file_dirs, video_dirs = _collect(filter_self=bool(clean_self))
    # Fallback: if explicit `--self-wxid` didn't match any account folder name, scan all local accounts
    if clean_self and not file_dirs and not video_dirs:
        file_dirs, video_dirs = _collect(filter_self=False)
    return file_dirs, video_dirs


def safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", (name or "").strip())
    return cleaned[:100] or "attachment.bin"


def _decode_zip_member_name(info: zipfile.ZipInfo) -> str:
    """Decode ZIP member names accurately (handling both UTF-8 flag and Windows GBK/GB18030 Chinese archives)."""
    raw_name = info.filename
    if info.flag_bits & 0x800:
        return raw_name
    try:
        raw_bytes = raw_name.encode("cp437")
    except UnicodeEncodeError:
        return raw_name
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_name


def _is_junk_zip_entry(rel_path: str) -> bool:
    norm = (rel_path or "").replace("\\", "/").strip("/")
    if not norm:
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p == ".." for p in parts):
        return True
    for p in parts:
        pl = p.lower()
        if pl in ("__macosx", ".ds_store", "thumbs.db", "desktop.ini", ".git"):
            return True
        if p.startswith("._") or p.startswith("~$"):
            return True
    return False


def _is_software_code_zip(valid_entries: list[tuple[str, int]]) -> bool:
    """Keep software/skill/source-code ZIPs intact in `压缩包与附件` instead of exploding source code files."""
    if not valid_entries:
        return False
    code_hits = 0
    for rel, _sz in valid_entries:
        base = os.path.basename(rel).lower()
        ext = os.path.splitext(base)[1].lower()
        if ext in ZIP_DOC_MEDIA_EXTS:
            return False
        if ext in ZIP_CODE_EXTS or base in ("skill.md", "package.json", "license", "readme.md", ".gitignore", "pyproject.toml"):
            code_hits += 1
    return code_hits > 0 and (code_hits / len(valid_entries)) >= 0.5


def _classify_zip_inner_file(
    inner_rel_path: str,
    inner_fname: str,
    *,
    zip_cat_key: str,
    zip_cat_label: str,
    desc: str = "",
    context: str = "",
) -> tuple[str, str]:
    """Classify one file unpacked from a chat ZIP archive.

    Priority:
      1. Inner filename's own business domain keywords (e.g. `平安e生保.pdf` -> policy, `病理1.jpg` -> medical)
      2. Inner subfolder path business keywords (e.g. `妈妈体检报告/IMG_01.jpg` -> medical, `本人保单/信泰.pdf` -> policy)
      3. Parent ZIP's business category when inner name is generic (e.g. `微信图片_001.jpg` inside `本人体检报告.zip` -> medical)
      4. Chat context & file extension fallback
    """
    k1, l1 = classify_wechat_file(inner_fname, desc="", context="", msg_kind="file")
    if k1 in BUSINESS_CATEGORY_KEYS:
        return k1, l1

    inner_dir = os.path.dirname(inner_rel_path.replace("\\", "/"))
    if inner_dir:
        k2, l2 = classify_wechat_file(inner_dir, desc="", context="", msg_kind="file")
        if k2 in BUSINESS_CATEGORY_KEYS:
            return k2, l2

    if zip_cat_key in BUSINESS_CATEGORY_KEYS:
        return zip_cat_key, zip_cat_label

    return classify_wechat_file(inner_fname, desc=desc, context=context, msg_kind="file")


def _build_unpacked_dest_name(ts_prefix: str, who: str, zip_stem: str, inner_rel: str, dest_dir: str) -> str:
    """Create a collision-safe filename preserving date, sender, parent zip/member hint, and original extension."""
    norm_rel = inner_rel.replace("\\", "/").strip("/")
    base_name = os.path.basename(norm_rel)
    stem_only, ext = os.path.splitext(base_name)
    parent_parts = [p for p in os.path.dirname(norm_rel).split("/") if p]
    slug_parts = [*parent_parts[-2:], stem_only]
    inner_slug = safe_filename("_".join(p for p in slug_parts if p))
    z_stem_clean = safe_filename(zip_stem)[:32]
    prefix = f"{ts_prefix}_{who}_{z_stem_clean}__" if z_stem_clean else f"{ts_prefix}_{who}_"
    max_inner = max(16, 118 - len(prefix) - len(ext))
    cand = f"{prefix}{inner_slug[:max_inner]}{ext}"
    if not os.path.exists(os.path.join(dest_dir, cand)):
        return cand
    for n in range(2, 200):
        suffix = f"_{n}{ext}"
        c2 = f"{prefix}{inner_slug[:max(10, 118 - len(prefix) - len(suffix))]}{suffix}"
        if not os.path.exists(os.path.join(dest_dir, c2)):
            return c2
    return f"{prefix}{hashlib.md5(norm_rel.encode('utf-8', 'ignore')).hexdigest()[:10]}{ext}"


def _unpack_zip_into_categories(
    zip_source: str | bytes,
    *,
    out_files_dir: str,
    flat: bool,
    ts_prefix: str,
    who: str,
    zip_title: str,
    zip_cat_key: str,
    zip_cat_label: str,
    desc: str = "",
    context: str = "",
    _depth: int = 0,
) -> tuple[list[dict], str]:
    """Safely unpack a customer `.zip` archive and place every inner file into its matched category subfolder."""
    if _depth > 1:
        return [], "max_depth"
    zip_stem = os.path.splitext(os.path.basename(zip_title or "archive.zip"))[0]
    try:
        zf_cm = zipfile.ZipFile(io.BytesIO(zip_source)) if isinstance(zip_source, (bytes, bytearray)) else zipfile.ZipFile(zip_source)
    except zipfile.BadZipFile:
        return [], "corrupt"
    except OSError:
        return [], "io_error"

    unpacked: list[dict] = []
    total_written = 0
    encrypted_hit = False
    try:
        with zf_cm as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
            valid_meta: list[tuple[zipfile.ZipInfo, str, int]] = []
            for info in infos:
                rel = _decode_zip_member_name(info).replace("\\", "/").lstrip("/")
                if _is_junk_zip_entry(rel):
                    continue
                if int(info.file_size or 0) <= 0:
                    continue
                valid_meta.append((info, rel, int(info.file_size or 0)))

            if not valid_meta:
                return [], "empty"
            if _depth == 0 and _is_software_code_zip([(rel, sz) for _, rel, sz in valid_meta]):
                return [], "software_package"

            for info, rel, _decl_sz in valid_meta:
                if len(unpacked) >= ZIP_MAX_FILES:
                    break
                remaining = ZIP_MAX_TOTAL_BYTES - total_written
                if remaining <= 0:
                    break
                cap = min(ZIP_MAX_SINGLE_BYTES, remaining)
                try:
                    with zf.open(info) as stream:
                        data = stream.read(cap + 1)
                except RuntimeError as exc:
                    if "encrypted" in str(exc).lower() or "password" in str(exc).lower():
                        encrypted_hit = True
                    continue
                except Exception:
                    continue
                if not data or len(data) > cap:
                    continue

                inner_fname = os.path.basename(rel)
                inner_ext = os.path.splitext(inner_fname)[1].lower()
                if inner_ext == ".zip" and _depth == 0:
                    nested_k, nested_l = _classify_zip_inner_file(
                        rel,
                        inner_fname,
                        zip_cat_key=zip_cat_key,
                        zip_cat_label=zip_cat_label,
                        desc=desc,
                        context=context,
                    )
                    nested_items, _ = _unpack_zip_into_categories(
                        data,
                        out_files_dir=out_files_dir,
                        flat=flat,
                        ts_prefix=ts_prefix,
                        who=who,
                        zip_title=inner_fname,
                        zip_cat_key=nested_k,
                        zip_cat_label=nested_l,
                        desc=desc,
                        context=context,
                        _depth=_depth + 1,
                    )
                    if nested_items:
                        for ni in nested_items:
                            if len(unpacked) >= ZIP_MAX_FILES:
                                break
                            ni["from_zip"] = f"{zip_title}/{inner_fname}"
                            unpacked.append(ni)
                            total_written += int(ni.get("bytes") or 0)
                        continue

                c_key, c_label = _classify_zip_inner_file(
                    rel,
                    inner_fname,
                    zip_cat_key=zip_cat_key,
                    zip_cat_label=zip_cat_label,
                    desc=desc,
                    context=context,
                )
                dest_dir = out_files_dir if flat else os.path.join(out_files_dir, c_label)
                os.makedirs(dest_dir, exist_ok=True)
                dest_name = _build_unpacked_dest_name(ts_prefix, who, zip_stem, rel, dest_dir)
                dest_path = os.path.join(dest_dir, dest_name)
                try:
                    with open(dest_path, "wb") as out_f:
                        out_f.write(data)
                except OSError:
                    continue
                total_written += len(data)
                rel_out = dest_name if flat else f"{c_label}/{dest_name}"
                unpacked.append({
                    "file": dest_name,
                    "rel_path": rel_out,
                    "orig_name": inner_fname,
                    "inner_path": rel,
                    "ext": inner_ext,
                    "category_key": c_key,
                    "category_label": c_label,
                    "bytes": len(data),
                    "from_zip": zip_title,
                })
    except zipfile.BadZipFile:
        return [], "corrupt"
    except Exception:
        return [], "error"

    if not unpacked:
        return [], ("encrypted" if encrypted_hit else "empty")
    return unpacked, "ok"


def file_md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().lower()


def _format_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "未知大小"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{max(1, round(num_bytes / 1024))} KB"


def _index_local_dir(dir_tuples: list[tuple[str, str]], *, skip_thumbs: bool = False):
    by_size: dict[int, list[str]] = {}
    by_name: dict[str, list[str]] = {}
    all_files: list[str] = []
    for fdir, _ in dir_tuples:
        for root_d, _, fnames in os.walk(fdir):
            for fn in fnames:
                if fn.startswith("."):
                    continue
                low_fn = fn.lower()
                if skip_thumbs and ("_thumb" in low_fn or low_fn.endswith(".jpg") or low_fn.endswith(".png")):
                    continue
                full_p = os.path.join(root_d, fn)
                try:
                    sz = os.path.getsize(full_p)
                except OSError:
                    continue
                if sz <= 0:
                    continue
                all_files.append(full_p)
                by_size.setdefault(sz, []).append(full_p)
                by_name.setdefault(low_fn, []).append(full_p)
    return by_size, by_name, all_files


def _entry_ts(ent: dict) -> int | None:
    try:
        return int(dt.datetime.strptime(str(ent.get("time") or "")[:19], "%Y-%m-%d %H:%M:%S").timestamp())
    except ValueError:
        return None


def _in_window(ent: dict, t_from: int | None, t_to: int | None) -> bool:
    ts = _entry_ts(ent)
    if ts is None:
        return True
    return (t_from is None or ts >= t_from) and (t_to is None or ts <= t_to)


def _load_previous_manifest(out_files_dir: str) -> dict:
    old_man_path = os.path.join(out_files_dir, "manifest.json")
    if not os.path.isfile(old_man_path):
        return {}
    try:
        doc = json.load(open(old_man_path, encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def _safe_remove_file(path: str) -> bool:
    """Delete a file reliably even when copied from WeChat's read-only (`0444`) cache on macOS/Windows."""
    if not path or not os.path.isfile(path):
        return False
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def _cleanup_previous_manifest_files(
    out_files_dir: str,
    t_from: int | None = None,
    t_to: int | None = None,
) -> None:
    """Idempotently remove previously copied files that THIS run will re-export (inside the current time window).

    v1.2.3 incremental: files from earlier runs outside the current `--since/--until` window are KEPT, so a daily
    "last 1 day" scheduled export never wipes previously archived files.
    """
    old_man_path = os.path.join(out_files_dir, "manifest.json")
    if not os.path.isfile(old_man_path):
        return
    try:
        old_doc = json.load(open(old_man_path, encoding="utf-8"))
        for ent in (old_doc.get("files") or {}).values():
            if not _in_window(ent, t_from, t_to):
                continue
            rels_to_remove: list[str] = []
            for key in ("rel_path", "file"):
                rel = ent.get(key)
                if rel:
                    rels_to_remove.append(rel)
            for u_it in ent.get("unpacked_files") or []:
                if isinstance(u_it, dict) and u_it.get("rel_path"):
                    rels_to_remove.append(str(u_it["rel_path"]))
            for rel in rels_to_remove:
                p = os.path.join(out_files_dir, rel)
                _safe_remove_file(p)
        # Remove any empty category directories left behind
        for entry in os.listdir(out_files_dir):
            sub_p = os.path.join(out_files_dir, entry)
            if os.path.isdir(sub_p) and not os.listdir(sub_p):
                try:
                    os.rmdir(sub_p)
                except OSError:
                    pass
    except Exception:
        pass


def _parse_existing_zip_filename(fname: str) -> tuple[str, str, str]:
    """Parse `<YYYYMMDD_HHMMSS>_<我|对方>_<title>.zip` into `(ts_prefix, who, orig_title)`."""
    m = re.match(r"^(20\d{6}_\d{6})_(我|对方)_(.+)$", fname)
    if m:
        return m.group(1), m.group(2), m.group(3)
    return "legacy", "对方", fname


def _unpack_existing_zips_in_files_dir(
    out_files_dir: str,
    *,
    manifest_files: dict[str, dict],
    flat: bool = False,
) -> tuple[int, int]:
    """Upgrade/unpack ALL raw customer `.zip` files currently sitting under `<out-dir>/files/` (both manifest-tracked
    legacy entries AND any orphaned `.zip` files on disk), placing every inner file into its matched category subfolder
    and safely removing the unpacked read-only `.zip` archive.
    """
    unpacked_archives = 0
    unpacked_total_files = 0
    handled_abs: set[str] = set()

    # Pass 1: manifest-tracked un-unpacked `.zip` entries
    for ent in manifest_files.values():
        if not isinstance(ent, dict) or ent.get("unpacked") or not ent.get("cached"):
            continue
        rel_old = str(ent.get("rel_path") or ent.get("file") or "")
        if not rel_old.lower().endswith(".zip"):
            continue
        old_zip_abs = os.path.join(out_files_dir, rel_old)
        if not os.path.isfile(old_zip_abs):
            continue
        real_abs = os.path.realpath(old_zip_abs)
        handled_abs.add(real_abs)
        old_title = str(ent.get("orig_name") or os.path.basename(old_zip_abs))
        old_ts_p = re.sub(r"[^0-9]", "", str(ent.get("time") or ""))[:14]
        old_ts_prefix = f"{old_ts_p[:8]}_{old_ts_p[8:14]}" if len(old_ts_p) >= 14 else _parse_existing_zip_filename(os.path.basename(old_zip_abs))[0]
        old_who = str(ent.get("sender") or _parse_existing_zip_filename(os.path.basename(old_zip_abs))[1])
        old_ck = str(ent.get("category_key") or "archive_other")
        old_cl = str(ent.get("category_label") or "压缩包与附件")
        up_items, up_reason = _unpack_zip_into_categories(
            old_zip_abs,
            out_files_dir=out_files_dir,
            flat=flat,
            ts_prefix=old_ts_prefix,
            who=old_who,
            zip_title=old_title,
            zip_cat_key=old_ck,
            zip_cat_label=old_cl,
            context=str(ent.get("context") or ""),
        )
        if up_items:
            sub_cc: dict[str, int] = {}
            for u_it in up_items:
                sub_cc[u_it["category_label"]] = sub_cc.get(u_it["category_label"], 0) + 1
            p_lbl = max(sub_cc.items(), key=lambda kv: kv[1])[0]
            p_key = next((ck for ck, cl in CATEGORY_ORDER if cl == p_lbl), old_ck)
            ent.update({
                "file": up_items[0]["file"],
                "rel_path": up_items[0]["rel_path"],
                "category_key": p_key,
                "category_label": p_lbl,
                "unpacked": True,
                "unpacked_count": len(up_items),
                "unpacked_by_category": sub_cc,
                "unpacked_files": up_items,
            })
            ent.pop("zip_unpack_skipped", None)
            _safe_remove_file(old_zip_abs)
            parent_d = os.path.dirname(old_zip_abs)
            if os.path.isdir(parent_d) and os.path.realpath(parent_d) != os.path.realpath(out_files_dir) and not os.listdir(parent_d):
                try:
                    os.rmdir(parent_d)
                except OSError:
                    pass
            unpacked_archives += 1
            unpacked_total_files += len(up_items)
        elif up_reason:
            ent["zip_unpack_skipped"] = up_reason

    # Pass 2: any orphaned/untracked `.zip` files directly on disk inside `out_files_dir`
    label_to_key = {lbl: k for k, lbl in CATEGORY_ORDER}
    for root_d, _, fnames in os.walk(out_files_dir):
        for fn in sorted(fnames):
            if fn.startswith(".") or not fn.lower().endswith(".zip"):
                continue
            zip_abs = os.path.join(root_d, fn)
            real_abs = os.path.realpath(zip_abs)
            if real_abs in handled_abs:
                continue
            handled_abs.add(real_abs)
            ts_prefix, who, orig_title = _parse_existing_zip_filename(fn)
            parent_lbl = os.path.basename(root_d) if os.path.realpath(root_d) != os.path.realpath(out_files_dir) else ""
            if parent_lbl in label_to_key:
                ck, cl = label_to_key[parent_lbl], parent_lbl
            else:
                ck, cl = classify_wechat_file(orig_title, msg_kind="file")
            up_items, _ = _unpack_zip_into_categories(
                zip_abs,
                out_files_dir=out_files_dir,
                flat=flat,
                ts_prefix=ts_prefix,
                who=who,
                zip_title=orig_title,
                zip_cat_key=ck,
                zip_cat_label=cl,
            )
            if up_items:
                zip_bytes = os.path.getsize(zip_abs) if os.path.isfile(zip_abs) else 0
                sub_cc = {}
                for u_it in up_items:
                    sub_cc[u_it["category_label"]] = sub_cc.get(u_it["category_label"], 0) + 1
                p_lbl = max(sub_cc.items(), key=lambda kv: kv[1])[0]
                p_key = next((k for k, l in CATEGORY_ORDER if l == p_lbl), ck)
                ts_fmt = (
                    f"{ts_prefix[:4]}-{ts_prefix[4:6]}-{ts_prefix[6:8]} {ts_prefix[9:11]}:{ts_prefix[11:13]}:{ts_prefix[13:15]}"
                    if re.fullmatch(r"20\d{6}_\d{6}", ts_prefix)
                    else dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                )
                man_k = f"diskzip:{hashlib.md5(real_abs.encode('utf-8', 'ignore')).hexdigest()[:12]}"
                manifest_files[man_k] = {
                    "file": up_items[0]["file"],
                    "rel_path": up_items[0]["rel_path"],
                    "orig_name": orig_title,
                    "ext": ".zip",
                    "category_key": p_key,
                    "category_label": p_lbl,
                    "msg_kind": "file",
                    "cached": True,
                    "unpacked": True,
                    "unpacked_count": len(up_items),
                    "unpacked_by_category": sub_cc,
                    "unpacked_files": up_items,
                    "sender": who,
                    "time": ts_fmt,
                    "bytes": zip_bytes,
                    "md5": "",
                    "context": "",
                }
                _safe_remove_file(zip_abs)
                if os.path.isdir(root_d) and os.path.realpath(root_d) != os.path.realpath(out_files_dir) and not os.listdir(root_d):
                    try:
                        os.rmdir(root_d)
                    except OSError:
                        pass
                unpacked_archives += 1
                unpacked_total_files += len(up_items)

    return unpacked_archives, unpacked_total_files


def _write_categorized_index_md(
    out_files_dir: str,
    *,
    session: str,
    manifest_files: dict[str, dict],
    manifest_links: dict[str, dict],
    by_category: dict[str, dict[str, int]],
    stats: dict[str, int],
) -> str:
    """Write `<out-dir>/files/文件分类归档清单.md` summarizing all categorized files, videos & shared links."""
    zip_unpacked_archives = int(stats.get("zip_unpacked_archives") or 0)
    zip_unpacked_files = int(stats.get("zip_unpacked_files") or 0)
    lines = [
        f"# 会话往来文件分类归档清单（{session}）",
        "",
        f"> 生成时间：{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ｜ Skill 版本：v{SKILL_VERSION}",
        f"> 往来文件/视频总数：{stats['file_msgs'] + stats['video_msgs']} 份（已提取原件 {stats['exported']} 份，本地未缓存 {stats['no_local_cache']} 份）"
        + (f" ｜ 压缩包自动解压归类：{zip_unpacked_archives} 个压缩包 → {zip_unpacked_files} 份文件" if zip_unpacked_files else "")
        + (f" ｜ 分享链接/转发：{stats['link_msgs']} 条" if stats["link_msgs"] else ""),
        "",
    ]

    if by_category:
        lines.append("## 分类统计总览")
        lines.append("")
        lines.append("| 分类目录 | 总数 | 已提取原件 | 本地未下载缓存 |")
        lines.append("|---|---:|---:|---:|")
        for _, cat_label in CATEGORY_ORDER:
            c_stat = by_category.get(cat_label)
            if not c_stat:
                continue
            lines.append(
                f"| **{cat_label}** | {c_stat['total']} | {c_stat['exported']} | {c_stat['uncached']} |"
            )
        lines.append("")

    # Group file entries (expanding unpacked ZIP members into their exact target category!)
    grouped: dict[str, list[dict]] = {}
    for item in manifest_files.values():
        if item.get("unpacked") and isinstance(item.get("unpacked_files"), list) and item["unpacked_files"]:
            for u in item["unpacked_files"]:
                grouped.setdefault(u["category_label"], []).append({
                    "sender": item.get("sender", "对方"),
                    "time": item.get("time", ""),
                    "orig_name": u.get("orig_name") or u.get("file") or "",
                    "rel_path": u.get("rel_path") or "",
                    "bytes": int(u.get("bytes") or 0),
                    "cached": True,
                    "context": item.get("context") or "",
                    "from_zip": u.get("from_zip") or item.get("orig_name") or "",
                    "inner_path": u.get("inner_path") or "",
                })
        else:
            grouped.setdefault(item["category_label"], []).append(item)

    for _, cat_label in CATEGORY_ORDER:
        items = grouped.get(cat_label)
        if not items:
            continue
        lines.append(f"## {cat_label}（{len(items)} 份）")
        lines.append("")
        for it in items:
            who_tag = "我发送" if it["sender"] == "我" else "对方发送"
            sz_str = _format_size(int(it.get("bytes") or 0))
            if it.get("cached") and it.get("rel_path"):
                link_part = f"[{it['orig_name']}]({it['rel_path']})"
                zip_note = f" · 解压自 `{it['from_zip']}`" if it.get("from_zip") else ""
                status_part = f"已归档原件（{sz_str}{zip_note}）"
            else:
                link_part = f"**{it['orig_name']}**"
                status_part = f"微信未下载缓存（记录大小：{sz_str}）"
            ctx_part = f" — 上下文：{it['context']}" if it.get("context") else ""
            lines.append(f"- `{it['time']}` [{who_tag}] {link_part} · {status_part}{ctx_part}")
        lines.append("")

    if manifest_links:
        lines.append(f"## 分享链接与合并转发记录（{len(manifest_links)} 条）")
        lines.append("")
        for lk in manifest_links.values():
            who_tag = "我发送" if lk["sender"] == "我" else "对方发送"
            title_txt = lk.get("title") or lk.get("kind_label") or "分享内容"
            url = lk.get("url") or ""
            head = f"[{title_txt}]({url})" if url else f"**{title_txt}**"
            desc_part = f"（{lk['desc'][:80]}）" if lk.get("desc") else ""
            lines.append(
                f"- `{lk['time']}` [{who_tag} · {lk['kind_label']} · {lk['category_label']}] {head}{desc_part}"
            )
        lines.append("")

    idx_path = os.path.join(out_files_dir, "文件分类归档清单.md")
    with open(idx_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).strip() + "\n")
    return idx_path


def _finalize_and_write_manifest(
    out_files_dir: str,
    *,
    session: str,
    manifest_files: dict[str, dict],
    manifest_links: dict[str, dict],
) -> tuple[dict, str]:
    """Recompute canonical category counts, write `manifest.json` & `文件分类归档清单.md`, and print summary."""
    by_category: dict[str, dict[str, int]] = {}
    total_file_msgs = total_video_msgs = exported_count = uncached_count = 0
    zip_unpacked_archives = zip_unpacked_files = 0
    for ent in manifest_files.values():
        if ent.get("msg_kind") == "video":
            total_video_msgs += 1
        else:
            total_file_msgs += 1
        if ent.get("unpacked") and isinstance(ent.get("unpacked_files"), list) and ent["unpacked_files"]:
            zip_unpacked_archives += 1
            for u_it in ent["unpacked_files"]:
                u_lbl = u_it.get("category_label") or "文档与资料"
                c_stat = by_category.setdefault(u_lbl, {"total": 0, "exported": 0, "uncached": 0})
                c_stat["total"] += 1
                c_stat["exported"] += 1
                exported_count += 1
                zip_unpacked_files += 1
        else:
            c_lbl = ent.get("category_label") or "压缩包与附件"
            c_stat = by_category.setdefault(c_lbl, {"total": 0, "exported": 0, "uncached": 0})
            c_stat["total"] += 1
            if ent.get("cached"):
                c_stat["exported"] += 1
                exported_count += 1
            else:
                c_stat["uncached"] += 1
                uncached_count += 1
    total_link_msgs = len(manifest_links)

    stats = {
        "file_msgs": total_file_msgs,
        "video_msgs": total_video_msgs,
        "link_msgs": total_link_msgs,
        "exported": exported_count,
        "no_local_cache": uncached_count,
        "zip_unpacked_archives": zip_unpacked_archives,
        "zip_unpacked_files": zip_unpacked_files,
    }

    manifest = {
        "skill_version": SKILL_VERSION,
        "session": session,
        "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "files": manifest_files,
        "links": manifest_links,
        "by_category": by_category,
        "stats": stats,
    }
    man_path = os.path.join(out_files_dir, "manifest.json")
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    idx_md_path = ""
    if manifest_files or manifest_links:
        idx_md_path = _write_categorized_index_md(
            out_files_dir,
            session=session,
            manifest_files=manifest_files,
            manifest_links=manifest_links,
            by_category=by_category,
            stats=stats,
        )

    cat_summary = "、".join(
        f"{lbl} {by_category[lbl]['exported']}/{by_category[lbl]['total']}"
        for _, lbl in CATEGORY_ORDER
        if lbl in by_category
    )
    print(
        f"文件消息: {total_file_msgs} | 缓存视频: {total_video_msgs} | 分享链接/转发: {total_link_msgs} | "
        f"已分类提取原件: {exported_count} | 本地未下载缓存: {stats['no_local_cache']}"
        + (f" | 压缩包自动解压归类: {zip_unpacked_archives} 个压缩包 -> {zip_unpacked_files} 份文件" if zip_unpacked_files else "")
        + (f"\n分类归档明细: {cat_summary}" if cat_summary else "")
    )
    if idx_md_path:
        print(f"[OK] 分类归档目录: {out_files_dir}（清单: {idx_md_path}）")
    return manifest, idx_md_path


def main() -> int:
    ap = argparse.ArgumentParser(
        description="提取并按业务与类型自动分类归档微信 4.x 会话中的往来文件、视频与分享链接（v1.2.7，支持自动解压客户 .zip 压缩包并按类存放）"
    )
    ap.add_argument("--decrypted-dir", default="", help="解密目录路径（--unpack-existing-only 时可省略）")
    ap.add_argument("--session", default="", help="会话 username（wxid 或 xxx@chatroom；--unpack-existing-only 时可省略）")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--self-wxid", default="", help="我的 wxid（可选，自动识别）")
    ap.add_argument("--wechat-root", default="", help="含 xwechat_files 的根目录（可选）")
    ap.add_argument("--since", default="", help="起始日期 YYYY-MM-DD（可选）")
    ap.add_argument("--until", default="", help="结束日期 YYYY-MM-DD（可选）")
    ap.add_argument("--max-video-mb", type=int, default=50, help="单个缓存视频提取上限 MB（默认 50MB，0 跳过视频提取）")
    ap.add_argument("--flat", action="store_true", help="禁用子目录分类，平铺到 files/ 根目录")
    ap.add_argument("--no-unzip", action="store_true", help="禁用聊天 .zip 压缩包自动解压与内含文件逐个分类存放")
    ap.add_argument(
        "--unpack-existing-only",
        action="store_true",
        help="仅补解压并分类整理 <out-dir>/files/ 下已存在的旧 .zip 压缩包（不依赖微信解密库）",
    )
    ap.add_argument(
        "--overwrite",
        action="store_true",
        help="覆盖模式：丢弃以前导出的文件清单（默认增量合并，保留时间窗口之外已归档的文件）",
    )
    args = ap.parse_args()

    out_files_dir = os.path.join(args.out_dir, "files")
    if args.unpack_existing_only:
        if not os.path.isdir(out_files_dir):
            print(f"[SKIP] 未找到文件归档目录: {out_files_dir}")
            return 0
        prev_man = _load_previous_manifest(out_files_dir)
        m_files = {k: dict(v) for k, v in (prev_man.get("files") or {}).items() if isinstance(v, dict)}
        m_links = {k: dict(v) for k, v in (prev_man.get("links") or {}).items() if isinstance(v, dict)}
        arch_n, file_n = _unpack_existing_zips_in_files_dir(out_files_dir, manifest_files=m_files, flat=bool(args.flat))
        if arch_n > 0 or prev_man:
            m_files = dict(sorted(m_files.items(), key=lambda kv: str(kv[1].get("time") or "")))
            sess_name = str(args.session or prev_man.get("session") or os.path.basename(os.path.abspath(args.out_dir)))
            _finalize_and_write_manifest(out_files_dir, session=sess_name, manifest_files=m_files, manifest_links=m_links)
        else:
            print(f"[OK] {out_files_dir} 无待补解压的客户压缩包")
        return 0

    if not args.decrypted_dir or not args.session:
        ap.error("--decrypted-dir 与 --session 在非 --unpack-existing-only 模式下为必填参数")

    from msg_shards import find_session_shards, load_session_messages
    if not find_session_shards(args.decrypted_dir, args.session):
        print(f"[NG] 找不到会话表: {args.session}")
        return 1

    t_from = int(dt.datetime.strptime(args.since, "%Y-%m-%d").timestamp()) if args.since else None
    t_to = (
        int(dt.datetime.strptime(args.until, "%Y-%m-%d").replace(hour=23, minute=59, second=59).timestamp())
        if args.until
        else None
    )

    file_dirs, video_dirs = find_media_cache_dirs(args.wechat_root, args.self_wxid, args.session)
    inferred_self = (
        _clean_wxid(args.self_wxid)
        or (file_dirs[0][1] if file_dirs else "")
        or (video_dirs[0][1] if video_dirs else "")
    )

    candidates_by_size, candidates_by_name, all_cached_files = _index_local_dir(file_dirs, skip_thumbs=False)
    vid_by_size, vid_by_name, all_cached_videos = _index_local_dir(video_dirs, skip_thumbs=True)

    # Merge ALL message_N.db shards; row key = `<shard>:<local_id>` (local_id repeats across shards)
    rows = [
        (m["key"], m["ts"], m["lt"], m["sender"], m["mc"], m["ct"])
        for m in load_session_messages(args.decrypted_dir, args.session)
    ]

    out_files_dir = os.path.join(args.out_dir, "files")
    os.makedirs(out_files_dir, exist_ok=True)
    prev_manifest = {} if args.overwrite else _load_previous_manifest(out_files_dir)
    if args.overwrite:
        _cleanup_previous_manifest_files(out_files_dir)
    else:
        _cleanup_previous_manifest_files(out_files_dir, t_from, t_to)

    # Pre-decode plain text messages so we can attach neighboring chat context (±2 messages on the same day)
    decoded_rows = []
    for lid, ts, lt, sid, mc, ct in rows:
        base = lt & 0xFFFFFFFF
        sub = lt >> 32
        text_preview = ""
        raw_xml = ""
        if base == 1:
            raw_xml = decompress(mc, ct).strip()
            text_preview = raw_xml[:100]
        elif (base == 49 and sub in (6, *LINK_SUBTYPES.keys())) or base == 43:
            if (t_from is None or ts >= t_from) and (t_to is None or ts <= t_to):
                raw_xml = decompress(mc, ct)
        decoded_rows.append((lid, ts, lt, base, sub, sid, raw_xml, text_preview))

    def _neighbor_text(idx: int) -> str:
        _, ts0, *_ = decoded_rows[idx]
        day0 = dt.datetime.fromtimestamp(ts0).strftime("%Y-%m-%d")
        parts: list[str] = []
        for off in (-2, -1, 1, 2):
            j = idx + off
            if 0 <= j < len(decoded_rows):
                _, ts_j, _, _, _, _, _, tp = decoded_rows[j]
                if tp and dt.datetime.fromtimestamp(ts_j).strftime("%Y-%m-%d") == day0:
                    parts.append(tp.replace("\n", " ").strip())
                if len(parts) >= 2:
                    break
        return " ｜ ".join(parts)[:160]

    manifest_files: dict[str, dict] = {}
    manifest_links: dict[str, dict] = {}
    by_category: dict[str, dict[str, int]] = {}
    total_file_msgs = 0
    total_video_msgs = 0
    total_link_msgs = 0
    exported_count = 0
    md5_cache: dict[str, str] = {}
    max_video_bytes = max(0, int(args.max_video_mb)) * 1024 * 1024

    def _get_md5(p: str) -> str:
        if p not in md5_cache:
            try:
                md5_cache[p] = file_md5(p)
            except OSError:
                md5_cache[p] = ""
        return md5_cache[p]

    def _match_cached_binary(
        title: str,
        want_md5: str,
        want_len: int,
        by_sz: dict[int, list[str]],
        by_nm: dict[str, list[str]],
        all_pool: list[str],
    ) -> str | None:
        matched = None
        if want_len > 0 and want_len in by_sz:
            same_sz = by_sz[want_len]
            if want_md5:
                for cand in same_sz:
                    if _get_md5(cand) == want_md5:
                        matched = cand
                        break
            if not matched and title:
                stem_low = os.path.splitext(title)[0].lower()
                if stem_low:
                    for cand in same_sz:
                        if os.path.basename(cand).lower().startswith(stem_low):
                            matched = cand
                            break
            if not matched and len(same_sz) == 1:
                matched = same_sz[0]

        if not matched and title and title.lower() in by_nm:
            cands = by_nm[title.lower()]
            if want_md5:
                matched = next((c for c in cands if _get_md5(c) == want_md5), None)
            if not matched:
                matched = cands[-1]

        if not matched and title:
            # Handle WeChat auto-suffixed duplicate filenames such as `体检报告(1).pdf` or `体检报告 (2).pdf`
            stem_low, ext_low = os.path.splitext(title.lower())
            if stem_low and ext_low:
                dup_pat = re.compile(rf"^{re.escape(stem_low)}\s*(?:\(\d+\)|_\d+)\s*{re.escape(ext_low)}$")
                dup_cands = [
                    c for nm_k, paths in by_nm.items()
                    if dup_pat.match(nm_k)
                    for c in paths
                ]
                if dup_cands:
                    if want_md5:
                        matched = next((c for c in dup_cands if _get_md5(c) == want_md5), None)
                    if not matched and want_len > 0:
                        matched = next((c for c in dup_cands if os.path.getsize(c) == want_len), None)
                    if not matched:
                        matched = dup_cands[-1]

        if not matched and want_md5:
            # Also try `<md5>.mp4` direct filename match before full scan
            md5_mp4 = f"{want_md5}.mp4"
            if md5_mp4 in by_nm:
                matched = by_nm[md5_mp4][-1]
            else:
                for cand in all_pool:
                    if _get_md5(cand) == want_md5:
                        matched = cand
                        break
        return matched

    for idx, (lid, ts, lt, base, sub, sid, xml, _) in enumerate(decoded_rows):
        if t_from is not None and ts < t_from:
            continue
        if t_to is not None and ts > t_to:
            continue

        sender_wxid = sid  # already resolved via the same shard's Name2Id
        who = "我" if (inferred_self and sender_wxid == inferred_self) else "对方"
        time_str = dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        ts_prefix = dt.datetime.fromtimestamp(ts).strftime("%Y%m%d_%H%M%S")

        # Case 1: Standard WeChat File Attachment (`base == 49, sub == 6`)
        if base == 49 and sub == 6:
            total_file_msgs += 1
            title = pick_xml(xml, "title", "filename") or f"file_{lid}"
            file_ext_tag = pick_xml(xml, "fileext")
            if file_ext_tag and not os.path.splitext(title)[1]:
                title = f"{title}.{file_ext_tag.lstrip('.')}"
            desc = pick_xml(xml, "des", "descr")
            want_md5 = pick_xml(xml, "md5").lower()
            try:
                want_len = int(pick_xml(xml, "totallen") or 0)
            except ValueError:
                want_len = 0

            ctx = _neighbor_text(idx)
            cat_key, cat_label = classify_wechat_file(title, desc=desc, context=ctx, msg_kind="file")

            matched_src = _match_cached_binary(
                title, want_md5, want_len, candidates_by_size, candidates_by_name, all_cached_files
            )
            ext_low = os.path.splitext(title)[1].lower()
            if matched_src:
                # v1.2.6: Automatically unpack customer `.zip` archives and place every inner file into its matched category folder!
                unpack_reason = ""
                if ext_low == ".zip" and not args.no_unzip:
                    unpacked_items, unpack_reason = _unpack_zip_into_categories(
                        matched_src,
                        out_files_dir=out_files_dir,
                        flat=bool(args.flat),
                        ts_prefix=ts_prefix,
                        who=who,
                        zip_title=title,
                        zip_cat_key=cat_key,
                        zip_cat_label=cat_label,
                        desc=desc,
                        context=ctx,
                    )
                    if unpacked_items:
                        actual_zip_bytes = os.path.getsize(matched_src) if os.path.isfile(matched_src) else want_len
                        sub_cat_counts: dict[str, int] = {}
                        for u_it in unpacked_items:
                            u_lbl = u_it["category_label"]
                            sub_cat_counts[u_lbl] = sub_cat_counts.get(u_lbl, 0) + 1
                            c_st = by_category.setdefault(u_lbl, {"total": 0, "exported": 0, "uncached": 0})
                            c_st["total"] += 1
                            c_st["exported"] += 1
                            exported_count += 1
                        primary_lbl = max(sub_cat_counts.items(), key=lambda kv: kv[1])[0]
                        primary_key = next((k for k, l in CATEGORY_ORDER if l == primary_lbl), cat_key)
                        manifest_files[str(lid)] = {
                            "file": unpacked_items[0]["file"],
                            "rel_path": unpacked_items[0]["rel_path"],
                            "orig_name": title,
                            "ext": ".zip",
                            "category_key": primary_key,
                            "category_label": primary_lbl,
                            "msg_kind": "file",
                            "cached": True,
                            "unpacked": True,
                            "unpacked_count": len(unpacked_items),
                            "unpacked_by_category": sub_cat_counts,
                            "unpacked_files": unpacked_items,
                            "sender": who,
                            "time": time_str,
                            "bytes": actual_zip_bytes,
                            "md5": want_md5,
                            "context": ctx,
                        }
                        continue

                cat_stat = by_category.setdefault(cat_label, {"total": 0, "exported": 0, "uncached": 0})
                cat_stat["total"] += 1
                dest_dir = out_files_dir if args.flat else os.path.join(out_files_dir, cat_label)
                os.makedirs(dest_dir, exist_ok=True)
                dest_name = f"{ts_prefix}_{who}_{safe_filename(title)}"
                dest_path = os.path.join(dest_dir, dest_name)
                rel_path = dest_name if args.flat else f"{cat_label}/{dest_name}"
                try:
                    shutil.copy2(matched_src, dest_path)
                    actual_bytes = os.path.getsize(dest_path)
                    exported_count += 1
                    cat_stat["exported"] += 1
                    entry_doc = {
                        "file": dest_name,
                        "rel_path": rel_path,
                        "orig_name": title,
                        "ext": ext_low,
                        "category_key": cat_key,
                        "category_label": cat_label,
                        "msg_kind": "file",
                        "cached": True,
                        "sender": who,
                        "time": time_str,
                        "bytes": actual_bytes,
                        "md5": want_md5,
                        "context": ctx,
                    }
                    if unpack_reason:
                        entry_doc["zip_unpack_skipped"] = unpack_reason
                    manifest_files[str(lid)] = entry_doc
                    continue
                except OSError:
                    pass
            else:
                cat_stat = by_category.setdefault(cat_label, {"total": 0, "exported": 0, "uncached": 0})
                cat_stat["total"] += 1

            # Record uncached file metadata + classification so manifest & index remain complete
            cat_stat["uncached"] += 1
            manifest_files[str(lid)] = {
                "file": "",
                "rel_path": "",
                "orig_name": title,
                "ext": ext_low,
                "category_key": cat_key,
                "category_label": cat_label,
                "msg_kind": "file",
                "cached": False,
                "sender": who,
                "time": time_str,
                "bytes": want_len,
                "md5": want_md5,
                "context": ctx,
            }

        # Case 2: WeChat Video Message (`base == 43`)
        elif base == 43 and max_video_bytes > 0:
            want_md5 = (pick_xml(xml, "rawmd5") or pick_xml(xml, "md5")).lower()
            alt_md5 = pick_xml(xml, "md5").lower()
            try:
                raw_len = int(pick_xml(xml, "rawlength") or 0)
            except ValueError:
                raw_len = 0
            try:
                comp_len = int(pick_xml(xml, "length") or 0)
            except ValueError:
                comp_len = 0
            try:
                play_sec = int(pick_xml(xml, "playlength") or 0)
            except ValueError:
                play_sec = 0

            matched_vid = None
            if raw_len or want_md5:
                matched_vid = _match_cached_binary("", want_md5, raw_len, vid_by_size, vid_by_name, all_cached_videos)
            if not matched_vid and (comp_len or alt_md5):
                matched_vid = _match_cached_binary("", alt_md5, comp_len, vid_by_size, vid_by_name, all_cached_videos)

            # Only count & archive video messages that are locally cached (or within size cap)
            if matched_vid:
                try:
                    v_sz = os.path.getsize(matched_vid)
                except OSError:
                    v_sz = 0
                if 0 < v_sz <= max_video_bytes:
                    total_video_msgs += 1
                    ctx = _neighbor_text(idx)
                    v_title = f"微信视频_{play_sec}s.mp4" if play_sec else "微信视频.mp4"
                    cat_key, cat_label = classify_wechat_file(v_title, context=ctx, msg_kind="video")
                    cat_stat = by_category.setdefault(cat_label, {"total": 0, "exported": 0, "uncached": 0})
                    cat_stat["total"] += 1
                    dest_dir = out_files_dir if args.flat else os.path.join(out_files_dir, cat_label)
                    os.makedirs(dest_dir, exist_ok=True)
                    dest_name = f"{ts_prefix}_{who}_{v_title}"
                    dest_path = os.path.join(dest_dir, dest_name)
                    rel_path = dest_name if args.flat else f"{cat_label}/{dest_name}"
                    try:
                        shutil.copy2(matched_vid, dest_path)
                        exported_count += 1
                        cat_stat["exported"] += 1
                        manifest_files[str(lid)] = {
                            "file": dest_name,
                            "rel_path": rel_path,
                            "orig_name": v_title,
                            "ext": ".mp4",
                            "category_key": cat_key,
                            "category_label": cat_label,
                            "msg_kind": "video",
                            "cached": True,
                            "sender": who,
                            "time": time_str,
                            "bytes": v_sz,
                            "md5": want_md5 or alt_md5,
                            "context": ctx,
                        }
                    except OSError:
                        cat_stat["uncached"] += 1

        # Case 3: Shared Articles / Links / Mini-Programs / Merged Chat Records (`base == 49, sub in LINK_SUBTYPES`)
        elif base == 49 and sub in LINK_SUBTYPES:
            kind_label = LINK_SUBTYPES[sub]
            title = pick_xml(xml, "title")
            desc = pick_xml(xml, "des", "descr")
            url = pick_xml(xml, "url")
            if not (title or url):
                continue
            total_link_msgs += 1
            ctx = _neighbor_text(idx)
            cat_key, cat_label = classify_wechat_file(title or kind_label, desc=desc, context=ctx, msg_kind="link")
            manifest_links[str(lid)] = {
                "kind_label": kind_label,
                "title": title or kind_label,
                "desc": desc[:200],
                "url": url,
                "category_key": cat_key,
                "category_label": cat_label,
                "sender": who,
                "time": time_str,
                "context": ctx,
            }

    # v1.2.7 incremental merge: keep earlier archived entries outside this run's time window,
    # AND automatically upgrade/unpack ALL legacy/orphaned raw customer `.zip` files sitting in `files/`!
    if prev_manifest:
        kept_files = {
            k: dict(v) for k, v in (prev_manifest.get("files") or {}).items()
            if isinstance(v, dict) and k not in manifest_files and not _in_window(v, t_from, t_to)
        }
        kept_links = {
            k: v for k, v in (prev_manifest.get("links") or {}).items()
            if isinstance(v, dict) and k not in manifest_links and not _in_window(v, t_from, t_to)
        }
        if kept_files or kept_links:
            manifest_files = {**kept_files, **manifest_files}
            manifest_links = {**kept_links, **manifest_links}
        manifest_links = dict(sorted(manifest_links.items(), key=lambda kv: str(kv[1].get("time") or "")))

    if not args.no_unzip:
        _unpack_existing_zips_in_files_dir(out_files_dir, manifest_files=manifest_files, flat=bool(args.flat))
    manifest_files = dict(sorted(manifest_files.items(), key=lambda kv: str(kv[1].get("time") or "")))

    _finalize_and_write_manifest(
        out_files_dir,
        session=args.session,
        manifest_files=manifest_files,
        manifest_links=manifest_links,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
