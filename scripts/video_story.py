"""Use measured narration intervals to plan & enrich rich visual storyboards for Pixel and Lanshu.

Preserves 100% backwards compatibility with legacy `build_storyboard`, `prepare_storyboard`,
and `write_subtitles`, while enriching every beat with official-grade visual layout payloads
(compare, bars, number, formula, steps, receipt, warning, chalk, journey, dialogue, hero, summary).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import wave


MOTIFS = {
    'health': r'医疗险|重疾险|住院|看病|医院|医生|治疗|健康|疾病|手术|体检|生病|病史|药品|门诊|特药|癌症',
    'document': r'合同|条款|保单|凭证|清单|文件|资料|规则|说明|证明|材料|记录|告知|核保|免责',
    'money': r'预算|保费|花费|收入|赔付|赔款|金额|基金|费用|钱|付费|投资|消费|价格|免赔额|报销|退休|养老|存款',
    'shield': r'保障|责任|风险|意外|防护|保护|安全|保险|兜底|理赔',
    'clock': r'时间|等待期|到期|截止|期限|小时|分钟|年份|年内|个月|续期|年龄|终身',
    'people': r'同事|客户|用户|家人|孩子|父母|朋友|同学|学生|居民|观众|家长|老人|宝宝|老板',
    'home': r'家庭生活|房贷|居住|搬家|工作台|回家|卫生间|小区|社区|街道|房子|家里|开销',
    'map': r'路线|路径|下一步|流程|顺序|方向|选择|入口|出口|方案|策略|攻略|规划',
    'light': r'想法|发现|学习|理解|记住|注意|原理|解释|问题|重点',
}
# Quantitative metric units (money, age, percent, time, scale) vs small rhetorical quantifiers (条/次/件/种/步/项/个/份)
METRIC_UNIT = r'(?:个百分点|万元|亿元|千元|万块|千块|个月|小时|分钟|[%％万亿千元块岁年天倍])'
LARGE_COUNT_UNIT = r'(?:人|件|条|项|步|次|份|种|家)'
QUANTITY_UNIT = rf'(?:{METRIC_UNIT}|[人件条项步次])'
KINDS = {
    'compare': r'对比|比较|区别|差别|相比|两种|一个是|还是|不同|一边|而是|而非|不如',
    'steps': r'首先|第一|第二|第三|第四|第五|其次|再看|再对照|下一步|先.{1,12}[，、]?再|步骤|依次|流程|做[一二两三四五\d]+件事|[一二两三四五\d]+种结论|第[一二三四五六七八九十\d]+[步点条项种]',
    'warning': r'别忘|别误|一定要|注意|陷阱|误区|避免|不能|并不|不要|千万|风险|避坑|限制|免责|拒赔|警惕',
    'number': rf'(?:百分之[一二两三四五六七八九十百\d.]+|(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百千万亿]+)\s*{METRIC_UNIT}|(?:\d{{2,}}|[四五六七八九十百千万亿][零一二两三四五六七八九十百千万亿]*)\s*{LARGE_COUNT_UNIT})',
}
NUMBER_RE = re.compile(
    r'(\d+(?:[.,]\d+)?)\s*(个百分点|万元|亿元|千元|万块|千块|万|亿|元|块|%|％|倍|个月|天|月|年|岁|小时|分钟|次|项|条|步|件|人|份)'
)
CN_METRIC_RE = re.compile(
    r'(?:百分之([一二两三四五六七八九十百\d.]+)|([一二两三四五六七八九十百千万亿]+)\s*(个百分点|万元|亿元|千元|万块|千块|万|亿|元|块|倍|个月|天|年|岁|小时|分钟))'
)
RHETORICAL_QUANTIFIER_UNITS = {'次', '项', '条', '步', '件', '人', '份', '种', '个'}
RHETORICAL_ORDINAL_PREFIX_RE = re.compile(r'第\s*$')
FORMULA_RE = re.compile(r'等于|减去|加上|除以|乘以|公式|计算|缺口|占比|换算|取决于|本质上就是')
JOURNEY_RE = re.compile(r'从.+到|一步步|阶段|成长|过程|路径|规划|长远|未来|升级|闯关|突破|历程')
DIALOGUE_RE = re.compile(r'有人问|很多人问|客户问|经常被问|你可能会想|不少朋友|大家常问|为什么.+呢|真的吗')
STEP_INTRO_RE = re.compile(r'(?:做|看懂|记住|做好|分|以下|先看|给你|弄清楚)?[二两三四五六2-9](?:件事|种结论|种情况|个步骤|个重点|步|点|条|项)')
STEP_ORDINAL_RE = re.compile(r'第\s*([一二三四五六七八九十\d]+)\s*([步点条种项件个]?)')
CN_NUM_MAP = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}
FILLER_OPENERS = {'接下来', '那么', '其实', '另外', '今天', '但是', '不过', '所以', '因此', '同时', '而且'}
OUTRO_RE = re.compile(r'欢迎前来咨询|我是.{1,16}[，,]|^\s*我是.{1,16}[。！!]?\s*$')
PUNCTUATION = re.compile(r'[，。！？：；、,.!?:;\s]+')
CLAUSE_RE = re.compile(r'[^，。！？；：、,!?;:\n]+')
TARGET_SHOT_SECONDS = 7.5
MAX_SHOT_SECONDS = 13.5

VALID_MOTIFS = set(MOTIFS.keys())
VALID_KINDS = {'opening', 'compare', 'steps', 'warning', 'number', 'close', 'scene'}
VALID_LAYOUTS = {
    'hero', 'compare', 'bars', 'number', 'formula', 'steps',
    'receipt', 'warning', 'chalk', 'journey', 'dialogue', 'summary',
}
VALID_SCENE_BGS = {
    'city', 'study', 'chalk', 'classroom', 'stage', 'street',
    'live', 'hall', 'chasm', 'land', 'calendar',
}
STOPWORDS = {
    '我们', '你们', '他们', '这个', '那个', '就是', '因为', '所以',
    '如果', '其实', '非常', '可以', '已经', '一下', '一个', '什么',
}


def _clean_text(text: object) -> str:
    return re.sub(r'\s+', ' ', str(text or '')).strip()


def _extract_clauses(text: str) -> list[str]:
    return [c.strip() for c in CLAUSE_RE.findall(text) if len(c.strip()) >= 2]


def caption_intervals(captions, duration):
    if not math.isfinite(duration) or not 0 < duration <= 600:
        raise ValueError('配音时长无效')
    last_end = 0
    result = []
    for start, end, text in captions:
        if (not isinstance(text, str) or not text.strip()
                or not all(isinstance(time, (int, float)) and math.isfinite(time) for time in (start, end))
                or not 0 <= last_end <= start < end <= duration + .001):
            raise ValueError('配音字幕时间轴无效')
        end = min(end, duration)
        result.append((start, end, text.strip()))
        last_end = end
    if not result:
        raise ValueError('没有可用的配音字幕')
    return result


def normalize_disk_captions(rows, duration, fallback_text=''):
    """Repair minor cloud-TTS subtitle overlap or tail-duration rounding against actual WAV duration."""
    if not math.isfinite(duration) or not 0 < duration <= 600:
        return rows
    cleaned = []
    if isinstance(rows, list):
        for entry in rows:
            if not isinstance(entry, (list, tuple)) or len(entry) < 3:
                continue
            start, end, text = entry[0], entry[1], entry[2]
            if not isinstance(text, str) or not text.strip():
                continue
            if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (start, end)):
                continue
            s = max(0.0, float(start))
            e = min(float(duration), float(end))
            if e > s:
                cleaned.append((s, e, text.strip()))
    if not cleaned:
        text = _clean_text(fallback_text) or '讲解内容'
        return [[0.0, round(float(duration), 4), text]]
    cleaned.sort(key=lambda item: (item[0], item[1]))
    normalized = []
    last_end = 0.0
    for s, e, text in cleaned:
        if s < last_end:
            s = last_end
        if e <= s + 1e-4:
            continue
        s = round(s, 4)
        e = round(min(float(duration), e), 4)
        if e > s:
            normalized.append([s, e, text])
            last_end = e
    if not normalized:
        text = _clean_text(fallback_text) or cleaned[0][2]
        return [[0.0, round(float(duration), 4), text]]
    return normalized


def match_first(text, expressions):
    matches = []
    for name, pattern in expressions.items():
        if match := re.search(pattern, text):
            matches.append((match.start(), -len(match.group()), name, match))
    if matches:
        _, _, name, match = min(matches, key=lambda item: item[:2])
        return name, match.group(), match.start()
    return '', '', 0


def describe(text):
    motif, motif_cue, motif_offset = match_first(text, MOTIFS)
    kind, action_cue, action_offset = match_first(text, KINDS)
    phrases = [phrase for phrase in PUNCTUATION.split(text) if phrase]
    first = next(
        (phrase for phrase in phrases if len(phrase) > 2 and phrase not in FILLER_OPENERS),
        next((phrase for phrase in phrases if len(phrase) > 2), phrases[0] if phrases else text),
    )
    label = first[:18]
    if kind == 'number':
        cue, offset = action_cue, action_offset
    else:
        cue = motif_cue or action_cue or label
        offset = motif_offset if motif_cue else action_offset if action_cue else text.index(label)
    return kind or 'scene', motif or 'light', label, cue, offset


def _norm_match(text: str) -> str:
    return re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]+', '', str(text or '')).lower()


def _detect_step_ordinal(text: str) -> int | None:
    clean = _clean_text(text)
    m = STEP_ORDINAL_RE.search(clean)
    if m:
        tok = m.group(1)
        if tok.isdigit():
            return int(tok)
        return CN_NUM_MAP.get(tok)
    if re.match(r'^(?:首先|先看|先翻|先说|先查)', clean):
        return 1
    if re.match(r'^(?:其次|再看|再对照|第二步|第二)', clean):
        return 2
    if re.match(r'^(?:第三|接着|然后|再请)', clean):
        return 3
    if re.match(r'^(?:最后|第四|第五)', clean):
        return 4
    return None


def _is_enumerated_item_para(para: str) -> bool:
    """Detect short parallel enumerated item paragraphs like '标准体，按正常条件买...'."""
    clean = _clean_text(para)
    if not clean or len(clean) > 48:
        return False
    if _detect_step_ordinal(clean) is not None:
        return True
    # Pattern: 2-5 char term immediately followed by comma/colon explaining that item
    return bool(re.match(r'^[\u4e00-\u9fffA-Za-z0-9]{2,5}[，,:：]\s*[\u4e00-\u9fff]', clean))


def _split_paragraphs_with_groups(body: str) -> tuple[list[str], list[int]]:
    """Split body into non-empty paragraphs and assign logical section_group IDs.

    Consecutive short parallel enumerated paragraphs (e.g. 5 underwriting conclusions after
    '看懂五种结论') share a unified logical group so their visual style & pacing stay consistent.
    """
    paras = [p.strip() for p in re.split(r'\n\s*\n+|\n+', str(body or '')) if p.strip()]
    if not paras:
        return [], []
    groups: list[int] = []
    cur_gid = 0
    in_enum_series = False
    for idx, para in enumerate(paras):
        if idx == 0:
            groups.append(cur_gid)
            if STEP_INTRO_RE.search(para) and len(para) <= 36:
                in_enum_series = True
            continue
        is_outro = bool(OUTRO_RE.search(para)) and idx == len(paras) - 1
        if is_outro:
            cur_gid += 1
            in_enum_series = False
            groups.append(cur_gid)
            continue
        ord_cur = _detect_step_ordinal(para)
        ord_prev = _detect_step_ordinal(paras[idx - 1])
        if in_enum_series and _is_enumerated_item_para(para):
            groups.append(cur_gid)
            continue
        if ord_cur is not None and ord_prev is not None and ord_cur >= ord_prev:
            groups.append(cur_gid)
            in_enum_series = True
            continue
        if ord_cur is not None and ord_cur >= 2 and STEP_INTRO_RE.search(paras[idx - 1]):
            groups.append(cur_gid)
            in_enum_series = True
            continue
        cur_gid += 1
        groups.append(cur_gid)
        in_enum_series = bool(STEP_INTRO_RE.search(para)) and len(para) <= 42
    return paras, groups


def _map_rows_to_groups(rows: list[tuple[float, float, str]], body: str) -> list[int]:
    """Map each timed caption row sequentially back to its logical paragraph/step group index.

    Returns [] when the script is a single un-paragraphed block so sentence-level pacing takes over.
    """
    paras, para_groups = _split_paragraphs_with_groups(body)
    if len(paras) < 2:
        return []
    spans: list[tuple[int, int, int]] = []
    joined_parts: list[str] = []
    offset = 0
    for para, gid in zip(paras, para_groups):
        n = _norm_match(para)
        if not n:
            continue
        spans.append((offset, offset + len(n), gid))
        joined_parts.append(n)
        offset += len(n)
    joined = ''.join(joined_parts)
    if not joined:
        return []

    def gid_at(pos: int) -> int:
        for s, e, gid in spans:
            if s <= pos < e:
                return gid
        return spans[-1][2]

    cursor = 0
    result: list[int] = []
    total_len = len(joined)
    for idx, (_s, _e, text) in enumerate(rows):
        needle = _norm_match(text)
        found = -1
        if needle:
            search_end = min(total_len, cursor + 160)
            for probe in (needle[:12], needle[:6], needle[:4]):
                if len(probe) >= 3:
                    pos = joined.find(probe, cursor, search_end)
                    if pos >= 0:
                        found = pos
                        break
            if found < 0 and len(needle) >= 4:
                pos = joined.find(needle[:6], max(0, cursor - 20))
                if pos >= 0:
                    found = pos
        if found >= 0:
            result.append(gid_at(found))
            cursor = min(total_len, found + max(1, len(needle) // 2))
        else:
            est_pos = min(total_len - 1, int(idx * total_len / max(1, len(rows))))
            result.append(result[-1] if result else gid_at(est_pos))
    return result


def group_captions(rows, *, pace: str | None = None, body: str = ''):
    target_sec = 3.2 if pace == 'fast' else (10.0 if pace == 'slow' else TARGET_SHOT_SECONDS)
    max_sec = 5.4 if pace == 'fast' else (16.5 if pace == 'slow' else MAX_SHOT_SECONDS)
    min_para_sec = 1.6 if pace == 'fast' else (4.2 if pace == 'slow' else 3.2)
    row_groups = _map_rows_to_groups(rows, body) if body else []
    groups = []
    group = []
    group_gid = None
    last = len(rows) - 1
    for index, row in enumerate(rows):
        cur_gid = row_groups[index] if index < len(row_groups) else None
        is_outro_row = bool(OUTRO_RE.search(row[2])) and index >= max(1, last - 1)
        if group:
            elapsed = group[-1][1] - group[0][0]
            projected = row[1] - group[0][0]
            same_logical_group = (cur_gid is not None and group_gid is not None and cur_gid == group_gid)
            prev_text = ''.join(r[2] for r in group)
            is_step_cont = (
                (_detect_step_ordinal(row[2]) is not None and _detect_step_ordinal(row[2]) >= 2)
                or (STEP_INTRO_RE.search(prev_text) and len(group) < 5)
            )
            should_cut = False
            if is_outro_row and not OUTRO_RE.search(prev_text):
                should_cut = True
            elif (
                not same_logical_group
                and (STEP_INTRO_RE.search(row[2]) or _detect_step_ordinal(row[2]) == 1)
                and elapsed >= 1.5
            ):
                # Start a fresh cohesive beat when entering a new step/enumerated paragraph
                should_cut = True
            elif same_logical_group or (is_step_cont and not row_groups and pace != 'fast'):
                # Stay unified inside the same paragraph / step series until max_sec
                if projected > max_sec + (2.5 if is_step_cont else 0.0):
                    should_cut = True
            else:
                # Different logical paragraph or single-paragraph script: cut cleanly on steady rhythm
                if index == 1 and elapsed >= (1.0 if pace == 'fast' else 2.2):
                    should_cut = True
                elif projected > max_sec or elapsed >= target_sec:
                    should_cut = True
                elif elapsed >= min_para_sec and cur_gid is not None and group_gid is not None and cur_gid != group_gid:
                    should_cut = True
                elif not row_groups and elapsed >= min_para_sec:
                    current_kind, current_motif, *_ = describe(row[2])
                    previous_kind, previous_motif, *_ = describe(group[-1][2])
                    if (current_kind, current_motif) != (previous_kind, previous_motif) or index == last:
                        should_cut = True
            if should_cut:
                groups.append(group)
                group = []
                group_gid = None
        if not group:
            group_gid = cur_gid
        group.append(row)
    if group:
        groups.append(group)
    return groups


def cue_time(group, offset, cue):
    for start, end, caption in group:
        if offset < len(caption):
            return round(start + (end - start) * min(.97, (offset + len(cue) / 2) / len(caption)), 4)
        offset -= len(caption)
    return group[-1][0]


def _parse_cn_numeral(token: str) -> float | None:
    """Convert common spoken Chinese numerals (e.g. 十九, 六百, 五十, 两千, 一万三) to numeric values."""
    s = str(token or '').strip()
    if not s:
        return None
    try:
        return float(s.replace(',', ''))
    except ValueError:
        pass
    digits = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
    units = {'十': 10, '百': 100, '千': 1000, '万': 10000, '亿': 100000000}
    total = 0
    section = 0
    cur = 0
    for ch in s:
        if ch in digits:
            cur = digits[ch]
        elif ch in units:
            u = units[ch]
            if u >= 10000:
                section = (section + (cur or (1 if section == 0 else 0))) * u
                total += section
                section = 0
                cur = 0
            else:
                if cur == 0 and u == 10 and section == 0 and total == 0:
                    cur = 1
                section += cur * u
                cur = 0
        else:
            return None
    val = total + section + cur
    return float(val) if val > 0 else None


def _find_real_metrics(text: str) -> list[dict]:
    """Find genuine quantitative metrics (Arabic or Chinese numerals), filtering out rhetorical quantifiers like 一条/一次/两件事."""
    found: list[dict] = []
    occupied: list[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= os_ or s >= oe) for os_, oe in occupied)

    for m in NUMBER_RE.finditer(text):
        s, e = m.start(), m.end()
        unit = m.group(2)
        try:
            val = float(m.group(1).replace(',', ''))
        except ValueError:
            continue
        # Reject ordinals (第1条) and small rhetorical quantifiers (1条/2次/3步/1件)
        if RHETORICAL_ORDINAL_PREFIX_RE.search(text[max(0, s - 2):s]):
            continue
        if unit in RHETORICAL_QUANTIFIER_UNITS and val <= 5:
            continue
        if unit == '年' and val <= 1 and re.search(r'[这那每]$', text[max(0, s - 1):s]):
            continue
        num_val: int | float = int(val) if val.is_integer() else val
        occupied.append((s, e))
        found.append({
            'start': s,
            'end': e,
            'value': num_val,
            'unit': unit,
            'display': m.group(0).strip(),
        })

    for m in CN_METRIC_RE.finditer(text):
        s, e = m.start(), m.end()
        if _overlaps(s, e):
            continue
        if RHETORICAL_ORDINAL_PREFIX_RE.search(text[max(0, s - 2):s]):
            continue
        if m.group(1):
            val = _parse_cn_numeral(m.group(1))
            unit = '%'
        else:
            raw_tok, unit = m.group(2), m.group(3)
            val = _parse_cn_numeral(raw_tok)
            # Ignore generic time/rhetorical phrases like 一年/一天/一岁/一个月 when preceded by 每/这/那/有/过
            if val is not None and val <= 1 and unit in ('年', '天', '个月') and re.search(r'[这那每过]$', text[max(0, s - 1):s]):
                continue
        if val is None or val <= 0:
            continue
        num_val = int(val) if float(val).is_integer() else round(val, 2)
        occupied.append((s, e))
        disp = f'{num_val}{unit}'
        found.append({
            'start': s,
            'end': e,
            'value': num_val,
            'unit': unit,
            'display': disp,
        })

    found.sort(key=lambda item: item['start'])
    return found


def _pick_keywords(text: str, cue: str, *, limit: int = 3) -> list[str]:
    found: list[str] = []
    if cue and cue in text and len(cue) >= 2:
        found.append(cue)
    for item in _find_real_metrics(text):
        raw_tok = text[item['start']:item['end']].strip()
        if raw_tok and raw_tok not in found:
            found.append(raw_tok)
    for pattern in MOTIFS.values():
        for m in re.finditer(pattern, text):
            tok = m.group(0).strip()
            if len(tok) >= 2 and tok not in STOPWORDS and tok not in found:
                found.append(tok)
                if len(found) >= limit:
                    return found[:limit]
    return found[:limit]


def _pick_layout(text: str, kind: str, index: int, total: int, prev_layout: str) -> str:
    if kind == 'opening':
        return 'hero'
    if kind == 'close':
        return 'summary'
    if FORMULA_RE.search(text) and prev_layout != 'formula':
        return 'formula'
    real_nums = _find_real_metrics(text)
    if len(real_nums) >= 2:
        return 'bars'
    if kind == 'number' and real_nums:
        return 'number'
    if kind == 'warning':
        return 'warning'
    if kind == 'compare':
        return 'dialogue' if (DIALOGUE_RE.search(text) and prev_layout == 'compare') else 'compare'
    if kind == 'steps':
        if JOURNEY_RE.search(text) and prev_layout not in ('steps', 'journey') and not STEP_ORDINAL_RE.search(text):
            return 'journey'
        # Keep steps layout consistent across consecutive step beats instead of abruptly flipping to receipt
        return 'steps'
    if DIALOGUE_RE.search(text) and prev_layout != 'dialogue':
        return 'dialogue'
    if JOURNEY_RE.search(text) and prev_layout != 'journey':
        return 'journey'
    rotation = ('chalk', 'compare', 'steps', 'receipt', 'bars', 'journey')
    for offset in range(len(rotation)):
        cand = rotation[(index + offset) % len(rotation)]
        if cand != prev_layout:
            return cand
    return 'chalk'


def _extract_compare(text: str, label: str) -> dict:
    clauses = _extract_clauses(text)
    # Handle leading "相比A，B..." structure so A goes on LEFT (mistake) and B goes on RIGHT (solution)!
    lead_m = re.match(r'^\s*(?:相比之下|相比|对比|与其|比起)\s*([^，。！？；：]+)[，。！？；：]+(.+)$', text)
    if lead_m:
        left_body = lead_m.group(1).strip()[:22]
        right_clauses = _extract_clauses(lead_m.group(2))
        right_body = (right_clauses[0] if right_clauses else label)[:22]
        verdict = (right_clauses[1] if len(right_clauses) > 1 else right_body)[:14]
    else:
        pivot = re.search(r'(?:对比|比较|相比|而是|而非|还是|不如|但是|不过|反过来|和(?=.{2,}))', text)
        if pivot and pivot.start() >= 3:
            left_clauses = _extract_clauses(text[:pivot.start()])
            right_clauses = _extract_clauses(text[pivot.end():])
            left_body = (left_clauses[-1] if left_clauses else '常规认知')[:22]
            right_body = (right_clauses[0] if right_clauses else label)[:22]
        else:
            left_body = (clauses[0] if clauses else '常见做法')[:22]
            right_body = (clauses[1] if len(clauses) > 1 else '核心关键点')[:22]
        verdict = (clauses[-1] if len(clauses) >= 3 else label)[:14]
    # Prevent duplicate left/right copy in VS cards
    if left_body == right_body or (len(left_body) >= 6 and (left_body[:6] == right_body[:6])):
        if len(clauses) >= 2:
            left_body = clauses[0][:22]
            right_body = clauses[-1][:22]
        else:
            right_body = '按条款与实际核对'
    return {
        'left_title': '常见误区',
        'left_body': left_body,
        'right_title': '正确做法',
        'right_body': right_body,
        'verdict': verdict,
    }


def _extract_steps(text: str, label: str, *, start_num: int = 1, group_rows: list | None = None) -> list[dict]:
    """Extract crisp multi-step entries with true ordinal numbers and optional audio-synced timestamps."""
    # Prefer timed sentence/caption items when available so each step aligns to its spoken second!
    raw_items: list[tuple[str, float | None]] = []
    if group_rows and len(group_rows) >= 2:
        # Merge continuation sentences that belong to the same named enumerated item (e.g. "标准体，...。糖尿病相关费用...")
        has_named_items = sum(
            1 for _rs, _re, rtxt in group_rows
            if re.match(r'^[\u4e00-\u9fffA-Za-z0-9]{2,5}[，,:：]\s*[\u4e00-\u9fff]', _clean_text(rtxt))
        ) >= 2
        merged: list[tuple[str, float]] = []
        for rs, _re, rtxt in group_rows:
            ct = _clean_text(rtxt)
            if not ct:
                continue
            is_named = bool(re.match(r'^[\u4e00-\u9fffA-Za-z0-9]{2,5}[，,:：]\s*[\u4e00-\u9fff]', ct))
            is_ord = _detect_step_ordinal(ct) is not None
            if (
                merged
                and has_named_items
                and not is_named
                and not is_ord
                and not STEP_INTRO_RE.search(merged[-1][0])
            ):
                # Continuation explanation of the previous named item — keep its crisp primary clause
                continue
            if merged and len(merged[-1][0]) < 8 and not is_ord and not _is_enumerated_item_para(ct):
                merged[-1] = (merged[-1][0] + '，' + ct, merged[-1][1])
            else:
                merged.append((ct, round(float(rs), 3)))
        # Drop leading intro-only line if >= 2 real action items follow
        if len(merged) >= 3 and STEP_INTRO_RE.search(merged[0][0]) and _detect_step_ordinal(merged[0][0]) is None:
            merged = merged[1:]
        raw_items = [(t, at) for t, at in merged]
    else:
        parts = [p.strip('，。！？；：、 ') for p in re.split(r'[。！？；;\n]+', text) if len(p.strip()) >= 2]
        if len(parts) <= 1:
            parts = [p.strip('，。！？；：、 ') for p in re.split(r'[，。！？；;\n]+', text) if len(p.strip()) >= 2]
        if len(parts) >= 3 and STEP_INTRO_RE.search(parts[0]) and _detect_step_ordinal(parts[0]) is None:
            parts = parts[1:]
        raw_items = [(p, None) for p in parts]

    out: list[dict] = []
    next_num = start_num
    for idx, (part, at_sec) in enumerate(raw_items[:5]):
        detected_ord = _detect_step_ordinal(part)
        if detected_ord is not None and detected_ord >= next_num:
            step_num = detected_ord
        else:
            step_num = next_num
        next_num = step_num + 1

        # Check for "术语，说明" pattern (e.g. "标准体，按正常条件买")
        m_term = re.match(r'^([\u4e00-\u9fffA-Za-z0-9]{2,5})[，,:：]\s*(.+)$', part)
        if m_term and _detect_step_ordinal(m_term.group(1)) is None and len(m_term.group(2).strip()) >= 3:
            st_title = m_term.group(1).strip()[:6]
            st_detail = m_term.group(2).strip('，。！？；：、 ')[:24]
        else:
            st_title = f'第{step_num}步'
            st_detail = re.sub(
                r'^(?:第\s*[一二三四五六七八九十\d]+\s*[步点条项种件个]?|首先|其次|先|再|然后|接着|最后)[：:、，\s]*',
                '',
                part,
            ).strip('，。！？；：、 ') or part
            st_detail = st_detail[:24]
        entry: dict = {'num': step_num, 'title': st_title, 'detail': st_detail}
        if at_sec is not None:
            entry['at'] = at_sec
        out.append(entry)
    if not out:
        out.append({'num': start_num, 'title': f'第{start_num}步', 'detail': label[:24]})
    return out


def _extract_metric(text: str, cue: str, label: str) -> dict:
    metrics = _find_real_metrics(text)
    if metrics:
        first = metrics[0]
        return {
            'value': first['value'],
            'prefix': '',
            'unit': first['unit'],
            'display': first['display'],
            'caption': label[:18],
        }
    return {'value': 0, 'prefix': '', 'unit': '', 'display': label[:10] or cue[:10], 'caption': label[:18]}


def _clean_bar_label(prefix: str, unit: str, idx: int) -> str:
    """Extract a crisp 2-6 char label immediately preceding a numeric metric."""
    seg = re.split(r'[，。！？；：、,.!?;:\s]+', prefix)[-1].strip()
    seg = re.sub(r'^(?:很多人|结果|但是|不过|其实|还有|另外|而且|甚至|以后|之后|只看|只要|直接|更要|大概|大约|最高|最低|保费|价格|涨到|交到|要交|需要)+', '', seg)
    seg = re.sub(r'(?:只要|直接涨到|直接|涨到|更要|要交|交到|最多|最高|最少|大概|大约|大约是|约为|达到|是|要)$', '', seg).strip()
    if not seg or len(seg) < 2:
        # Look one phrase earlier if stripped completely (e.g. "五十岁以后更要[1300元]")
        parts = [p.strip() for p in re.split(r'[，。！？；：、]+', prefix) if p.strip()]
        if parts:
            tail = re.sub(r'^(?:很多人|结果|但是|不过|其实|只看)', '', parts[-1])
            tail = re.sub(r'(?:直接涨到|更要|要交|涨到|只要|大概|最高)$', '', tail).strip()
            seg = tail[-6:] if tail else f'指标{idx + 1}'
        else:
            seg = f'指标{idx + 1}'
    return seg[:6]


def _extract_bars(text: str, label: str) -> list[dict]:
    metrics = _find_real_metrics(text)
    # Prefer same-family monetary metrics when >=2 monetary values exist so age (50岁) doesn't pollute a RMB bar chart!
    money_units = {'元', '块', '万元', '亿元', '千元', '万块', '千块', '万', '亿'}
    money_metrics = [m for m in metrics if m['unit'] in money_units]
    chosen = money_metrics if len(money_metrics) >= 2 else metrics
    rows: list[dict] = []
    if len(chosen) >= 2:
        vals = [max(1.0, float(m['value'])) for m in chosen[:4]]
        mx = max(vals) or 100.0
        for idx, (m, v) in enumerate(zip(chosen[:4], vals)):
            row_label = _clean_bar_label(text[max(0, m['start'] - 16):m['start']], m['unit'], idx)
            rows.append({
                'label': row_label,
                'value': round(v, 2),
                'max': round(mx * 1.15, 2),
                'value_text': m['display'],
                'tone': 'accent' if v == mx else ('ok' if idx == 1 else 'default'),
            })
        return rows
    clauses = _extract_clauses(text)
    labels = [c[:9] for c in clauses[:3]] or [label[:9], '基础项', '核心项']
    scores = [42, 74, 96]
    for idx, lbl in enumerate(labels):
        rows.append({
            'label': lbl,
            'value': scores[idx % len(scores)],
            'max': 100,
            'value_text': f'{scores[idx % len(scores)]}%',
            'tone': 'accent' if idx == len(labels) - 1 else 'default',
        })
    return rows


def _extract_formula(text: str, label: str) -> list[dict]:
    clauses = _extract_clauses(text)
    if len(clauses) >= 3:
        return [
            {'text': clauses[0][:9], 'role': 'term', 'sub': '前提'},
            {'text': '+', 'role': 'op', 'sub': ''},
            {'text': clauses[1][:9], 'role': 'term', 'sub': '条件'},
            {'text': '=', 'role': 'op', 'sub': ''},
            {'text': clauses[2][:10], 'role': 'res', 'sub': '结论'},
        ]
    if len(clauses) == 2:
        return [
            {'text': clauses[0][:10], 'role': 'term', 'sub': '原因'},
            {'text': '→', 'role': 'op', 'sub': ''},
            {'text': clauses[1][:10], 'role': 'res', 'sub': '结果'},
        ]
    return [
        {'text': label[:9], 'role': 'term', 'sub': '核心'},
        {'text': '→', 'role': 'op', 'sub': ''},
        {'text': '精准判断', 'role': 'res', 'sub': '落地'},
    ]


def _default_scene_bg(layout: str, index: int) -> str:
    return {
        'hero': 'city',
        'compare': 'stage',
        'bars': 'classroom',
        'number': 'hall',
        'formula': 'chalk',
        'steps': 'study',
        'receipt': 'study',
        'warning': 'chasm',
        'chalk': 'chalk',
        'journey': 'land',
        'dialogue': 'street',
        'summary': 'hall',
    }.get(layout, ('city', 'study', 'chalk', 'street', 'classroom', 'hall')[index % 6])


def _enrich_beat(beat: dict, index: int, total: int, title: str, prev_layout: str = '') -> dict:
    """Attach rich official-grade visual metadata while preserving exact legacy fields."""
    text = str(beat.get('text') or beat.get('summary') or title)
    clean_text = _clean_text(text)
    start = float(beat.get('start', 0.0))
    end = max(start + 0.05, float(beat.get('end', start + 2.0)))

    desc_kind, desc_motif, desc_label, desc_cue, _ = describe(clean_text or title)
    kind = str(beat.get('kind') or '').strip().lower()
    if kind not in VALID_KINDS:
        kind = desc_kind
    motif = str(beat.get('motif') or '').strip().lower()
    if motif not in VALID_MOTIFS:
        motif = desc_motif
    layout = str(beat.get('layout') or '').strip().lower()
    if layout not in VALID_LAYOUTS:
        layout = _pick_layout(clean_text, kind, index, total, prev_layout)

    label = _clean_text(beat.get('label') or beat.get('headline') or desc_label)[:18]
    headline = _clean_text(beat.get('headline') or label)[:18]
    cue = _clean_text(beat.get('cue') or desc_cue)
    if not cue or (cue not in text and desc_cue in text):
        cue = desc_cue
    cue = cue[:16]

    cue_at = beat.get('cue_at')
    if not isinstance(cue_at, (int, float)) or not math.isfinite(cue_at) or not (start <= cue_at < end):
        pos = text.find(cue) if cue else -1
        frac = min(0.85, max(0.15, (pos + len(cue) / 2) / max(1, len(text)))) if pos >= 0 else 0.35
        cue_at = round(start + (end - start) * frac, 4)

    keywords: list[str] = []
    if isinstance(beat.get('keywords'), list):
        for kw in beat['keywords']:
            c_kw = _clean_text(kw)[:12]
            if c_kw and c_kw in text and c_kw not in keywords:
                keywords.append(c_kw)
    if not keywords:
        keywords = _pick_keywords(clean_text, cue, limit=3)

    clauses = _extract_clauses(clean_text)
    subline = _clean_text(beat.get('subline') or (clauses[1] if len(clauses) > 1 else clauses[0] if clauses else title))[:28]
    stamp = _clean_text(beat.get('stamp') or '')[:8] or {
        'warning': '避坑提醒',
        'compare': '核心对比',
        'bars': '数据拆解',
        'number': '关键数字',
        'formula': '核心公式',
        'receipt': '核对清单',
        'summary': '重点结论',
        'journey': '通关路径',
    }.get(layout, '')
    scene_bg = str(beat.get('scene_bg') or '').strip().lower()
    if scene_bg not in VALID_SCENE_BGS:
        scene_bg = _default_scene_bg(layout, index)

    out = {
        **beat,
        'start': start,
        'end': end,
        'text': text,
        'summary': _clean_text(beat.get('summary') or clean_text)[:60],
        'label': label,
        'headline': headline,
        'subline': subline,
        'cue': cue,
        'cue_at': cue_at,
        'keywords': keywords[:3],
        'kind': kind,
        'layout': layout,
        'motif': motif,
        'stamp': stamp,
        'scene_bg': scene_bg,
    }

    if layout == 'compare':
        raw_cmp = beat.get('compare') if isinstance(beat.get('compare'), dict) else {}
        fb = _extract_compare(clean_text, label)
        out['compare'] = {
            'left_title': _clean_text(raw_cmp.get('left_title') or fb['left_title'])[:12],
            'left_body': _clean_text(raw_cmp.get('left_body') or fb['left_body'])[:26],
            'right_title': _clean_text(raw_cmp.get('right_title') or fb['right_title'])[:12],
            'right_body': _clean_text(raw_cmp.get('right_body') or fb['right_body'])[:26],
            'verdict': _clean_text(raw_cmp.get('verdict') or fb['verdict'])[:16],
        }
        out['points'] = [out['compare']['left_body'], out['compare']['right_body']]
    elif layout == 'bars':
        raw_bars = beat.get('bars') if isinstance(beat.get('bars'), list) else []
        cleaned_bars: list[dict] = []
        for item in raw_bars[:4]:
            if not isinstance(item, dict) or not _clean_text(item.get('label')):
                continue
            try:
                val = max(0.1, float(item.get('value', 50)))
            except (TypeError, ValueError):
                val = 50.0
            try:
                mx = max(val, float(item.get('max', max(100.0, val))))
            except (TypeError, ValueError):
                mx = max(100.0, val)
            tone = str(item.get('tone') or 'default')
            if tone not in ('default', 'accent', 'warn', 'ok'):
                tone = 'default'
            cleaned_bars.append({
                'label': _clean_text(item.get('label'))[:12],
                'value': round(val, 2),
                'max': round(mx, 2),
                'value_text': _clean_text(item.get('value_text') or str(int(val) if val.is_integer() else val))[:12],
                'tone': tone,
            })
        out['bars'] = cleaned_bars if len(cleaned_bars) >= 2 else _extract_bars(clean_text, label)
    elif layout == 'number':
        raw_m = beat.get('metric') if isinstance(beat.get('metric'), dict) else {}
        fb = _extract_metric(clean_text, cue, label)
        try:
            val = float(raw_m.get('value', fb['value']))
            if val.is_integer():
                val = int(val)
        except (TypeError, ValueError):
            val = fb['value']
        unit = _clean_text(raw_m.get('unit') if 'unit' in raw_m else fb['unit'])[:8]
        prefix = _clean_text(raw_m.get('prefix') or '')[:4]
        out['metric'] = {
            'value': val,
            'prefix': prefix,
            'unit': unit,
            'display': _clean_text(raw_m.get('display') or fb['display'] or f'{prefix}{val}{unit}')[:14],
            'caption': _clean_text(raw_m.get('caption') or fb['caption'])[:20],
        }
    elif layout == 'formula':
        raw_parts = []
        if isinstance(beat.get('formula'), dict) and isinstance(beat['formula'].get('parts'), list):
            raw_parts = beat['formula']['parts']
        elif isinstance(beat.get('formula'), list):
            raw_parts = beat['formula']
        parts_clean: list[dict] = []
        for item in raw_parts[:7]:
            if isinstance(item, dict) and _clean_text(item.get('text')):
                role = str(item.get('role') or 'term')
                if role not in ('term', 'op', 'res'):
                    role = 'op' if _clean_text(item.get('text')) in ('+', '-', '×', '÷', '=', '≈', '→', '⇒') else 'term'
                parts_clean.append({
                    'text': _clean_text(item.get('text'))[:12],
                    'role': role,
                    'sub': _clean_text(item.get('sub') or '')[:10],
                })
        out['formula'] = {'parts': parts_clean if len(parts_clean) >= 2 else _extract_formula(clean_text, label)}
    elif layout in ('steps', 'receipt'):
        raw_steps = beat.get('steps') if isinstance(beat.get('steps'), list) else []
        cleaned_steps: list[dict] = []
        for idx_s, item in enumerate(raw_steps[:5], 1):
            if isinstance(item, dict):
                detail = _clean_text(item.get('detail') or item.get('text') or item.get('title'))[:24]
                if detail:
                    entry = {
                        'num': int(item.get('num') or idx_s),
                        'title': _clean_text(item.get('title') or f'第{idx_s}步')[:10],
                        'detail': detail,
                    }
                    if isinstance(item.get('at'), (int, float)) and math.isfinite(item['at']):
                        entry['at'] = round(float(item['at']), 3)
                    cleaned_steps.append(entry)
            elif isinstance(item, str) and _clean_text(item):
                cleaned_steps.append({'num': idx_s, 'title': f'第{idx_s}步', 'detail': _clean_text(item)[:24]})
        if not cleaned_steps:
            cleaned_steps = _extract_steps(clean_text, label, group_rows=beat.get('_rows'))
        out['steps'] = cleaned_steps
        out['points'] = [item['detail'] for item in cleaned_steps]
        if layout == 'receipt':
            raw_rc = beat.get('receipt') if isinstance(beat.get('receipt'), dict) else {}
            rows_clean: list[dict] = []
            for r in (raw_rc.get('rows') or [])[:4] if isinstance(raw_rc.get('rows'), list) else []:
                if isinstance(r, dict) and _clean_text(r.get('k')):
                    rows_clean.append({'k': _clean_text(r.get('k'))[:12], 'v': _clean_text(r.get('v') or '必看')[:12]})
            if not rows_clean:
                rows_clean = [{'k': item['detail'][:12], 'v': item['title'][:8]} for item in cleaned_steps[:3]]
            out['receipt'] = {
                'header': _clean_text(raw_rc.get('header') or headline or '核对清单')[:14],
                'rows': rows_clean,
                'total': _clean_text(raw_rc.get('total') or cue or '逐项核对')[:14],
            }
    elif layout == 'warning':
        out['callout'] = _clean_text(beat.get('callout') or subline or clean_text)[:30]
    elif layout == 'chalk':
        raw_flow = beat.get('flow') if isinstance(beat.get('flow'), list) else []
        flow = [_clean_text(x)[:14] for x in raw_flow[:4] if _clean_text(x)]
        if len(flow) < 2:
            flow = [c[:14] for c in clauses[:3]] or [headline[:14], cue[:14]]
        out['flow'] = flow
    elif layout == 'journey':
        raw_lm = beat.get('landmarks') if isinstance(beat.get('landmarks'), list) else []
        landmarks = [_clean_text(x)[:10] for x in raw_lm[:4] if _clean_text(x)]
        if len(landmarks) < 2:
            landmarks = [c[:10] for c in clauses[:3]] or ['起点', headline[:10], '达成']
        out['landmarks'] = landmarks
        out['level_up'] = bool(beat.get('level_up', True))
    elif layout == 'dialogue':
        raw_dlg = beat.get('dialogue') if isinstance(beat.get('dialogue'), list) else []
        dlg: list[dict] = []
        for item in raw_dlg[:2]:
            if isinstance(item, dict) and _clean_text(item.get('text')):
                sp = 'client' if str(item.get('speaker') or '').lower() in ('client', 'user', 'guest', 'left') else 'host'
                dlg.append({'speaker': sp, 'text': _clean_text(item.get('text'))[:20]})
        if len(dlg) < 2:
            dlg = [
                {'speaker': 'client', 'text': (clauses[0] if clauses else headline)[:18]},
                {'speaker': 'host', 'text': (clauses[1] if len(clauses) > 1 else subline or label)[:18]},
            ]
        out['dialogue'] = dlg
    elif layout == 'summary':
        raw_tk = beat.get('takeaways') if isinstance(beat.get('takeaways'), list) else []
        takeaways = [_clean_text(x)[:20] for x in raw_tk[:3] if _clean_text(x)]
        if not takeaways:
            takeaways = [c[:20] for c in clauses[:3]] or [headline[:20]]
        out['takeaways'] = takeaways
        out['points'] = takeaways

    out.pop('_rows', None)
    return out


def _unify_paragraph_and_step_groups(beats: list[dict], title: str, body: str = '') -> list[dict]:
    """Enforce unified visual style, rhythm, and continuous step progression within the same paragraph or step series.

    Prevents:
    - Showing only Step 1 and then abruptly switching to compare/receipt/chalk for Step 2/3.
    - Changing visual template/background/rhythm mid-paragraph.
    """
    if len(beats) <= 1:
        return beats

    # Assign logical paragraph/step group IDs when missing (e.g. LLM-directed storyboards)
    if body:
        pseudo_rows = [(float(b['start']), float(b['end']), str(b.get('text') or b.get('headline') or '')) for b in beats]
        mapped = _map_rows_to_groups(pseudo_rows, body)
        for b, gid in zip(beats, mapped):
            if 'section_group' not in b:
                b['section_group'] = gid

    total = len(beats)
    # Pass 1: Detect contiguous step chains (explicit ordinal progressions or same-group step series)
    idx = 0
    while idx < total:
        b = beats[idx]
        if idx in (0, total - 1) and b.get('layout') in ('hero', 'summary'):
            idx += 1
            continue
        b_text = str(b.get('text') or '')
        b_ord = _detect_step_ordinal(b_text)
        starts_steps = (
            b.get('layout') == 'steps'
            or b_ord == 1
            or bool(STEP_INTRO_RE.search(b_text))
        )
        if not starts_steps:
            idx += 1
            continue

        chain = [idx]
        anchor_gid = b.get('section_group')
        last_ord = b_ord or 1
        j = idx + 1
        while j < total - 1:
            nb = beats[j]
            nb_text = str(nb.get('text') or '')
            nb_ord = _detect_step_ordinal(nb_text)
            same_gid = (anchor_gid is not None and nb.get('section_group') == anchor_gid)
            continues_ord = (nb_ord is not None and nb_ord >= max(2, last_ord))
            continues_enum = (
                same_gid
                and (_is_enumerated_item_para(nb_text) or nb.get('layout') in ('steps', 'receipt', 'chalk', 'compare'))
            )
            if same_gid or continues_ord or continues_enum:
                chain.append(j)
                if nb_ord is not None:
                    last_ord = nb_ord
                j += 1
            else:
                break

        if len(chain) >= 2:
            # Unify the entire multi-beat step chain into consistent `steps` layout + same scene_bg
            # with progressive cumulative steps so Step 1 -> Step 2 -> Step 3... stay visually unified!
            lead_bg = beats[chain[0]].get('scene_bg') or 'study'
            lead_headline = beats[chain[0]].get('headline') or title
            cumulative: list[dict] = []
            running_num = 1
            for c_pos, bi in enumerate(chain):
                cur = dict(beats[bi])
                cur_steps = cur.get('steps') if (cur.get('layout') == 'steps' and isinstance(cur.get('steps'), list) and cur['steps']) else None
                if not cur_steps:
                    cur_steps = _extract_steps(str(cur.get('text') or ''), str(cur.get('headline') or lead_headline), start_num=running_num)
                new_entries: list[dict] = []
                for st in cur_steps:
                    det = _clean_text(st.get('detail') or st.get('title') or '')[:24]
                    if not det:
                        continue
                    if any(prev['detail'] == det for prev in cumulative):
                        continue
                    s_num = int(st.get('num') or running_num)
                    if s_num < running_num:
                        s_num = running_num
                    running_num = s_num + 1
                    s_title = _clean_text(st.get('title') or f'第{s_num}步')[:10]
                    if re.match(r'^第\d+步$', s_title):
                        s_title = f'第{s_num}步'
                    entry = {'num': s_num, 'title': s_title, 'detail': det}
                    if isinstance(st.get('at'), (int, float)):
                        entry['at'] = float(st['at'])
                    else:
                        entry['at'] = round(float(cur['start']) + 0.12 + len(new_entries) * 0.22, 3)
                    new_entries.append(entry)
                # Prior steps in the chain are already visible at beat start; new steps animate in cleanly
                carried = [{**prev, 'at': float(cur['start'])} for prev in cumulative]
                cumulative.extend(new_entries)
                visible = (carried + new_entries)[-4:]
                first_new_idx = max(0, len(visible) - max(1, len(new_entries)))
                for stale_key in ('compare', 'bars', 'metric', 'formula', 'receipt', 'callout', 'flow', 'landmarks', 'dialogue', 'takeaways'):
                    cur.pop(stale_key, None)
                cur['layout'] = 'steps'
                cur['kind'] = 'steps'
                cur['scene_bg'] = lead_bg
                cur['steps'] = visible
                cur['active_step_start'] = first_new_idx
                cur['step_chain_size'] = len(chain)
                cur['step_chain_pos'] = c_pos
                cur['points'] = [item['detail'] for item in visible]
                if STEP_INTRO_RE.search(str(beats[chain[0]].get('text') or '')) and c_pos > 0:
                    cur['headline'] = lead_headline
                beats[bi] = cur
            idx = chain[-1] + 1
            continue
        idx += 1

    # Pass 2: For any non-step consecutive beats sharing the exact same paragraph `section_group`,
    # unify their layout & scene_bg so style and rhythm never jerk mid-paragraph!
    for i in range(1, total - 1):
        prev = beats[i - 1]
        cur = beats[i]
        if prev.get('layout') in ('hero', 'summary') or cur.get('layout') in ('hero', 'summary'):
            continue
        if prev.get('section_group') is not None and prev.get('section_group') == cur.get('section_group'):
            target_layout = prev['layout']
            cur['scene_bg'] = prev.get('scene_bg') or cur.get('scene_bg') or 'study'
            if cur.get('layout') != target_layout:
                rebuilt = dict(cur)
                for stale_key in ('compare', 'bars', 'metric', 'formula', 'steps', 'receipt',
                                  'callout', 'flow', 'landmarks', 'dialogue', 'takeaways'):
                    rebuilt.pop(stale_key, None)
                rebuilt['layout'] = target_layout
                rebuilt['scene_bg'] = cur['scene_bg']
                beats[i] = _enrich_beat(rebuilt, i, total, title, prev['layout'])

    return beats


def _options_from_prompt(prompt: str) -> dict:
    if not (prompt or '').strip():
        return {}
    try:
        from .video_schemes import render_options
    except ImportError:
        from video_schemes import render_options  # type: ignore
    return render_options(prompt)


def apply_director_directives(storyboard: dict, prompt: str, title: str = '') -> dict:
    """Deterministically enforce parsed user director directives onto storyboard beats."""
    options = _options_from_prompt(prompt)
    if not options or not isinstance(storyboard, dict) or not storyboard.get('beats'):
        return storyboard
    beats = list(storyboard['beats'])
    total = len(beats)
    story_title = title or str(storyboard.get('title') or '')
    applied: dict = {}

    # 1) Explicit per-segment layout overrides (e.g. "第二段用柱状图对比保费")
    seg_layouts = options.get('segment_layouts') or {}
    if isinstance(seg_layouts, dict) and seg_layouts:
        enforced_segs: dict[str, str] = {}
        for raw_idx, wanted_layout in seg_layouts.items():
            if wanted_layout not in VALID_LAYOUTS:
                continue
            target_pos = (total - 1) if raw_idx == -1 else (raw_idx - 1)
            if not (0 <= target_pos < total):
                continue
            existing = dict(beats[target_pos])
            if existing.get('layout') != wanted_layout:
                # Rebuild layout-specific structured payload so renderer actually renders this layout
                for stale_key in ('compare', 'bars', 'metric', 'formula', 'steps', 'receipt',
                                  'callout', 'flow', 'landmarks', 'dialogue', 'takeaways'):
                    existing.pop(stale_key, None)
                existing['layout'] = wanted_layout
                existing['stamp'] = ''
                beats[target_pos] = _enrich_beat(
                    existing, target_pos, total, story_title,
                    beats[target_pos - 1]['layout'] if target_pos > 0 else '',
                )
            enforced_segs[str(raw_idx)] = wanted_layout
        if enforced_segs:
            applied['segment_layouts'] = enforced_segs

    # 2) Global preferred layouts (e.g. "多用柱状图和对比") applied to non-locked middle beats
    preferred = [ly for ly in (options.get('preferred_layouts') or []) if ly in VALID_LAYOUTS]
    if preferred and total >= 2:
        locked = {((total - 1) if idx == -1 else (idx - 1)) for idx in seg_layouts}
        mid_indices = [i for i in range(1, total - 1 if total > 2 else total) if i not in locked]
        pref_applied: list[str] = []
        for slot_i, b_idx in enumerate(mid_indices):
            wanted = preferred[slot_i % len(preferred)]
            if beats[b_idx].get('layout') != wanted:
                existing = dict(beats[b_idx])
                for stale_key in ('compare', 'bars', 'metric', 'formula', 'steps', 'receipt',
                                  'callout', 'flow', 'landmarks', 'dialogue', 'takeaways'):
                    existing.pop(stale_key, None)
                existing['layout'] = wanted
                existing['stamp'] = ''
                beats[b_idx] = _enrich_beat(
                    existing, b_idx, total, story_title,
                    beats[b_idx - 1]['layout'] if b_idx > 0 else '',
                )
            pref_applied.append(wanted)
        if pref_applied:
            applied['preferred_layouts'] = preferred

    # 3) Emphasis terms (e.g. "重点突出等待期和免赔额") prioritized into keywords & cue
    emph_terms = list(options.get('emphasis_terms') or [])
    if emph_terms:
        matched_terms: list[str] = []
        for idx, b in enumerate(beats):
            b_text = str(b.get('text') or '')
            hits = [term for term in emph_terms if term and term in b_text]
            if hits:
                merged_kw = list(dict.fromkeys([*hits, *(b.get('keywords') or [])]))[:3]
                new_b = {**b, 'keywords': merged_kw, 'cue': hits[0][:16]}
                pos = b_text.find(hits[0])
                if pos >= 0:
                    span = max(0.05, float(b['end']) - float(b['start']))
                    frac = min(0.85, max(0.15, (pos + len(hits[0]) / 2) / max(1, len(b_text))))
                    new_b['cue_at'] = round(float(b['start']) + span * frac, 4)
                beats[idx] = new_b
                matched_terms.extend(hits)
        applied['emphasis_terms'] = emph_terms
        if matched_terms:
            applied['emphasis_matched'] = list(dict.fromkeys(matched_terms))

    for flag in ('pace', 'tone', 'music', 'large_captions', 'cover', 'aspect_ratio'):
        if flag in options:
            applied[flag] = options[flag]

    out = {**storyboard, 'beats': beats}
    if applied:
        out['applied_directives'] = applied
    return out


def build_storyboard(title, body, captions, duration, *, prompt: str = ''):
    if not isinstance(body, str) or not body.strip():
        raise ValueError('稿件没有可用于分镜的内容')
    options = _options_from_prompt(prompt)
    rows = caption_intervals(captions, duration)
    groups = group_captions(rows, pace=options.get('pace'), body=body)
    row_groups = _map_rows_to_groups(rows, body)
    row_to_gid = {id(r): gid for r, gid in zip(rows, row_groups)}
    beats = []
    prev_layout = ''
    total = len(groups)
    for index, group in enumerate(groups):
        start = group[0][0] if index else 0
        end = groups[index + 1][0][0] if index + 1 < len(groups) else duration
        text = ''.join(row[2] for row in group)
        kind, motif, label, cue, offset = describe(text)
        if total > 1:
            if index == 0:
                kind = 'opening'
            elif index == total - 1:
                kind = 'close'
        gid = row_to_gid.get(id(group[0]))
        base = {
            'start': start, 'end': end, 'text': text, 'label': label, 'cue': cue,
            'cue_at': cue_time(group, offset, cue), 'kind': kind, 'motif': motif,
            '_rows': group,
            **({'section_group': gid} if gid is not None else {}),
        }
        enriched = _enrich_beat(base, index, total, title, prev_layout)
        beats.append(enriched)
        prev_layout = enriched['layout']
    beats = _unify_paragraph_and_step_groups(beats, title, body)

    chapter_count = min(5, max(1, math.ceil(len(beats) / 2)))
    chapters = []
    for c_idx in range(chapter_count):
        b_idx = min(len(beats) - 1, round(c_idx * (len(beats) - 1) / max(1, chapter_count - 1))) if chapter_count > 1 else 0
        chapters.append({'n': c_idx + 1, 'title': beats[b_idx]['headline'][:14], 'start': beats[b_idx]['start']})
    recap_points = [
        {'title': b['headline'][:12], 'text': (b['subline'] or b['text'])[:32]}
        for b in beats[:4]
    ]
    storyboard = {
        'title': title,
        'duration': duration,
        'source': 'rule_storyboard',
        'beats': beats,
        'chapters': chapters,
        'recap_points': recap_points,
    }
    return apply_director_directives(storyboard, prompt, title=title) if prompt else storyboard


def plan_storyboard(title: str, body: str, captions: list, *, prompt: str = '') -> dict:
    duration = max((float(row[1]) for row in captions), default=3.0) if captions else 3.0
    return build_storyboard(
        title, body or title or '讲解内容', captions or [[0.0, duration, title or '讲解内容']], duration,
        prompt=prompt,
    )


def enrich_storyboard(
    raw_storyboard: dict | None,
    title: str,
    body: str,
    captions: list,
    *,
    duration: float | None = None,
    prompt: str = '',
) -> dict:
    """Normalize LLM-directed storyboard into exact validated structure matching real audio duration."""
    captions_max = max((float(row[1]) for row in captions), default=3.0) if captions else 3.0
    if isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 0:
        effective_duration = float(duration)
    else:
        effective_duration = captions_max
    raw_beats = list((raw_storyboard or {}).get('beats') or [])
    if not raw_beats:
        return build_storyboard(
            title,
            body or title or '讲解内容',
            captions or [[0.0, effective_duration, title or '讲解内容']],
            effective_duration,
            prompt=prompt,
        )

    enriched: list[dict] = []
    prev_layout = ''
    total = len(raw_beats)
    for idx, beat in enumerate(raw_beats):
        if not isinstance(beat, dict):
            continue
        item = _enrich_beat(beat, idx, total, title, prev_layout)
        enriched.append(item)
        prev_layout = item['layout']
    if not enriched:
        return build_storyboard(
            title,
            body or title or '讲解内容',
            captions or [[0.0, effective_duration, title or '讲解内容']],
            effective_duration,
            prompt=prompt,
        )

    enriched.sort(key=lambda b: b['start'])
    enriched[0]['start'] = 0.0
    for idx in range(len(enriched) - 1):
        # Keep interior beat boundaries safely within [0, effective_duration)
        if enriched[idx + 1]['start'] >= effective_duration - 0.05:
            enriched[idx + 1]['start'] = round(max(enriched[idx]['start'] + 0.05, effective_duration - 0.05 * (len(enriched) - 1 - idx)), 3)
        if enriched[idx + 1]['start'] <= enriched[idx]['start']:
            enriched[idx + 1]['start'] = round(min(effective_duration, enriched[idx]['start'] + 0.05), 3)
        enriched[idx]['end'] = enriched[idx + 1]['start']
    enriched[-1]['end'] = round(effective_duration, 3)
    for item in enriched:
        cue_at = item.get('cue_at')
        if not isinstance(cue_at, (int, float)) or not math.isfinite(cue_at):
            item['cue_at'] = item['start']
        else:
            item['cue_at'] = round(max(item['start'], min(max(item['start'], item['end'] - 0.01), float(cue_at))), 3)
    enriched = _unify_paragraph_and_step_groups(enriched, title, body)

    chapters = []
    for idx_c, ch in enumerate(((raw_storyboard or {}).get('chapters') or [])[:5], 1):
        if isinstance(ch, dict) and _clean_text(ch.get('title')):
            chapters.append({
                'n': idx_c,
                'title': _clean_text(ch.get('title'))[:16],
                'start': round(max(0.0, min(effective_duration, float(ch.get('start', 0.0)))), 3),
            })
    recap_points = []
    for pt in ((raw_storyboard or {}).get('recap_points') or [])[:4]:
        if isinstance(pt, dict) and _clean_text(pt.get('title') or pt.get('text')):
            recap_points.append({
                'title': _clean_text(pt.get('title') or pt.get('text'))[:12],
                'text': _clean_text(pt.get('text') or pt.get('title'))[:32],
            })
        elif isinstance(pt, str) and _clean_text(pt):
            recap_points.append({'title': _clean_text(pt)[:12], 'text': _clean_text(pt)[:32]})
    if not recap_points:
        recap_points = [{'title': b['headline'][:12], 'text': (b['subline'] or b['text'])[:32]} for b in enriched[:4]]

    storyboard = {
        'title': title,
        'duration': round(effective_duration, 3),
        'source': str((raw_storyboard or {}).get('source') or 'ai_storyboard'),
        'beats': enriched,
        'chapters': chapters,
        'recap_points': recap_points,
    }
    return apply_director_directives(storyboard, prompt, title=title) if prompt else storyboard


def srt_time(seconds):
    seconds, millis = divmod(round(seconds * 1000), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02},{millis:03}'


def prepare_storyboard(directory: Path, payload: dict):
    wav_path = directory / 'narration.wav'
    with wave.open(str(wav_path), 'rb') as audio:
        duration = audio.getnframes() / audio.getframerate()
    captions_path = directory / 'captions.json'
    raw_rows = json.loads(captions_path.read_text(encoding='utf-8'))
    try:
        caption_intervals(raw_rows, duration)
        rows = raw_rows
    except ValueError:
        rows = normalize_disk_captions(raw_rows, duration, fallback_text=payload.get('body') or payload.get('title') or '')
        captions_path.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')
    prompt = str(payload.get('prompt') or '')
    existing_path = directory / 'storyboard.json'
    storyboard = None
    if existing_path.is_file():
        try:
            existing = json.loads(existing_path.read_text(encoding='utf-8'))
            if isinstance(existing, dict) and str(existing.get('source', '')).startswith('ai_') and existing.get('beats'):
                storyboard = enrich_storyboard(
                    existing, payload['title'], payload['body'], rows, duration=duration, prompt=prompt,
                )
        except (OSError, ValueError):
            storyboard = None
    if storyboard is None:
        storyboard = build_storyboard(payload['title'], payload['body'], rows, duration, prompt=prompt)
    existing_path.write_text(json.dumps(storyboard, ensure_ascii=False), encoding='utf-8')
    write_subtitles(directory, duration, rows)
    return storyboard


def write_subtitles(directory: Path, duration: float, rows=None):
    if rows is None:
        rows = json.loads((directory / 'captions.json').read_text(encoding='utf-8'))
    clipped = [(start, min(end, duration), text) for start, end, text in rows if start < duration]
    subtitles = '\n'.join(
        f'{index}\n{srt_time(start)} --> {srt_time(end)}\n{text}\n'
        for index, (start, end, text) in enumerate(clipped, 1)
    )
    (directory / 'captions.srt').write_text(subtitles, encoding='utf-8')
