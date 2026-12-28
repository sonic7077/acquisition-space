"""PDF-structured formatter & vector PDF exporter for `medical-checkup-timeline`.

Aligns medical abnormality timeline summaries 1:1 with the reference 4-page PDF structure:
1. Top Title (`{成员}的异常分析总结`) + Main Headline (`{客户名} {成员}｜异常问题时间线总结`)
2. Scope & Deduplication Paragraph (`资料时间范围为...，均为历史医疗资料，不能代表当前状态...；重复报告不重复计算。`)
3. `总体判断` (`资料明确记载的主要问题包括：` + bulleted summary list)
4. Per-Issue Sections (`<h2>{问题名称}</h2>` + bold `项目结论：...` + multi-date 3-col table `时间 | 检查及发现 | 变化与解读` OR single-date natural prose/bullets + `<h3>目前重点</h3>` bullet list)
5. `建议优先顺序` (`<ol>` numbered priority items + unranked items disclaimer)
6. `需要尽快就医的情况` (`现有报告未提供紧急就医提示。` or verbatim urgent warning)
7. `资料来源` (grouped source lists with clickable blue links to archived original files/images)
"""
from __future__ import annotations

from collections import Counter
import html
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
from typing import Any


GENERIC_KIN_AND_ROLE_NAMES = frozenset({
    '本人', '自己', '我的', '客户', '患者', '病人', '受检人', '受检者', '被检人', '体检人', '被保险人',
    '母亲', '妈妈', '老妈', '婆婆', '岳母', '丈母娘',
    '父亲', '爸爸', '老爸', '公公', '岳父', '老丈人',
    '父母', '老人', '家人', '家属', '亲属', '其他',
    '配偶', '老公', '老婆', '丈夫', '妻子', '爱人', '先生', '太太',
    '儿子', '女儿', '孩子', '小孩', '宝宝', '大宝', '二宝', '子女',
    '哥哥', '姐姐', '弟弟', '妹妹', '爷爷', '奶奶', '外公', '外婆',
})

_NON_PERSON_NAME_EXACT = frozenset({
    '男', '女', '性别', '年龄', '科别', '科室', '病房', '床号', '门诊', '住院', '急诊',
    '诊断', '临床', '家庭', '病床', '检查', '检验', '报告', '化验', '超声', '病理', '体检',
    '医院', '普通', '自费', '医保', '正常', '异常', '阴性', '阳性', '未见', '不详', '未知',
    '无名', '无名氏', '匿名', '未填', '未拍到', '已脱敏', '无', '空',
})

_NON_PERSON_NAME_SUBSTRINGS = (
    '性别', '年龄', '科室', '科别', '门诊', '住院', '病床', '医院', '病房', '床号',
    '诊断', '报告', '审核', '检验', '送检', '标本', '样本', '日期', '时间', '流水',
    '编号', '电话', '手机', '身份', '地址', '医保', '脱敏', '签字', '签名', '医师', '医生',
)


def is_generic_member_name(name: str) -> bool:
    s = str(name or '').strip()
    return (not s) or (s in GENERIC_KIN_AND_ROLE_NAMES)


def extract_staff_names_from_medical_text(text: str) -> set[str]:
    """Collect hospital doctor / lab reporter / reviewer names so they are never mistaken for the patient."""
    s = str(text or '')
    if not s:
        return set()
    staff: set[str] = set()
    staff_pat = re.compile(
        r'(?:报告者|报告人|审核者|审核人|检验者|检验师|核对者|操作者|记录者|采样人|录入者|'
        r'申请医生|送检医生|主治医师|住院医师|门诊医师|经治医师|报告医生|检查医生|超声医生|'
        r'医师签名|医生签名|执业医师|医师|医生)\s*[：:|｜]\s*\*{0,2}\s*([\u4e00-\u9fff·]{2,5})'
    )
    for m in staff_pat.finditer(s):
        cand = m.group(1).strip('·')
        if 2 <= len(cand) <= 5:
            staff.add(cand)
    return staff


def validate_examinee_name(candidate: str, staff_blacklist: set[str] | None = None) -> str:
    """Return a clean 2-6 character real person name or `''` if invalid / generic / medical staff."""
    raw = strip_md_bold(str(candidate or '')).strip()
    raw = re.sub(r'^(?:患者姓名|病人姓名|受检人姓名|受检人|受检者|被检人|姓名)\s*[：:]\s*', '', raw).strip()
    raw = re.sub(r'(?:同志)\s*$', '', raw).strip(' ·，,。；;（）()[]【】|｜')
    if not raw or not re.fullmatch(r'[\u4e00-\u9fff·]{2,6}', raw):
        return ''
    if raw in GENERIC_KIN_AND_ROLE_NAMES or raw in _NON_PERSON_NAME_EXACT:
        return ''
    if staff_blacklist and raw in staff_blacklist:
        return ''
    if any(sub in raw for sub in _NON_PERSON_NAME_SUBSTRINGS):
        return ''
    # Reject surname + honorific placeholders like `张女士` / `李先生` so we don't replace with a vague title
    if len(raw) <= 3 and raw.endswith(('女士', '先生', '老师', '阿姨', '大爷', '奶奶', '爷爷')):
        return ''
    return raw


def extract_examinee_name_from_medical_text(
    text: str,
    *,
    extra_blacklist: set[str] | None = None,
) -> str:
    """Extract the real examinee / patient name (`姓名` / `患者姓名` / `受检人`) from OCR'd medical reports,
    strictly excluding doctors/reporters (`报告者` / `审核者` / `检验者` / `申请医生`).
    """
    s = str(text or '')
    if not s.strip():
        return ''
    staff = extract_staff_names_from_medical_text(s)
    if extra_blacklist:
        staff |= {str(x).strip() for x in extra_blacklist if str(x).strip()}

    votes: Counter[str] = Counter()

    # 1. Explicit key:value patient name labels (`姓名：张秀兰`, `**姓名**：张秀兰`, `患者姓名: 张秀兰`)
    kv_pat = re.compile(
        r'(?<![医报告审核检验核对申请送检操作录入联系人家属单位])'
        r'\*{0,2}(?:患者姓名|病人姓名|受检人姓名|受检者姓名|被检人姓名|体检人姓名|受检人|受检者|被检人|体检人|姓名)\*{0,2}'
        r'\s*[：:]\s*\*{0,2}\s*([\u4e00-\u9fff·]{2,6})'
        r'(?=\s|$|[，,。；;|｜\*\n（(]|性别|年龄|科|门诊|住院|床|号|女|男)'
    )
    for m in kv_pat.finditer(s):
        nm = validate_examinee_name(m.group(1), staff)
        if nm:
            votes[nm] += 3

    # 2. Inline Markdown table key-cell (`| 姓名 | 张秀兰 | 性别 | 女 |`)
    inline_tbl_pat = re.compile(
        r'[|｜]\s*\*{0,2}(?:患者姓名|病人姓名|受检人|受检者|被检人|姓名)\*{0,2}\s*[|｜]\s*\*{0,2}([\u4e00-\u9fff·]{2,6})\*{0,2}\s*[|｜]'
    )
    for m in inline_tbl_pat.finditer(s):
        nm = validate_examinee_name(m.group(1), staff)
        if nm:
            votes[nm] += 3

    # 3. Two-row Markdown header + value tables (`| 姓名 | 性别 | 年龄 |` -> `| --- |` -> `| 张秀兰 | 女 | 60岁 |`)
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    patient_headers = {'姓名', '患者姓名', '病人姓名', '受检人', '受检者', '被检人', '体检人'}
    for idx, ln in enumerate(lines[:-1]):
        if '|' not in ln and '｜' not in ln:
            continue
        cells = [strip_md_bold(c).strip() for c in re.split(r'[|｜]', ln)]
        name_col = next((ci for ci, cv in enumerate(cells) if cv in patient_headers), -1)
        if name_col < 0:
            continue
        # Check if same row is key-value pair or next row (skipping `---` separator) is data row
        for next_idx in range(idx + 1, min(len(lines), idx + 4)):
            nxt = lines[next_idx]
            if '|' not in nxt and '｜' not in nxt:
                break
            nxt_cells = [strip_md_bold(c).strip() for c in re.split(r'[|｜]', nxt)]
            if all(not c or re.fullmatch(r'[:\-\s]+', c) for c in nxt_cells):
                continue
            if name_col < len(nxt_cells):
                nm = validate_examinee_name(nxt_cells[name_col], staff)
                if nm:
                    votes[nm] += 3
            break

    # 4. Space-separated hospital header (`姓名 张秀兰 性别 女 年龄 60岁`) or diagnosis certificate (`兹证明 张秀兰 同志` / `患者 张秀兰，女，60岁`)
    space_hdr_pat = re.compile(
        r'(?<![医报告审核检验申请送检])(?:患者姓名|病人姓名|受检人|姓名)\s+([\u4e00-\u9fff·]{2,5})\s+(?:性别|[男女]\b|年龄|\d{1,3}\s*岁|科别|科室|门诊|住院)'
    )
    for m in space_hdr_pat.finditer(s):
        nm = validate_examinee_name(m.group(1), staff)
        if nm:
            votes[nm] += 2

    cert_pat = re.compile(
        r'(?:兹证明|患者|病人)\s*[：:]?\s*([\u4e00-\u9fff]{2,4})\s*(?:同志|[，,（(\s]+(?:性别\s*[：:]?\s*)?[男女]\s*[，,｜|/\s]+(?:年龄\s*[：:]?\s*)?\d{1,3}\s*岁)'
    )
    for m in cert_pat.finditer(s):
        nm = validate_examinee_name(m.group(1), staff)
        if nm:
            votes[nm] += 2

    if not votes:
        return ''
    return votes.most_common(1)[0][0]


def format_cn_date(raw_ymd: str) -> str:
    """Convert `2020-12-07` or `20-12-7` into `2020年12月7日`."""
    s = str(raw_ymd or '').strip()
    m4 = re.search(r'(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})', s)
    if m4:
        return f'{int(m4.group(1))}年{int(m4.group(2))}月{int(m4.group(3))}日'
    m2 = re.match(r'^(\d{2})[-_.](\d{1,2})[-_.](\d{1,2})', s)
    if m2:
        return f'20{int(m2.group(1)):02d}年{int(m2.group(2))}月{int(m2.group(3))}日'
    return s


def format_cn_date_range(date_range: str) -> tuple[str, bool]:
    """Return `(cn_range_text, is_multi_date)` for `2020-12-07 ~ 2026-05-30` or single date."""
    raw = str(date_range or '').strip()
    if not raw or raw == '未注明日期':
        return '未注明具体日期', False
    parts = [p.strip() for p in re.split(r'\s*(?:~|～|至|—|--)\s*', raw) if p.strip()]
    if len(parts) >= 2 and parts[0] != parts[-1]:
        return f'{format_cn_date(parts[0])}至{format_cn_date(parts[-1])}', True
    return format_cn_date(parts[0]), False


def build_pdf_titles(
    customer_name: str,
    member_name: str,
    relation: str,
    examinee_name: str = '',
) -> dict[str, str]:
    """Build `doc_title`, `person_label`, and `headline`, preferring the examinee's real name from the checkup report."""
    c_name = str(customer_name or '客户').strip()
    m_name = str(member_name or '').strip()
    rel = str(relation or '本人').strip()
    ex_name = validate_examinee_name(examinee_name)
    if not ex_name and not is_generic_member_name(m_name):
        if rel != '本人' or (m_name != c_name):
            ex_name = validate_examinee_name(m_name)

    if ex_name:
        return {
            'real_name': ex_name,
            'short_role': ex_name,
            'doc_title': f'{ex_name}的异常分析总结',
            'person_label': ex_name,
            'headline': f'{ex_name}｜异常问题时间线总结',
        }

    if rel == '本人':
        short_role = '本人'
        base_cust = c_name if c_name else (m_name if m_name and m_name != '本人' else '客户')
        person_label = f'{base_cust} 本人'
    else:
        short_role = m_name if (m_name and m_name != c_name) else rel
        person_label = f'{c_name} {short_role}' if c_name and c_name != short_role else short_role

    return {
        'real_name': '',
        'short_role': short_role,
        'doc_title': f'{short_role}的异常分析总结',
        'person_label': person_label,
        'headline': f'{person_label}｜异常问题时间线总结',
    }


def replace_report_appellations_with_real_name(
    text: str,
    *,
    real_name: str,
    customer_name: str = '',
    relation: str = '',
    old_member_name: str = '',
) -> str:
    """Replace generic kin / patient appellations (`母亲`, `花花 母亲`, `受检人`, `患者`, etc.) in report text with `real_name`."""
    s = str(text or '')
    rn = validate_examinee_name(real_name)
    if not s or not rn:
        return s

    c_esc = re.escape(customer_name.strip()) if customer_name and customer_name.strip() else ''
    kin_terms: list[str] = []
    for k in (old_member_name.strip(), relation.strip()):
        if k and k in GENERIC_KIN_AND_ROLE_NAMES and k not in ('客户', '患者', '病人', '受检人', '受检者', '被检人', '体检人') and k not in kin_terms:
            kin_terms.append(k)
    if relation.strip() in ('母亲', '妈妈') and '母亲' not in kin_terms:
        kin_terms.append('母亲')
    if relation.strip() in ('父亲', '爸爸') and '父亲' not in kin_terms:
        kin_terms.append('父亲')

    for kin in kin_terms:
        k_esc = re.escape(kin)
        if c_esc:
            s = re.sub(rf'{c_esc}\s*(?:的)?\s*{k_esc}', rn, s)
        s = re.sub(rf'(?:客户|家属|该|其)\s*(?:的)?\s*{k_esc}', rn, s)
        s = re.sub(rf'(?<![\u4e00-\u9fff]){k_esc}(?=的异常分析总结|\s*[｜|]\s*异常问题时间线总结)', rn, s)
        s = re.sub(
            rf'(?<!家族史：)(?<!家族史:)(?<![\u4e00-\u9fff]){k_esc}'
            rf'(?=的|于|在|自述|主诉|既往|现|存在|出现|检出|检查|报告|诊断|手术|住院|门诊|目前|有|无|行|曾|，|,|。|；)',
            rn,
            s,
        )

    s = re.sub(r'(?:受检人|受检者|被检人|体检人|患者本人|该患者)', rn, s)
    s = re.sub(r'(?<![\u4e00-\u9fff])患者(?=自述|主诉|既往|于|在|现|存在|出现|检出|目前|有|无|行|因|曾|未)', rn, s)
    s = re.sub(r'(?<=建议|提示|告知)患者', rn, s)
    # Collapse accidental double repetition like `张秀兰张秀兰` if customer_name equaled real_name
    s = s.replace(f'{rn} {rn}', rn).replace(f'{rn}{rn}', rn)
    return s


def strip_md_bold(text: str) -> str:
    """Strip inline Markdown `**...**` (including tolerant spaces & unmatched stray `**`) to plain text."""
    s = str(text or '').strip()
    s = re.sub(r'\*\*\s*([^*]+?)\s*\*\*', r'\1', s)
    s = re.sub(r'__\s*([^_]+?)\s*__', r'\1', s)
    s = s.replace('**', '')
    return s.strip()


def format_inline_md_to_html(text: str) -> str:
    """Escape HTML and convert Markdown `**...**` into `<strong>...</strong>`, stripping any stray unclosed `**`."""
    raw = str(text or '').strip()
    if not raw:
        return ''
    tokens: list[str] = []
    last = 0
    for m in re.finditer(r'\*\*\s*([^*]+?)\s*\*\*', raw):
        if m.start() > last:
            tokens.append(html.escape(raw[last:m.start()].replace('**', '')))
        tokens.append(f'<strong>{html.escape(m.group(1))}</strong>')
        last = m.end()
    if last < len(raw):
        tokens.append(html.escape(raw[last:].replace('**', '')))
    return ''.join(tokens)


def clean_priority_order_item(raw: str) -> str:
    """Strip redundant leading list numbering (`1. `, `1. 1. `, `**1. ...**`) so `<ol>` never prints `1. 1.`."""
    s = str(raw or '').strip()
    if not s:
        return ''
    # Repeatedly strip both plain and bold-wrapped leading numeric prefixes
    for _ in range(3):
        prev = s
        s = re.sub(r'^\s*(?:\d+\s*[\.\、\)\）]\s*)+', '', s)
        s = re.sub(r'^\*\*\s*(?:\d+\s*[\.\、\)\）]\s*)+', '**', s)
        if s == prev:
            break
    return s.strip()


def clean_overall_judgment_item(raw: str) -> str:
    """Strip duplicated intro prefix (`资料明确记载的主要问题包括：`) from bullet items."""
    s = strip_md_bold(raw)
    s = re.sub(r'^(?:资料明确记载的主要问题包括|报告明确记载的主要问题包括|主要问题包括|总体判断)\s*[：:]\s*', '', s).strip()
    return s


def clean_conclusion_text(raw: str) -> str:
    """Strip leading `项目结论：` or `结论：` so rendering `项目结论：{text}` never duplicates the prefix."""
    s = strip_md_bold(raw)
    s = re.sub(r'^(?:项目结论|结论)\s*[：:]\s*', '', s).strip()
    return s


def humanize_source_file_label(file_name: str, fallback_date: str = '') -> tuple[str, str, str]:
    """Derive `(sort_date, group_hint, human_label)` from a medical filename like `20-12-7病理5.jpg` or `25-5-29复查.jpg`."""
    stem = PurePosixPath(str(file_name or '').replace('\\', '/')).stem.strip()
    stem = re.sub(r'^[A-Za-z0-9\u4e00-\u9fff]+_[0-9a-f]{8}_', '', stem)

    sort_ymd = ''
    cn_dt = ''
    rest = stem

    m4 = re.match(r'^(20\d{2})[-_.]?(\d{1,2})[-_.]?(\d{1,2})(?:[_.\-\s]*)(.*)$', stem)
    if m4 and not stem.startswith('微信图片_'):
        y, mo, d, tail = int(m4.group(1)), int(m4.group(2)), int(m4.group(3)), m4.group(4).strip()
        if 1 <= mo <= 12 and 1 <= d <= 31:
            sort_ymd = f'{y:04d}-{mo:02d}-{d:02d}'
            cn_dt = f'{y}年{mo}月{d}日'
            rest = tail
    else:
        m2 = re.match(r'^(\d{2})[-_.](\d{1,2})[-_.](\d{1,2})(?:[_.\-\s]*)(.*)$', stem)
        if m2:
            y, mo, d, tail = 2000 + int(m2.group(1)), int(m2.group(2)), int(m2.group(3)), m2.group(4).strip()
            if 1 <= mo <= 12 and 1 <= d <= 31:
                sort_ymd = f'{y:04d}-{mo:02d}-{d:02d}'
                cn_dt = f'{y}年{mo}月{d}日'
                rest = tail

    clean_tail = re.sub(r'\d+$', '', rest).strip('_- ') if re.search(r'(?:病理|复查|超声|入院|门诊|病历|检验|化验)\d+$', rest) else rest.strip('_- ')
    if stem.startswith('微信图片_') or not clean_tail:
        label = stem
    elif cn_dt:
        label = f'{cn_dt}{clean_tail}'
    else:
        label = clean_tail

    low = f'{stem} {label}'.lower()
    if any(k in low for k in ('病理', '住院', '入院', '出院', '手术')):
        grp = '手术病理及住院记录'
    elif any(k in low for k in ('乳腺', '乳癌', '复查')):
        grp = '专项复查与影像记录'
    elif any(k in low for k in ('超声', '彩超', 'b超', 'ct', 'mri', '核磁', '影像')):
        grp = '超声与影像检查'
    elif any(k in low for k in ('血', '尿', '生化', '肝功', '肾功', '甲功', '检验', '化验', '心电')):
        grp = '检验与心电图检查'
    else:
        grp = '体检与其他检查资料'

    return (sort_ymd or fallback_date or '9999-99-99'), grp, label


def build_medical_source_groups(
    *,
    raw_source_groups: list[dict[str, Any]] | None = None,
    source_file_entries: list[dict[str, Any]] | None = None,
    source_file_names: list[str] | None = None,
    issue_sections: list[dict[str, Any]] | None = None,
    default_date: str = '',
) -> list[dict[str, Any]]:
    """Build grouped `资料来源` entries bound to real `file_id` / `kb_doc_id` links whenever available."""
    file_entries = [dict(x) for x in (source_file_entries or []) if isinstance(x, dict)]
    by_fname: dict[str, dict[str, Any]] = {}
    for fe in file_entries:
        fn = str(fe.get('file_name') or '').strip()
        if fn and fn not in by_fname:
            by_fname[fn] = fe

    def _match_entry_for_label(lbl: str, explicit_fn: str = '') -> dict[str, Any] | None:
        if explicit_fn and explicit_fn in by_fname:
            return by_fname[explicit_fn]
        for fn, fe in by_fname.items():
            if fn in lbl or PurePosixPath(fn).stem in lbl:
                return fe
        m_dt = re.search(r'(20\d{2})年(\d{1,2})月(\d{1,2})日', lbl)
        if m_dt:
            y4, mo, dy = int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3))
            y2 = y4 % 100
            prefixes = (
                f'{y4:04d}-{mo:02d}-{dy:02d}',
                f'{y4:04d}{mo:02d}{dy:02d}',
                f'{y2:02d}-{mo}-{dy}',
                f'{y2:02d}-{mo:02d}-{dy:02d}',
            )
            candidates = [fe for fn, fe in by_fname.items() if fn.startswith(prefixes)]
            if len(candidates) == 1:
                return candidates[0]
            if len(candidates) > 1:
                for cand in candidates:
                    cfn = str(cand.get('file_name') or '')
                    if ('入院' in lbl or '住院' in lbl) and ('入院' in cfn or '住院' in cfn):
                        return cand
                    if '病理' in lbl and '病理' in cfn:
                        return cand
                    if ('超声' in lbl or '复查' in lbl) and ('复查' in cfn or '超声' in cfn):
                        return cand
                return candidates[0]
        return None

    # 1. If LLM provided explicit `source_groups`, enrich them with real `file_id` / `kb_doc_id`
    if isinstance(raw_source_groups, list) and raw_source_groups:
        enriched_groups: list[dict[str, Any]] = []
        for grp in raw_source_groups:
            if not isinstance(grp, dict):
                continue
            g_title = str(grp.get('group_title') or grp.get('title') or '核对资料').strip().rstrip('：:')
            raw_items = grp.get('items') if isinstance(grp.get('items'), list) else []
            norm_items: list[dict[str, str]] = []
            for it in raw_items:
                if isinstance(it, dict):
                    lbl = strip_md_bold(str(it.get('label') or it.get('file_name') or '').strip())
                    exp_fn = str(it.get('file_name') or '').strip()
                    fid = str(it.get('file_id') or '').strip()
                    kbid = str(it.get('kb_doc_id') or '').strip()
                else:
                    lbl = strip_md_bold(str(it or '').strip())
                    exp_fn, fid, kbid = '', '', ''
                if not lbl:
                    continue
                matched = _match_entry_for_label(lbl, exp_fn)
                if matched:
                    fid = fid or str(matched.get('file_id') or '')
                    kbid = kbid or str(matched.get('kb_doc_id') or '')
                    exp_fn = exp_fn or str(matched.get('file_name') or '')
                norm_items.append({
                    'label': lbl,
                    'file_name': exp_fn,
                    'file_id': fid,
                    'kb_doc_id': kbid,
                })
            if norm_items:
                enriched_groups.append({'group_title': g_title, 'items': norm_items})
        if enriched_groups:
            return enriched_groups

    # 2. Build grouped sources from `source_file_entries` / `source_file_names`
    all_fnames = list(by_fname.keys())
    for fn in source_file_names or []:
        s_fn = str(fn or '').strip()
        if s_fn and s_fn not in all_fnames and not s_fn.lower().endswith('.zip'):
            all_fnames.append(s_fn)

    if all_fnames:
        grouped_map: dict[str, list[tuple[str, dict[str, str]]]] = {}
        seen_labels: set[str] = set()
        for fn in all_fnames:
            if fn.lower().endswith('.zip'):
                continue
            sort_key, grp_name, human_lbl = humanize_source_file_label(fn, default_date)
            fe = by_fname.get(fn) or {}
            # Disambiguate identical humanized labels when multiple pages exist on the same date
            final_lbl = human_lbl
            if final_lbl in seen_labels and fn != human_lbl:
                final_lbl = f'{human_lbl}（{PurePosixPath(fn).stem}）'
            seen_labels.add(final_lbl)
            grouped_map.setdefault(grp_name, []).append((
                sort_key,
                {
                    'label': final_lbl,
                    'file_name': fn,
                    'file_id': str(fe.get('file_id') or ''),
                    'kb_doc_id': str(fe.get('kb_doc_id') or ''),
                },
            ))
        if grouped_map:
            group_order = [
                '手术病理及住院记录',
                '专项复查与影像记录',
                '超声与影像检查',
                '检验与心电图检查',
                '体检与其他检查资料',
            ]
            out_groups: list[dict[str, Any]] = []
            for g_key in [*group_order, *[k for k in grouped_map if k not in group_order]]:
                entries = grouped_map.get(g_key)
                if not entries:
                    continue
                entries.sort(key=lambda x: (x[0], x[1]['file_name']))
                out_groups.append({
                    'group_title': g_key,
                    'items': [item for _, item in entries],
                })
            return out_groups

    # 3. Fallback: derive from `issue_sections` sources
    fallback_items: list[dict[str, str]] = []
    seen_s: set[str] = set()
    for sec in issue_sections or []:
        if not isinstance(sec, dict):
            continue
        for s in sec.get('sources') or []:
            s_clean = strip_md_bold(str(s or '').strip())
            if s_clean and s_clean not in seen_s:
                seen_s.add(s_clean)
                matched = _match_entry_for_label(s_clean)
                fallback_items.append({
                    'label': s_clean,
                    'file_name': str((matched or {}).get('file_name') or ''),
                    'file_id': str((matched or {}).get('file_id') or ''),
                    'kb_doc_id': str((matched or {}).get('kb_doc_id') or ''),
                })
    if not fallback_items and default_date:
        fallback_items.append({
            'label': f'{format_cn_date(default_date)}体检及医疗资料',
            'file_name': '',
            'file_id': '',
            'kb_doc_id': '',
        })
    return [{'group_title': '核对报告与记录', 'items': fallback_items}] if fallback_items else []


def build_priority_order_items(
    issue_sections: list[dict[str, Any]],
    priority_followups: list[Any] | None = None,
    explicit_priority_order: list[Any] | None = None,
) -> list[str]:
    """Build the numbered `建议优先顺序` items strictly following original report advice boundaries."""
    if isinstance(explicit_priority_order, list) and explicit_priority_order:
        cleaned = [clean_priority_order_item(str(x)) for x in explicit_priority_order]
        cleaned = [c for c in cleaned if c]
        if cleaned:
            return cleaned

    ranked_items: list[str] = []
    unranked_names: list[str] = []

    for sec in issue_sections:
        if not isinstance(sec, dict):
            continue
        iname = strip_md_bold(str(sec.get('issue_name') or '').strip())
        if not iname:
            continue
        focus_list = sec.get('focus_points') if isinstance(sec.get('focus_points'), list) else []
        focus_joined = '；'.join(str(x).strip() for x in focus_list if str(x).strip()) or str(sec.get('current_focus') or '').strip()
        concl = clean_conclusion_text(str(sec.get('conclusion') or ''))

        has_explicit_report_advice = (
            bool(focus_joined)
            and '未提供进一步检查' not in focus_joined
            and '未给出明确复查' not in focus_joined
            and focus_joined.rstrip('。') != '建议携原报告向医生确认'
            and not focus_joined.startswith('病历未提供')
            and not focus_joined.startswith('报告未提供')
        )
        if has_explicit_report_advice:
            adv_clean = re.sub(r'^(?:原报告建议|需复查)\s*[：:]\s*', '', strip_md_bold(focus_joined)).strip()
            basis_clean = concl or (
                strip_md_bold(str((sec.get('records') or [{}])[-1].get('finding') or ''))[:80]
            )
            ranked_items.append(f'**{iname}｜报告依据：**{basis_clean}｜**原文建议：**{adv_clean}')
        else:
            unranked_names.append(iname)

    if not ranked_items and isinstance(priority_followups, list):
        for pf in priority_followups:
            if isinstance(pf, dict) and str(pf.get('advice') or '').strip():
                adv = strip_md_bold(str(pf.get('advice') or '').strip())
                bas = strip_md_bold(str(pf.get('basis') or '原报告记载').strip())
                ranked_items.append(f'**原报告建议复查事项｜报告依据：**{bas}｜**原文建议：**{adv}')

    if unranked_names:
        joined_names = '、'.join(unranked_names)
        if len(unranked_names) == 1:
            ranked_items.append(
                f'{joined_names}的现有报告未给出明确复查周期或就诊优先级建议，建议携原报告向医生确认。'
            )
        else:
            ranked_items.append(
                f'{joined_names}的现有报告均未给出明确复查或就诊建议，因此不依据现有材料排列优先级，建议分别携原报告向医生确认。'
            )

    if not ranked_items:
        ranked_items.append('现有报告均未给出明确复查周期或就诊建议，因此不依据现有材料排列优先级，建议携原报告向医生确认。')

    return ranked_items


def render_pdf_structured_markdown(td: dict[str, Any]) -> str:
    """Render the complete unified Markdown document matching the 4-page PDF structure 1:1."""
    doc_title = str(td.get('doc_title') or '本人的异常分析总结').strip()
    headline = str(td.get('headline') or '受检人｜异常问题时间线总结').strip()
    scope_p = str(td.get('scope_paragraph') or '').strip()
    judgments = [clean_overall_judgment_item(str(x)) for x in (td.get('overall_judgments') or []) if clean_overall_judgment_item(str(x))]
    sections = [s for s in (td.get('issue_sections') or []) if isinstance(s, dict)]
    priorities = [clean_priority_order_item(str(x)) for x in (td.get('priority_order') or []) if clean_priority_order_item(str(x))]
    urgent = str(td.get('urgent_notice') or '现有报告未提供紧急就医提示').strip().rstrip('。') + '。'
    source_groups = [g for g in (td.get('source_groups') or []) if isinstance(g, dict)]

    lines: list[str] = [
        f'# {doc_title}',
        '',
        f'# {headline}',
        '',
        scope_p,
        '',
        '## 总体判断',
        '',
    ]
    if judgments:
        lines.append('资料明确记载的主要问题包括：')
        lines.append('')
        for j in judgments:
            lines.append(f'- {j}')
    else:
        lines.append(str(td.get('overview') or '已对现有报告中直接可见的记录完成核对整理。'))

    for sec in sections:
        iname = strip_md_bold(str(sec.get('issue_name') or '异常关注项'))
        concl = clean_conclusion_text(str(sec.get('conclusion') or ''))
        recs = [r for r in (sec.get('records') or []) if isinstance(r, dict)]
        recs.sort(key=lambda r: str(r.get('date') or ''))

        lines.extend(['', f'## {iname}', ''])
        if concl:
            lines.append(f'**项目结论：{concl}**')
            lines.append('')

        if len(recs) >= 2:
            lines.append('| 时间 | 检查及发现 | 变化与解读 |')
            lines.append('| --- | --- | --- |')
            for r in recs:
                dt = str(r.get('date') or '').replace('|', '｜').strip()
                fd = strip_md_bold(str(r.get('finding') or '')).replace('|', '｜')
                ch = strip_md_bold(str(r.get('change_interpretation') or '')).replace('|', '｜')
                lines.append(f'| {dt} | {fd} | {ch} |')
            lines.append('')
        else:
            narrative = str(sec.get('single_narrative') or '').strip()
            if not narrative and recs:
                r0 = recs[0]
                dt_cn = format_cn_date(str(r0.get('date') or ''))
                fd0 = strip_md_bold(str(r0.get('finding') or ''))
                narrative = f'{dt_cn}报告记载：{fd0}' if dt_cn and dt_cn not in fd0 else fd0
            if narrative:
                lines.append(narrative)
                lines.append('')
            s_bullets = [str(b).strip() for b in (sec.get('single_bullets') or []) if str(b).strip()]
            if s_bullets:
                for b in s_bullets:
                    lines.append(f'- {b}')
                lines.append('')
            s_note = str(sec.get('single_note') or '').strip()
            if s_note:
                lines.append(s_note)
                lines.append('')

        lines.append('### 目前重点')
        lines.append('')
        f_pts = [str(x).strip() for x in (sec.get('focus_points') or []) if str(x).strip()]
        if not f_pts:
            f_pts = [str(sec.get('current_focus') or '报告未提供进一步检查或复查建议，建议携原报告向医生确认。').strip()]
        for fp in f_pts:
            lines.append(f'- {fp}')

    lines.extend(['', '## 建议优先顺序', ''])
    for idx, p_item in enumerate(priorities, start=1):
        lines.append(f'{idx}. {p_item}')

    lines.extend(['', '## 需要尽快就医的情况', '', urgent])

    if source_groups:
        lines.extend(['', '## 资料来源', ''])
        for grp in source_groups:
            g_title = str(grp.get('group_title') or '核对资料').strip().rstrip('：:')
            lines.append(f'{g_title}：')
            lines.append('')
            for it in grp.get('items') or []:
                lbl = str(it.get('label') if isinstance(it, dict) else it).strip()
                fid = str(it.get('file_id') or '').strip() if isinstance(it, dict) else ''
                if lbl:
                    if fid:
                        lines.append(f'- [{lbl}](/api/crm/files/{fid}?inline=1)')
                    else:
                        lines.append(f'- {lbl}')
            lines.append('')

    return '\n'.join(lines).strip()


def normalize_or_upgrade_medical_timeline(
    rep_payload: dict[str, Any],
    *,
    customer_name: str,
    extra_source_files: list[dict[str, Any]] | None = None,
    examinee_name: str = '',
) -> tuple[dict[str, Any], str]:
    """Ensure ANY `crm_medical_report` payload has a complete `pdf_v2` `timeline_data` + Markdown."""
    raw_member_name = str(rep_payload.get('member_name') or '').strip()
    relation = str(rep_payload.get('relation') or '本人').strip()
    rep_date = str(rep_payload.get('report_date') or '').strip()
    detected_ex_name = (
        validate_examinee_name(examinee_name)
        or validate_examinee_name(str(rep_payload.get('examinee_name') or ''))
        or validate_examinee_name(str((rep_payload.get('timeline_data') or {}).get('examinee_name') or ''))
        or extract_examinee_name_from_medical_text(str(rep_payload.get('raw_text') or ''))
    )
    eff_member_name = detected_ex_name if (detected_ex_name and is_generic_member_name(raw_member_name)) else raw_member_name
    titles = build_pdf_titles(customer_name, eff_member_name, relation, examinee_name=detected_ex_name)
    real_name = titles.get('real_name') or ''

    def _sub_name(val: str) -> str:
        if not real_name or not val:
            return val
        return replace_report_appellations_with_real_name(
            val,
            real_name=real_name,
            customer_name=customer_name,
            relation=relation,
            old_member_name=raw_member_name,
        )

    merged_sf_entries: list[dict[str, Any]] = []
    seen_fids: set[str] = set()
    for src_list in (rep_payload.get('source_files') or [], extra_source_files or []):
        for sf in src_list:
            if not isinstance(sf, dict):
                continue
            key = str(sf.get('file_id') or sf.get('file_name') or '')
            if key and key not in seen_fids:
                seen_fids.add(key)
                merged_sf_entries.append(sf)

    fnames = [str(x).strip() for x in (rep_payload.get('file_names') or []) if str(x).strip()]
    if not fnames and rep_payload.get('file_name'):
        fnames = [str(rep_payload['file_name']).strip()]
    for sf in merged_sf_entries:
        fn = str(sf.get('file_name') or '').strip()
        if fn and fn not in fnames:
            fnames.append(fn)

    existing_td = rep_payload.get('timeline_data')
    td: dict[str, Any] = dict(existing_td) if isinstance(existing_td, dict) else {}

    # Derive issue_sections from existing `timeline_data` OR legacy `abnormal_items`
    raw_sections = td.get('issue_sections') if isinstance(td.get('issue_sections'), list) else []
    if not raw_sections:
        raw_summary = str(rep_payload.get('ai_summary') or '')
        is_unreadable = '未识别到清晰文字' in raw_summary or '未识别到清晰文字' in str(rep_payload.get('raw_text') or '')
        if not is_unreadable:
            for ab in rep_payload.get('abnormal_items') or []:
                if not isinstance(ab, dict) or not str(ab.get('item') or '').strip():
                    continue
                iname = strip_md_bold(str(ab.get('item') or '异常提示'))
                val_txt = strip_md_bold(str(ab.get('value') or f'报告提及{iname}'))
                dt_use = rep_date or '未注明日期'
                raw_sections.append({
                    'issue_name': iname,
                    'severity': str(ab.get('severity') or '中度观察'),
                    'conclusion': f'{format_cn_date(dt_use)}报告记载{val_txt.rstrip("。") }。',
                    'records': [{
                        'date': dt_use,
                        'finding': val_txt,
                        'change_interpretation': '本次报告首次记载。',
                        'source': fnames[0] if fnames else f'{dt_use}体检资料',
                    }],
                    'single_narrative': f'报告日期为{format_cn_date(dt_use)}。报告原文记载：{val_txt.rstrip("。") }。',
                    'focus_points': ['报告未提供进一步检查、复查周期或就诊建议，建议携原报告向医生确认。'],
                    'current_focus': '建议携原报告向医生确认',
                    'sources': fnames[:3] or [f'{dt_use}体检资料'],
                })

    # Normalize every issue section into `pdf_v2` shape
    all_rec_dates: list[str] = []
    norm_sections: list[dict[str, Any]] = []
    for idx, sec in enumerate(raw_sections, start=1):
        if not isinstance(sec, dict):
            continue
        iname = strip_md_bold(str(sec.get('issue_name') or f'异常问题 {idx}'))
        recs = [dict(r) for r in (sec.get('records') or []) if isinstance(r, dict)]
        recs.sort(key=lambda r: str(r.get('date') or ''))
        for r in recs:
            d_val = str(r.get('date') or '').strip()
            if re.match(r'^20\d{2}-\d{2}-\d{2}', d_val):
                all_rec_dates.append(d_val[:10])
            r['finding'] = strip_md_bold(str(r.get('finding') or ''))
            r['change_interpretation'] = strip_md_bold(str(r.get('change_interpretation') or '本次报告首次记载。'))

        concl = clean_conclusion_text(str(sec.get('conclusion') or ''))
        if not concl and recs:
            if len(recs) >= 2:
                concl = f'跨 {len(recs)} 次检查记录追踪{iname}，最新一次（{format_cn_date(recs[-1]["date"])}）记载：{recs[-1]["finding"].rstrip("。") }。'
            else:
                concl = f'{format_cn_date(recs[0].get("date") or rep_date)}报告明确记载：{recs[0]["finding"].rstrip("。") }。'

        single_narrative = str(sec.get('single_narrative') or '').strip()
        if len(recs) == 1 and not single_narrative:
            r0 = recs[0]
            dt_cn = format_cn_date(str(r0.get('date') or rep_date))
            fd0 = r0['finding'].rstrip('。')
            if dt_cn and dt_cn not in fd0 and str(r0.get('date') or '') not in fd0:
                single_narrative = f'检查记录日期为{dt_cn}。报告记载：{fd0}。'
            else:
                single_narrative = f'{fd0}。'

        raw_focus_pts = sec.get('focus_points') if isinstance(sec.get('focus_points'), list) else []
        focus_points = [str(x).strip() for x in raw_focus_pts if str(x).strip()]
        cur_focus_str = str(sec.get('current_focus') or '').strip()
        if not focus_points:
            if cur_focus_str and cur_focus_str != '建议携原报告向医生确认':
                focus_points = [cur_focus_str]
            else:
                focus_points = ['报告未提供进一步检查、复查周期或就诊建议，建议携原报告向医生确认。']
        if not cur_focus_str:
            cur_focus_str = (
                '建议携原报告向医生确认'
                if any('建议携原报告向医生确认' in fp and '未提供' in fp for fp in focus_points)
                else strip_md_bold(focus_points[0])
            )

        norm_sections.append({
            'issue_name': _sub_name(iname),
            'severity': str(sec.get('severity') or '中度观察').strip(),
            'conclusion': _sub_name(concl),
            'records': [
                {
                    **r,
                    'finding': _sub_name(str(r.get('finding') or '')),
                    'change_interpretation': _sub_name(str(r.get('change_interpretation') or '本次报告首次记载。')),
                }
                for r in recs
            ],
            'single_narrative': _sub_name(single_narrative),
            'single_bullets': [_sub_name(str(b).strip()) for b in (sec.get('single_bullets') or []) if str(b).strip()],
            'single_note': _sub_name(str(sec.get('single_note') or '').strip()),
            'focus_points': [_sub_name(fp) for fp in focus_points],
            'current_focus': _sub_name(cur_focus_str),
            'sources': [str(s).strip() for s in (sec.get('sources') or []) if str(s).strip()],
        })

    # Also collect dates from filenames so multi-year archives reflect the full span accurately
    for fn in fnames:
        s_ymd, _, _ = humanize_source_file_label(fn, '')
        if re.match(r'^20\d{2}-\d{2}-\d{2}$', s_ymd):
            all_rec_dates.append(s_ymd)
    all_rec_dates = sorted(set(all_rec_dates))

    raw_date_range = str(td.get('date_range') or '').strip()
    if not raw_date_range or ('~' not in raw_date_range and len(all_rec_dates) >= 2):
        if len(all_rec_dates) >= 2:
            raw_date_range = f'{all_rec_dates[0]} ~ {all_rec_dates[-1]}'
        elif len(all_rec_dates) == 1:
            raw_date_range = all_rec_dates[0]
        else:
            raw_date_range = rep_date or '未注明日期'

    cn_range, is_multi = format_cn_date_range(raw_date_range)
    dedup_note = str(td.get('dedup_note') or '').strip().rstrip('。；;')
    if not dedup_note:
        non_zip_cnt = len([f for f in fnames if not f.lower().endswith('.zip')]) or max(1, len(fnames))
        dedup_note = f'共核对 {non_zip_cnt} 份医疗与体检资料，同次检查的纸质报告、截图或打印页已合并处理'

    data_gaps = str(td.get('data_gaps') or '').strip()
    if '历史材料仅反映各报告日期的情况' not in data_gaps:
        data_gaps = (data_gaps.rstrip('。；;') + '；历史材料仅反映各报告日期的情况。').lstrip('；')

    scope_paragraph = str(td.get('scope_paragraph') or '').strip()
    if not scope_paragraph:
        range_prefix = f'资料时间范围为{cn_range}' if is_multi else f'资料时间为{cn_range}'
        gap_extra = ''
        clean_gap_core = re.sub(r'；?历史材料仅反映各报告日期的情况。?', '', data_gaps).strip('。；; ')
        if clean_gap_core and '未发现明显缺页' not in clean_gap_core and '基于当前已提供页面整理' not in clean_gap_core:
            gap_extra = f'{clean_gap_core}。'
        dedup_tail = dedup_note if '重复报告不重复计算' in dedup_note else f'{dedup_note}；重复报告不重复计算'
        scope_paragraph = f'{range_prefix}，均为历史医疗资料，不能代表当前状态。{dedup_tail.rstrip("。")}。{gap_extra}'.strip()

    scope_paragraph = _sub_name(scope_paragraph)
    overall_judgments = [
        _sub_name(clean_overall_judgment_item(str(x)))
        for x in (td.get('overall_judgments') or [])
        if clean_overall_judgment_item(str(x))
    ]
    if not overall_judgments and norm_sections:
        for sec in norm_sections:
            c_txt = sec['conclusion'].rstrip('。') + '。'
            if sec['issue_name'] not in c_txt:
                overall_judgments.append(f"{sec['issue_name']}：{c_txt}")
            else:
                overall_judgments.append(c_txt)

    overview = _sub_name(str(td.get('overview') or '').strip())
    if not overview:
        overview = '；'.join(overall_judgments) if overall_judgments else '已对现有报告可见记录完成归并核对。'

    urgent_notice = _sub_name(str(td.get('urgent_notice') or '现有报告未提供紧急就医提示').strip().rstrip('。'))

    priority_followups = td.get('priority_followups') if isinstance(td.get('priority_followups'), list) else []
    priority_order = [
        _sub_name(item)
        for item in build_priority_order_items(
            norm_sections,
            priority_followups=priority_followups,
            explicit_priority_order=td.get('priority_order') if isinstance(td.get('priority_order'), list) else None,
        )
    ]

    source_groups = build_medical_source_groups(
        raw_source_groups=td.get('source_groups') if isinstance(td.get('source_groups'), list) else None,
        source_file_entries=merged_sf_entries,
        source_file_names=fnames,
        issue_sections=norm_sections,
        default_date=rep_date,
    )

    # Always force canonical real-name `doc_title` / `headline` when examinee's real name is known,
    # replacing stale generic titles like `母亲的异常分析总结` or `花花 母亲｜异常问题时间线总结`.
    if real_name:
        final_doc_title = titles['doc_title']
        final_headline = titles['headline']
    else:
        final_doc_title = str(td.get('doc_title') or titles['doc_title']).strip()
        final_headline = str(td.get('headline') or titles['headline']).strip()

    final_td: dict[str, Any] = {
        'skill': 'medical-checkup-timeline',
        'format_version': 'pdf_v2',
        'examinee_name': real_name,
        'doc_title': final_doc_title,
        'person_label': titles['person_label'],
        'headline': final_headline,
        'date_range': raw_date_range,
        'scope_paragraph': scope_paragraph,
        'dedup_note': dedup_note,
        'data_gaps': data_gaps,
        'overall_judgments': overall_judgments,
        'overview': overview,
        'issue_sections': norm_sections,
        'priority_followups': priority_followups,
        'priority_order': priority_order,
        'urgent_notice': urgent_notice,
        'source_groups': source_groups,
    }
    return final_td, render_pdf_structured_markdown(final_td)


def render_medical_timeline_pdf_html(
    td: dict[str, Any],
    *,
    base_url: str = '',
    font_css_uri: str = '',
) -> str:
    """Render standalone A4 print HTML reproducing the reference 4-page PDF typography and layout."""
    doc_title = html.escape(str(td.get('doc_title') or '本人的异常分析总结'))
    headline = html.escape(str(td.get('headline') or '受检人｜异常问题时间线总结'))
    scope_p = format_inline_md_to_html(str(td.get('scope_paragraph') or ''))
    judgments = [clean_overall_judgment_item(str(x)) for x in (td.get('overall_judgments') or []) if clean_overall_judgment_item(str(x))]
    sections = [s for s in (td.get('issue_sections') or []) if isinstance(s, dict)]
    priorities = [clean_priority_order_item(str(x)) for x in (td.get('priority_order') or []) if clean_priority_order_item(str(x))]
    urgent = format_inline_md_to_html(str(td.get('urgent_notice') or '现有报告未提供紧急就医提示').rstrip('。') + '。')
    source_groups = [g for g in (td.get('source_groups') or []) if isinstance(g, dict)]
    clean_base = base_url.rstrip('/')

    font_link = f'<link rel="stylesheet" href="{html.escape(font_css_uri)}">' if font_css_uri else ''

    parts: list[str] = [
        '<!doctype html>',
        '<html lang="zh-CN">',
        '<head>',
        '<meta charset="utf-8">',
        f'<title>{headline}</title>',
        font_link,
        '<style>',
        '@page { size: A4; margin: 18mm 18mm 18mm 18mm; }',
        '* { box-sizing: border-box; }',
        'body {',
        '  margin: 0;',
        '  padding: 0;',
        '  font-family: "Noto Sans SC Variable", "Noto Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;',
        '  color: #1e293b;',
        '  background: #ffffff;',
        '  font-size: 13.5px;',
        '  line-height: 1.8;',
        '  -webkit-print-color-adjust: exact;',
        '  print-color-adjust: exact;',
        '}',
        '.pdf-container { max-width: 760px; margin: 0 auto; }',
        '.doc-role-title { font-size: 22px; font-weight: 800; color: #0f172a; margin: 0 0 6px; line-height: 1.32; letter-spacing: -0.2px; }',
        'h1.main-headline { font-size: 15px; font-weight: 600; color: #475569; margin: 0 0 16px; padding-bottom: 12px; border-bottom: 1.5px solid #e2e8f0; line-height: 1.45; }',
        'p.scope-intro { margin: 0 0 22px; padding: 10px 14px; background: #f8fafc; border-left: 3px solid #94a3b8; border-radius: 0 6px 6px 0; color: #475569; font-size: 12.5px; line-height: 1.78; }',
        'h2.sec-h2 { font-size: 17px; font-weight: 700; color: #0f172a; margin: 26px 0 12px; padding: 0 0 6px 10px; border-left: 3.5px solid #0f766e; border-bottom: 1px solid #f1f5f9; line-height: 1.4; break-after: avoid; page-break-after: avoid; }',
        'h3.issue-h2 { font-size: 15px; font-weight: 700; color: #0f172a; margin: 18px 0 8px; padding-top: 12px; border-top: 1px solid #f1f5f9; line-height: 1.42; break-after: avoid; page-break-after: avoid; }',
        'h3.issue-h2.is-first { margin-top: 12px; padding-top: 0; border-top: 0; }',
        'h4.sec-h3 { font-size: 13px; font-weight: 700; color: #0f766e; margin: 12px 0 6px; line-height: 1.45; break-after: avoid; page-break-after: avoid; }',
        'p.body-p { margin: 0 0 10px; color: #1e293b; font-size: 13.5px; line-height: 1.8; }',
        'p.item-conclusion { margin: 0 0 12px; padding: 8px 12px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; font-weight: 600; color: #0f172a; font-size: 13.5px; line-height: 1.72; break-after: avoid; page-break-after: avoid; }',
        'ul.bullet-list, ol.num-list { margin: 6px 0 14px; padding-left: 22px; color: #1e293b; font-size: 13.5px; }',
        'ul.bullet-list li, ol.num-list li { margin-bottom: 6px; line-height: 1.78; }',
        'table.timeline-table { width: 100%; border-collapse: collapse; margin: 10px 0 16px; font-size: 13px; }',
        'table.timeline-table thead { display: table-header-group; }',
        'table.timeline-table th {',
        '  background: #f8fafc;',
        '  color: #334155;',
        '  font-weight: 600;',
        '  font-size: 12.5px;',
        '  text-align: left;',
        '  padding: 9px 11px;',
        '  border-bottom: 1.5px solid #cbd5e1;',
        '}',
        'table.timeline-table td {',
        '  padding: 10px 11px;',
        '  vertical-align: top;',
        '  text-align: left;',
        '  color: #1e293b;',
        '  line-height: 1.7;',
        '  border-bottom: 1px solid #e2e8f0;',
        '}',
        'table.timeline-table tr { break-inside: avoid; page-break-inside: avoid; }',
        'table.timeline-table td.col-date { width: 88px; color: #475569; font-variant-numeric: tabular-nums; }',
        'table.timeline-table td.col-finding { width: 57%; }',
        'p.src-group-title { margin: 14px 0 6px; color: #334155; font-size: 13.5px; font-weight: 600; break-after: avoid; page-break-after: avoid; }',
        'a.src-link { color: #1d4ed8; font-size: 13px; text-decoration: underline; }',
        '</style>',
        '</head>',
        '<body>',
        '<div class="pdf-container">',
        f'<div class="doc-role-title">{doc_title}</div>',
        f'<h1 class="main-headline">{headline}</h1>',
        f'<p class="scope-intro">{scope_p}</p>',
        '<h2 class="sec-h2">总体判断</h2>',
    ]

    if judgments:
        parts.append('<p class="body-p">资料明确记载的主要问题包括：</p>')
        parts.append('<ul class="bullet-list">')
        for j in judgments:
            parts.append(f'<li>{format_inline_md_to_html(j)}</li>')
        parts.append('</ul>')
    else:
        parts.append(f'<p class="body-p">{format_inline_md_to_html(str(td.get("overview") or ""))}</p>')

    if sections:
        parts.append('<h2 class="sec-h2">异常问题分项时间线</h2>')

    for s_idx, sec in enumerate(sections, start=1):
        iname = html.escape(strip_md_bold(str(sec.get('issue_name') or '异常关注项')))
        concl = clean_conclusion_text(str(sec.get('conclusion') or ''))
        recs = [r for r in (sec.get('records') or []) if isinstance(r, dict)]
        recs.sort(key=lambda r: str(r.get('date') or ''))

        first_cls = ' is-first' if s_idx == 1 else ''
        parts.append(f'<h3 class="issue-h2{first_cls}">{s_idx}. {iname}</h3>')
        if concl:
            parts.append(f'<p class="item-conclusion">项目结论：{html.escape(concl)}</p>')

        if len(recs) >= 2:
            parts.append('<table class="timeline-table">')
            parts.append('<thead><tr><th>时间</th><th>检查及发现</th><th>变化与解读</th></tr></thead>')
            parts.append('<tbody>')
            for r in recs:
                dt_h = html.escape(str(r.get('date') or ''))
                fd_h = format_inline_md_to_html(str(r.get('finding') or ''))
                ch_h = format_inline_md_to_html(str(r.get('change_interpretation') or ''))
                parts.append(
                    f'<tr><td class="col-date">{dt_h}</td><td class="col-finding">{fd_h}</td><td>{ch_h}</td></tr>'
                )
            parts.append('</tbody></table>')
        else:
            narrative = str(sec.get('single_narrative') or '').strip()
            if not narrative and recs:
                r0 = recs[0]
                dt_cn = format_cn_date(str(r0.get('date') or ''))
                fd0 = strip_md_bold(str(r0.get('finding') or ''))
                narrative = f'{dt_cn}报告记载：{fd0}' if dt_cn and dt_cn not in fd0 else fd0
            if narrative:
                parts.append(f'<p class="body-p">{format_inline_md_to_html(narrative)}</p>')
            s_bullets = [str(b).strip() for b in (sec.get('single_bullets') or []) if str(b).strip()]
            if s_bullets:
                parts.append('<ul class="bullet-list">')
                for b in s_bullets:
                    parts.append(f'<li>{format_inline_md_to_html(b)}</li>')
                parts.append('</ul>')
            s_note = str(sec.get('single_note') or '').strip()
            if s_note:
                parts.append(f'<p class="body-p">{format_inline_md_to_html(s_note)}</p>')

        parts.append('<h4 class="sec-h3">目前重点</h4>')
        f_pts = [str(x).strip() for x in (sec.get('focus_points') or []) if str(x).strip()]
        if not f_pts:
            f_pts = [str(sec.get('current_focus') or '报告未提供进一步检查或复查建议，建议携原报告向医生确认。')]
        parts.append('<ul class="bullet-list">')
        for fp in f_pts:
            parts.append(f'<li>{format_inline_md_to_html(fp)}</li>')
        parts.append('</ul>')

    parts.append('<h2 class="sec-h2">建议优先顺序</h2>')
    parts.append('<ol class="num-list">')
    for p_item in priorities:
        parts.append(f'<li>{format_inline_md_to_html(p_item)}</li>')
    parts.append('</ol>')

    parts.append('<h2 class="sec-h2">需要尽快就医的情况</h2>')
    parts.append(f'<p class="body-p">{urgent}</p>')

    if source_groups:
        parts.append('<h2 class="sec-h2">资料来源</h2>')
        for grp in source_groups:
            g_title = html.escape(str(grp.get('group_title') or '核对资料').strip().rstrip('：:'))
            parts.append(f'<p class="src-group-title">{g_title}：</p>')
            parts.append('<ul class="bullet-list">')
            for it in grp.get('items') or []:
                lbl = html.escape(str(it.get('label') if isinstance(it, dict) else it).strip())
                fid = str(it.get('file_id') or '').strip() if isinstance(it, dict) else ''
                if not lbl:
                    continue
                if fid and clean_base:
                    href = html.escape(f'{clean_base}/api/crm/files/{fid}?inline=1')
                    parts.append(f'<li><a class="src-link" href="{href}" target="_blank">{lbl}</a></li>')
                elif fid:
                    parts.append(f'<li><span style="color:#1d4ed8;text-decoration:underline">{lbl}</span></li>')
                else:
                    parts.append(f'<li>{lbl}</li>')
            parts.append('</ul>')

    parts.extend(['</div>', '</body>', '</html>'])
    return '\n'.join(parts)


def _resolve_headless_browser_and_font() -> tuple[str | None, str]:
    """Find managed `chrome-headless-shell` (with local Noto Sans SC font) or system Chrome/Chromium."""
    font_uri = ''
    try:
        from scripts import lanshu_runtime as lr

        rs = lr.runtime_settings()
        if rs:
            rt_root, _, browser_path = rs
            font_css = rt_root / 'node_modules' / '@fontsource-variable' / 'noto-sans-sc' / 'index.css'
            if font_css.is_file():
                font_uri = font_css.as_uri()
            if browser_path and Path(browser_path).is_file() and os.access(browser_path, os.X_OK):
                return str(browser_path), font_uri
    except Exception:
        pass

    if not font_uri:
        fallback_font = (
            Path.home()
            / '.local/share/acquisition-space/lanshu/node_modules/@fontsource-variable/noto-sans-sc/index.css'
        )
        if fallback_font.is_file():
            font_uri = fallback_font.as_uri()

    candidates = [
        shutil.which('google-chrome'),
        shutil.which('chromium'),
        shutil.which('chromium-browser'),
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        '/Applications/Chromium.app/Contents/MacOS/Chromium',
        '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
    ]
    for cand in candidates:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return str(cand), font_uri
    return None, font_uri


def _build_minimal_cjk_pdf_fallback(md_text: str) -> bytes:
    """Pure-Python `%PDF-1.4` fallback using Adobe CIDFont `STSong-Light` (`UniGB-UCS2-H`) if no browser binary exists."""
    lines: list[str] = []
    for raw_ln in md_text.splitlines():
        s = strip_md_bold(raw_ln.strip())
        if not s:
            lines.append('')
            continue
        while len(s) > 42:
            lines.append(s[:42])
            s = s[42:]
        lines.append(s)

    lines_per_page = 38
    pages_lines = [lines[i:i + lines_per_page] for i in range(0, max(1, len(lines)), lines_per_page)]

    objs: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    font_desc_id = add_obj(
        b'<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light '
        b'/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 2 >> >>'
    )
    font_id = add_obj(
        f'<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H '
        f'/DescendantFonts [{font_desc_id} 0 R] >>'.encode('ascii')
    )

    page_ids: list[int] = []
    pages_root_placeholder_idx = len(objs)
    objs.append(b'')  # placeholder for Pages object
    pages_root_id = pages_root_placeholder_idx + 1

    for p_lines in pages_lines:
        cmds = [b'BT', b'/F1 11 Tf', b'50 790 Td', b'18 TL']
        for ln in p_lines:
            hex_utf16 = ln.encode('utf-16-be').hex().upper().encode('ascii')
            cmds.append(b'<' + hex_utf16 + b'> Tj T*')
        cmds.append(b'ET')
        stream_data = b'\n'.join(cmds)
        content_id = add_obj(
            f'<< /Length {len(stream_data)} >>\nstream\n'.encode('ascii') + stream_data + b'\nendstream'
        )
        pid = add_obj(
            f'<< /Type /Page /Parent {pages_root_id} 0 R /MediaBox [0 0 595 842] '
            f'/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>'.encode('ascii')
        )
        page_ids.append(pid)

    kids_str = ' '.join(f'{pid} 0 R' for pid in page_ids)
    objs[pages_root_placeholder_idx] = (
        f'<< /Type /Pages /Kids [{kids_str}] /Count {len(page_ids)} >>'.encode('ascii')
    )
    catalog_id = add_obj(f'<< /Type /Catalog /Pages {pages_root_id} 0 R >>'.encode('ascii'))

    buf = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = [0]
    for i, obj_bytes in enumerate(objs, start=1):
        offsets.append(len(buf))
        buf.extend(f'{i} 0 obj\n'.encode('ascii'))
        buf.extend(obj_bytes)
        buf.extend(b'\nendobj\n')

    xref_pos = len(buf)
    buf.extend(f'xref\n0 {len(objs) + 1}\n'.encode('ascii'))
    buf.extend(b'0000000000 65535 f \n')
    for off in offsets[1:]:
        buf.extend(f'{off:010d} 00000 n \n'.encode('ascii'))
    buf.extend(
        f'trailer\n<< /Size {len(objs) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii')
    )
    return bytes(buf)


def generate_medical_timeline_pdf_bytes(
    td: dict[str, Any],
    *,
    base_url: str = '',
) -> bytes:
    """Render `timeline_data` into a multi-page vector PDF matching the reference 4-page PDF design."""
    browser_bin, font_uri = _resolve_headless_browser_and_font()
    html_str = render_medical_timeline_pdf_html(td, base_url=base_url, font_css_uri=font_uri)

    if browser_bin:
        with tempfile.TemporaryDirectory(prefix='crm-med-pdf-') as tmpdir:
            tmp_p = Path(tmpdir)
            html_p = tmp_p / 'source.html'
            pdf_p = tmp_p / 'medical_timeline.pdf'
            html_p.write_text(html_str, encoding='utf-8')
            cmd = [
                browser_bin,
                '--headless',
                '--no-sandbox',
                '--disable-gpu',
                '--disable-dev-shm-usage',
                '--no-pdf-header-footer',
                f'--print-to-pdf={pdf_p}',
                html_p.as_uri(),
            ]
            try:
                subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
                if pdf_p.is_file():
                    data = pdf_p.read_bytes()
                    if data.startswith(b'%PDF-') and len(data) > 200:
                        return data
            except Exception:
                pass

    return _build_minimal_cjk_pdf_fallback(render_pdf_structured_markdown(td))
