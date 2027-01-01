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
    'warning': r'别忘|别误|别急|别再|别重复|别盲目|别直接|切记|小心|谨防|一定要|注意|陷阱|误区|避免|不能|并不|不要|千万|风险|避坑|限制|免责|拒赔|警惕',
    'number': rf'(?:百分之[一二两三四五六七八九十百\d.]+|(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百千万亿]+)\s*{METRIC_UNIT}|(?:\d{{2,}}|[四五六七八九十百千万亿][零一二两三四五六七八九十百千万亿]*)\s*{LARGE_COUNT_UNIT})',
}
NUMBER_RE = re.compile(
    r'(\d+(?:[.,]\d+)?)\s*(个百分点|万元|亿元|千元|万块|千块|万|亿|元|块|%|％|倍|个月|天|月|年|岁|小时|分钟|次|项|条|步|件|人|份)'
)
CN_METRIC_RE = re.compile(
    r'(?:百分之([一二两三四五六七八九十百\d.]+)|([一二两三四五六七八九十百千万亿]+)\s*(个百分点|万元|亿元|千元|万块|千块|万|亿|元|块|倍|个月|天|年|岁|小时|分钟))'
)
CN_APPROX_METRIC_RE = re.compile(
    r'(一两|两三|三四|四五|五六|六七|七八|八九)(十|百|千|万)?\s*(万元|亿元|千元|万块|千块|万|亿|元|块|倍|年|岁|个月)'
)
_CN_APPROX_MID: dict[str, float] = {
    '一两': 1.5, '两三': 2.5, '三四': 3.5, '四五': 4.5,
    '五六': 5.5, '六七': 6.5, '七八': 7.5, '八九': 8.5,
}
_CN_APPROX_SCALE: dict[str, float] = {'十': 10.0, '百': 100.0, '千': 1000.0, '万': 10000.0}
_RATE_PERIOD_FOLLOW_RE = re.compile(r'^\s*(?:是|只要|只需|仅需|才|不过|要交|交|花|赔|领|给|约|大概|大约|左右|多)')
RHETORICAL_QUANTIFIER_UNITS = {'次', '项', '条', '步', '件', '人', '份', '种', '个'}
RHETORICAL_ORDINAL_PREFIX_RE = re.compile(r'第\s*$')
FORMULA_RE = re.compile(r'等于|减去|加上|除以|乘以|公式|计算|缺口|占比|换算|取决于|本质上就是')
JOURNEY_RE = re.compile(r'从.+到|一步步|阶段|成长|过程|路径|规划|长远|未来|升级|闯关|突破|历程')
DIALOGUE_RE = re.compile(r'有人问|很多人问|客户问|经常被问|你可能会想|不少朋友|大家常问|为什么.+呢|真的吗')
STEP_INTRO_RE = re.compile(r'(?:做|看懂|记住|做好|分|以下|先看|给你|弄清楚|付款前有|主要有)?[二两三四五六七八九2-9](?:件事|种结论|种情况|个步骤|个重点|道门|笔|层|款|步|点|条|项)')
STEP_ORDINAL_RE = re.compile(r'第\s*([一二三四五六七八九十\d]+)\s*([步点条种项件个笔层款]?)')
EXPLICIT_STEP_START_RE = re.compile(
    r'^(?:第\s*([一二三四五六七八九十\d]+)\s*([步点条种项件个笔层款]?)|步骤\s*([一二三四五六七八九十\d]+))'
)
CN_NUM_MAP = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}
NUM_TO_CN_MAP = {1: '一', 2: '二', 3: '三', 4: '四', 5: '五', 6: '六', 7: '七', 8: '八', 9: '九', 10: '十'}
FILLER_OPENERS = {'接下来', '那么', '其实', '另外', '今天', '但是', '不过', '所以', '因此', '同时', '而且'}
_NON_TERM_PREFIX_RE = re.compile(
    r'^(?:如果|如果能|如果是|如果有|要是|假如|倘若|但是|可是|不过|然而|所以|因此|因为|既然|'
    r'然后|接着|接下来|另外|此外|同时|而且|并且|或者|还是|其实|事实上|比如|例如|譬如|'
    r'这时候|这时|此时|到了|等到|付完|买完|看完|查完|填完|'
    r'不要|别急|先别|千万|一定|必须|应该|可以|不能|没有|是不是|能不能|有没有|怎么|为什么|'
    r'这一|这个|那个|这些|那些|这样|那样|这里|那里|最后|首先|其次|第一|第二|第三|第四|第五|就从|按页面|先通过|再确认|再核对|先查|别再)'
)
_DANGLING_TAIL_RE = re.compile(
    r'(?:是不是|能不能|有没有|对应的|对应|如果能|如果是|如果有|如果|要是|先别急着|别急着|通过参保地的|'
    r'的|和|与|及|在|把|被|对|从|向|给|让|先|再|就|都|还|也|而|并|或|且|却|但|只|正|着|要)+$'
)
_TRUNCATED_TAIL_RE = re.compile(
    r'(?:是不是|能不能|有没有|对应的|对应|如果能|如果是|如果有|如果|要是|先别急着|别急着|通过参保地的|'
    r'的|了|和|与|及|在|把|被|对|从|向|给|让|先|再|就|都|还|也|而|并|或|且|却|但|只|正|着|要|输|看|选|查)+$'
)
_ROW_PUNCT_END_RE = re.compile(r'[，。！？；：、,!?;:]$')
OUTRO_RE = re.compile(r'欢迎前来咨询|我是.{1,16}[，,]|^\s*我是.{1,16}[。！!]?\s*$')
PUNCTUATION = re.compile(r'[，。！？：；、,.!?:;\s]+')
CLAUSE_RE = re.compile(r'[^，。！？；：、,!?;:\n]+')
TARGET_SHOT_SECONDS = 7.5
MAX_SHOT_SECONDS = 13.5

VALID_MOTIFS = set(MOTIFS.keys())
VALID_KINDS = {'opening', 'compare', 'steps', 'warning', 'number', 'close', 'scene'}
VALID_LAYOUTS = {
    'hero', 'compare', 'bars', 'number', 'formula', 'steps',
    'receipt', 'warning', 'chalk', 'journey', 'dialogue', 'summary', 'object_scene',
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


def _join_rows_readable(rows: list | None) -> str:
    """Join timed caption rows with natural comma pauses when Whisper rows omit trailing punctuation."""
    if not rows:
        return ''
    parts: list[str] = []
    for row in rows:
        txt = _clean_text(row[2] if isinstance(row, (list, tuple)) and len(row) >= 3 else row)
        if not txt:
            continue
        if parts and not _ROW_PUNCT_END_RE.search(parts[-1]) and not re.match(r'^[，。！？；：、,!?;:]', txt):
            parts.append('，')
        parts.append(txt)
    return ''.join(parts)


def _strip_dangling_tail(text: str, *, truncated: bool = False) -> str:
    s = _clean_text(text).strip('，。！？；：、,!?;:· ')
    if len(s) <= 3:
        return s
    pat = _TRUNCATED_TAIL_RE if truncated else _DANGLING_TAIL_RE
    trimmed = pat.sub('', s).strip('，。！？；：、,!?;:· ')
    return trimmed if len(trimmed) >= 2 else s


def _clean_phrase_limit(text: str, max_len: int = 16, *, prefer_second_if_filler: bool = True) -> str:
    """Extract a complete semantic headline/subline within max_len without slicing mid-phrase."""
    raw = _clean_text(text)
    if not raw:
        return ''
    clauses = [c.strip('，。！？；：、,!?;: ') for c in CLAUSE_RE.findall(raw) if len(c.strip()) >= 2]
    if not clauses:
        return _strip_dangling_tail(raw[:max_len], truncated=(len(raw) > max_len))
    picked_idx = 0
    if prefer_second_if_filler:
        for i, c in enumerate(clauses):
            if c not in FILLER_OPENERS and len(c) >= 3:
                picked_idx = i
                break
    head = clauses[picked_idx]
    # Merge short ordinal/intro lead (e.g. "第一步" + "走对门" -> "第一步·走对门")
    if (
        picked_idx + 1 < len(clauses)
        and len(head) <= 5
        and (_detect_explicit_step_ordinal(head) is not None or len(head) <= 4)
        and len(head) + 1 + len(clauses[picked_idx + 1]) <= max_len
    ):
        sep = '·' if _detect_explicit_step_ordinal(head) is not None else '，'
        head = f'{head}{sep}{clauses[picked_idx + 1]}'
    if len(head) <= max_len:
        return _strip_dangling_tail(head, truncated=False)
    # Try cutting before an internal connective inside a long unpunctuated clause
    m_inner = re.search(r'(?:先通过|如果|要是|但是|不过|却|可你|然后|接着|再确认|再核对|就是|也就是|付款前)', head[4:])
    if m_inner and 4 <= 4 + m_inner.start() <= max_len:
        cand = _strip_dangling_tail(head[:4 + m_inner.start()], truncated=True)
        if len(cand) >= 4:
            return cand
    return _strip_dangling_tail(head[:max_len], truncated=True)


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


def describe(text, *, readable_text: str | None = None):
    motif, motif_cue, motif_offset = match_first(text, MOTIFS)
    kind, action_cue, action_offset = match_first(text, KINDS)
    source_for_label = readable_text if readable_text else text
    label = _clean_phrase_limit(source_for_label, 16)
    if not label:
        phrases = [phrase for phrase in PUNCTUATION.split(source_for_label) if phrase]
        first = next(
            (phrase for phrase in phrases if len(phrase) > 2 and phrase not in FILLER_OPENERS),
            next((phrase for phrase in phrases if len(phrase) > 2), phrases[0] if phrases else text),
        )
        label = _strip_dangling_tail(first[:16])
    if kind == 'number':
        cue, offset = action_cue, action_offset
    else:
        cue = motif_cue or action_cue or label
        if motif_cue:
            offset = motif_offset
        elif action_cue:
            offset = action_offset
        else:
            offset = text.find(label)
            if offset < 0:
                offset = 0
    return kind or 'scene', motif or 'light', label, cue, offset


def _norm_match(text: str) -> str:
    return re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]+', '', str(text or '')).lower()


def _detect_explicit_step_ordinal(text: str) -> int | None:
    """Detect ONLY genuine explicit step ordinals (第一步/第2点/步骤三/首先/其次), NOT sub-clause adverbs like 先查/再确认."""
    clean = _clean_text(text)
    if not clean:
        return None
    m_start = EXPLICIT_STEP_START_RE.match(clean)
    if m_start:
        tok = m_start.group(1) or m_start.group(3)
        if tok:
            return int(tok) if tok.isdigit() else CN_NUM_MAP.get(tok)
    m = STEP_ORDINAL_RE.search(clean)
    if m:
        # Ignore phrases like "第一次", "第一年", "第一天" that are not step enumerations
        unit = m.group(2)
        if not unit and re.match(r'^第\s*[一二三四五六七八九十\d]+\s*[次年天月岁笔份家套]', clean[m.start():]):
            return None
        tok = m.group(1)
        if tok.isdigit():
            return int(tok)
        return CN_NUM_MAP.get(tok)
    if re.match(r'^首先[，,:：、\s]', clean):
        return 1
    if re.match(r'^其次[，,:：、\s]', clean):
        return 2
    return None


def _detect_step_ordinal(text: str) -> int | None:
    explicit = _detect_explicit_step_ordinal(text)
    if explicit is not None:
        return explicit
    clean = _clean_text(text)
    if re.match(r'^(?:首先|先看|先翻|先说|先查)', clean):
        return 1
    if re.match(r'^(?:其次|再看|再对照)', clean):
        return 2
    return None


def _is_valid_term_badge(term: str) -> bool:
    t = _clean_text(term)
    if not (2 <= len(t) <= 5):
        return False
    if _detect_explicit_step_ordinal(t) is not None:
        return False
    if _NON_TERM_PREFIX_RE.match(t):
        return False
    if re.search(r'[的了是能要会吗呢吧啊着过]$', t):
        return False
    return True


def _is_enumerated_item_para(para: str) -> bool:
    """Detect short parallel enumerated item paragraphs like '标准体，按正常条件买...'."""
    clean = _clean_text(para)
    if not clean or len(clean) > 56:
        return False
    if _detect_explicit_step_ordinal(clean) is not None:
        return True
    m = re.match(r'^([\u4e00-\u9fffA-Za-z0-9]{2,5})[，,:：]\s*[\u4e00-\u9fff]', clean)
    return bool(m and _is_valid_term_badge(m.group(1)))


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


def group_captions(rows, *, pace: str | None = None, body: str = '', pixel_v5: bool = False):
    if pixel_v5:
        target_sec = 3.2 if pace == 'fast' else (7.0 if pace == 'slow' else 4.8)
        max_sec = 5.0 if pace == 'fast' else (9.5 if pace == 'slow' else 7.6)
        min_para_sec = 1.6 if pace == 'fast' else (3.4 if pace == 'slow' else 2.2)
    else:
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
            row_explicit_ord = _detect_explicit_step_ordinal(row[2])
            prev_explicit_ords = [o for r in group if (o := _detect_explicit_step_ordinal(r[2])) is not None]
            is_new_explicit_step = (
                row_explicit_ord is not None
                and (not prev_explicit_ords or row_explicit_ord > max(prev_explicit_ords))
            )
            is_step_cont = (
                (row_explicit_ord is not None and row_explicit_ord >= 2)
                or (STEP_INTRO_RE.search(prev_text) and len(group) < 5)
            )
            should_cut = False
            if is_outro_row and not OUTRO_RE.search(prev_text):
                should_cut = True
            elif is_new_explicit_step and elapsed >= (1.8 if pixel_v5 else 2.2):
                # Cut cleanly right at explicit step boundaries (第一步/第一笔 -> 第二步/第二笔 ...)
                if pixel_v5 or not prev_explicit_ords or elapsed >= 3.2 or projected > 9.5:
                    should_cut = True
            elif (
                not same_logical_group
                and (STEP_INTRO_RE.search(row[2]) or row_explicit_ord == 1)
                and elapsed >= 1.5
            ):
                # Start a fresh cohesive beat when entering a new step/enumerated paragraph
                should_cut = True
            elif (
                not same_logical_group
                and prev_explicit_ords
                and row_explicit_ord is None
                and elapsed >= 2.5
                and cur_gid is not None
                and group_gid is not None
            ):
                # Cut cleanly when exiting an explicit step series into a new non-step paragraph (e.g. closing warning)
                should_cut = True
            elif pixel_v5 and (projected > max_sec or (elapsed >= target_sec and len(group) >= 1)):
                # Jaycen v5 hard pacing guardrail: keep average shot <= 6s and NEVER drag a static beat > 8s!
                should_cut = True
            elif same_logical_group or (is_step_cont and not row_groups and pace != 'fast'):
                # Stay unified inside the same paragraph / step series until max_sec;
                # if the very next row starts a NEW explicit step or NEW paragraph, keep this final 1-2s tail row
                # attached to the current step instead of stranding an orphan fragment onto the next paragraph!
                next_starts_new_step = (
                    index + 1 < len(rows)
                    and _detect_explicit_step_ordinal(rows[index + 1][2]) is not None
                )
                next_changes_para = (
                    index + 1 < len(rows)
                    and index + 1 < len(row_groups)
                    and cur_gid is not None
                    and row_groups[index + 1] != cur_gid
                )
                step_slack = 0.0 if pixel_v5 else (
                    3.0 if (is_step_cont or next_changes_para or (prev_explicit_ords and next_starts_new_step)) else 0.0
                )
                if projected > max_sec + step_slack:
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
        if unit in ('年', '天', '个月') and val <= 1 and (
            re.search(r'[这那每过]$', text[max(0, s - 1):s])
            or _RATE_PERIOD_FOLLOW_RE.search(text[e:e + 6])
        ):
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

    # Match Chinese approximate ranges like 两三百元 / 三四千块 / 一两万 BEFORE single CN_METRIC_RE
    for m in CN_APPROX_METRIC_RE.finditer(text):
        s, e = m.start(), m.end()
        if _overlaps(s, e):
            continue
        pair_tok, scale_tok, unit = m.group(1), m.group(2), m.group(3)
        base = _CN_APPROX_MID.get(pair_tok, 2.5)
        scale = _CN_APPROX_SCALE.get(scale_tok or '', 1.0)
        val = base * scale
        num_val = int(val) if float(val).is_integer() else round(val, 1)
        occupied.append((s, e))
        found.append({
            'start': s,
            'end': e,
            'value': num_val,
            'unit': unit,
            'display': m.group(0).strip(),
            'approx': True,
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
            # Ignore generic time/rate qualifiers like 一年是两三百元 / 一个月只要十九块 / 每年 / 这一天
            if val is not None and val <= 1 and unit in ('年', '天', '个月') and (
                re.search(r'[这那每过]$', text[max(0, s - 1):s])
                or _RATE_PERIOD_FOLLOW_RE.search(text[e:e + 6])
            ):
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
        # Only use `steps` when explicit ordinals or genuine step structure exists;
        # avoid turning closing warning/caution sentences ("付完看结果，先查记录，别重复付") into numbered steps!
        if _detect_explicit_step_ordinal(text) is not None or STEP_INTRO_RE.search(text):
            return 'steps'
        if re.search(KINDS['warning'], text):
            return 'warning'
        return 'steps'
    if DIALOGUE_RE.search(text) and prev_layout != 'dialogue':
        return 'dialogue'
    if JOURNEY_RE.search(text) and prev_layout != 'journey':
        return 'journey'
    # Never fabricate fake bar charts or fake step lists on beats that lack real numbers / steps
    rotation = ('chalk', 'compare', 'receipt', 'journey')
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


def _summarize_step_detail(pieces: list[str], *, max_len: int = 22) -> str:
    """Build a crisp, complete step action sentence from one or more caption clauses (zero dangling tails)."""
    cleaned: list[str] = []
    for p in pieces:
        for sub in CLAUSE_RE.findall(_clean_text(p)):
            s = sub.strip('，。！？；：、,!?;: ')
            if len(s) >= 2:
                cleaned.append(s)
    if not cleaned:
        return ''
    # Merge short leading conditional/setup fragments (e.g. "如果能" + "再确认从哪个入口进去")
    merged: list[str] = []
    for seg in cleaned:
        if merged and (
            len(merged[-1]) <= 4
            or _NON_TERM_PREFIX_RE.match(merged[-1]) and len(merged[-1]) <= 8
            or re.search(r'(?:是不是|能不能|有没有|的|如果|要是)$', merged[-1])
        ):
            merged[-1] = merged[-1] + ('，' if len(merged[-1]) >= 4 and not re.search(r'(?:是不是|能不能|有没有|的)$', merged[-1]) else '') + seg
        else:
            merged.append(seg)
    # Strip redundant leading adverbs from the first merged item
    first = re.sub(r'^(?:先通过|先查|先看|先|再|然后|接着|就从|打开确认过的入口[，,]?)', lambda m: m.group(0) if len(merged[0]) <= 8 else ('通过' if m.group(0) == '先通过' else ''), merged[0]).strip('，, ')
    if not first:
        first = merged[0]
    if len(first) <= max_len:
        # If first is concise and second is a substantive non-conditional clause that fits cleanly, append second
        if (
            len(merged) >= 2
            and len(first) <= 8
            and not re.match(r'^(?:如果|要是|假如|也就是|比如)', merged[1])
            and len(first) + 1 + len(merged[1]) <= max_len
        ):
            cand = f'{first}，{merged[1]}'
            return _strip_dangling_tail(cand)
        return _strip_dangling_tail(first)
    return _clean_phrase_limit(first, max_len, prefer_second_if_filler=False)


def _split_row_on_explicit_ordinals(text: str) -> list[str]:
    """Split a single text chunk if it contains multiple explicit step ordinals (e.g. '第一步A，第二步B')."""
    parts = [p.strip('，。！？；：、 ') for p in re.split(r'(?=第\s*[一二三四五六七八九十\d]+\s*[步点条种项件个])', _clean_text(text)) if p.strip('，。！？；：、 ')]
    return parts if len(parts) >= 2 else [_clean_text(text)]


def _extract_steps(text: str, label: str, *, start_num: int = 1, group_rows: list | None = None) -> list[dict]:
    """Extract genuine multi-step entries grouped by true spoken ordinals or named items.

    CRITICAL: Never explodes continuation sub-clauses of Step 1 into fake Steps 2/3/4/5,
    and never turns conjunctions/conditionals (like '如果能') into step badge titles.
    """
    raw_seq: list[tuple[str, float | None]] = []
    if group_rows:
        for rs, _re, rtxt in group_rows:
            ct = _clean_text(rtxt)
            if not ct:
                continue
            for seg in _split_row_on_explicit_ordinals(ct):
                raw_seq.append((seg, round(float(rs), 3)))
    else:
        # Preserve sentence boundaries; split on explicit ordinals first if present
        ord_chunks = _split_row_on_explicit_ordinals(text)
        if len(ord_chunks) >= 2:
            raw_seq = [(c, None) for c in ord_chunks]
        else:
            parts = [p.strip('，。！？；：、 ') for p in re.split(r'[。！？；;\n]+', text) if len(p.strip()) >= 2]
            if len(parts) <= 1:
                parts = [p.strip('，。！？；：、 ') for p in re.split(r'[，。！？；;\n]+', text) if len(p.strip()) >= 2]
            raw_seq = [(p, None) for p in parts]

    # Path 1: Explicit ordinals present (第一步 / 第二步 / 第三步 / 第1点 / 首先 / 其次)
    explicit_hits = [(idx, _detect_explicit_step_ordinal(t)) for idx, (t, _at) in enumerate(raw_seq)]
    explicit_ords = [(idx, o) for idx, o in explicit_hits if o is not None]
    if explicit_ords:
        buckets: list[tuple[int, float | None, list[str]]] = []
        for idx, (seg, at_sec) in enumerate(raw_seq):
            ord_val = explicit_hits[idx][1]
            if ord_val is not None:
                if buckets and buckets[-1][0] == ord_val:
                    buckets[-1][2].append(seg)
                else:
                    buckets.append((ord_val, at_sec, [seg]))
            elif buckets:
                # Continuation clause belongs to the CURRENT spoken step — NEVER fabricate a new step!
                buckets[-1][2].append(seg)
            # Leading intro lines before the first explicit ordinal are intentionally omitted from steps
        out: list[dict] = []
        for ord_val, at_sec, clauses in buckets[:5]:
            first_raw = clauses[0]
            first_stripped = re.sub(
                r'^(?:第\s*[一二三四五六七八九十\d]+\s*[步点条种项件个]?|步骤\s*[一二三四五六七八九十\d]+|首先|其次)[：:、，\s]*',
                '',
                first_raw,
            ).strip('，。！？；：、 ')
            first_parts = [p.strip('，。！？；：、 ') for p in CLAUSE_RE.findall(first_stripped) if p.strip('，。！？；：、 ')]
            rest_clauses = clauses[1:]
            st_title = f'第{ord_val}步'
            detail_pieces: list[str] = []
            if first_parts:
                lead = first_parts[0]
                tail_first = first_parts[1:]
                # Short crisp action label (e.g. "走对门", "找对入口", "认对人", "看清钱") becomes the badge title!
                if 2 <= len(lead) <= 5 and not _NON_TERM_PREFIX_RE.match(lead) and not re.search(r'[的了是能吗呢]$', lead):
                    st_title = lead
                    detail_pieces = [*tail_first, *rest_clauses]
                    if not detail_pieces:
                        detail_pieces = [lead]
                else:
                    # Extract short 4-char badge from action phrase if long, or keep 第X步
                    detail_pieces = [first_stripped, *rest_clauses]
            else:
                detail_pieces = list(rest_clauses)
            st_detail = _summarize_step_detail(detail_pieces, max_len=22) or _strip_dangling_tail(first_stripped[:22]) or _strip_dangling_tail(label[:22])
            entry: dict = {'num': ord_val, 'title': st_title[:6], 'detail': st_detail, '_explicit_ord': True}
            if at_sec is not None:
                entry['at'] = at_sec
            out.append(entry)
        if out:
            return out

    # Path 2: Named parallel enumerated items (e.g. "标准体，按正常条件买 / 除外承保，...")
    named_indices = []
    for idx, (seg, _at) in enumerate(raw_seq):
        m_term = re.match(r'^([\u4e00-\u9fffA-Za-z0-9]{2,5})[，,:：]\s*(.+)$', seg)
        if m_term and _is_valid_term_badge(m_term.group(1)) and len(m_term.group(2).strip()) >= 3:
            named_indices.append(idx)
    if len(named_indices) >= 2:
        named_buckets: list[tuple[str, float | None, list[str]]] = []
        named_set = set(named_indices)
        for idx, (seg, at_sec) in enumerate(raw_seq):
            if idx in named_set:
                m_term = re.match(r'^([\u4e00-\u9fffA-Za-z0-9]{2,5})[，,:：]\s*(.+)$', seg)
                if m_term:
                    named_buckets.append((m_term.group(1).strip()[:6], at_sec, [m_term.group(2).strip()]))
            elif named_buckets:
                named_buckets[-1][2].append(seg)
        out = []
        for idx_b, (term, at_sec, pieces) in enumerate(named_buckets[:5]):
            s_num = start_num + idx_b
            entry = {
                'num': s_num,
                'title': term,
                'detail': _summarize_step_detail(pieces, max_len=22) or term,
            }
            if at_sec is not None:
                entry['at'] = at_sec
            out.append(entry)
        if out:
            return out

    # Path 3: General unnumbered multi-point beat — merge ONLY incomplete unpunctuated Whisper stubs into <=3 complete points
    merged_pts: list[tuple[str, float | None]] = []
    for seg, at_sec in raw_seq:
        prev_txt = merged_pts[-1][0] if merged_pts else ''
        prev_is_complete_sent = bool(re.search(r'[。！？!?]$', prev_txt))
        prev_is_intro = bool(STEP_INTRO_RE.search(prev_txt))
        if (
            merged_pts
            and not prev_is_complete_sent
            and not prev_is_intro
            and (
                len(prev_txt) < 10
                or re.search(r'(?:是不是|能不能|有没有|如果|要是|的)$', prev_txt)
                or (_NON_TERM_PREFIX_RE.match(prev_txt) and len(prev_txt) < 12)
            )
            and len(prev_txt) + len(seg) <= 26
        ):
            sep = '' if re.search(r'(?:是不是|能不能|有没有|的)$', prev_txt) else '，'
            merged_pts[-1] = (prev_txt + sep + seg, merged_pts[-1][1])
        else:
            merged_pts.append((seg, at_sec))
    if len(merged_pts) >= 3 and STEP_INTRO_RE.search(merged_pts[0][0]) and _detect_explicit_step_ordinal(merged_pts[0][0]) is None:
        merged_pts = merged_pts[1:]

    out = []
    for idx_m, (part, at_sec) in enumerate(merged_pts[:3]):
        step_num = start_num + idx_m
        m_term = re.match(r'^([\u4e00-\u9fffA-Za-z0-9]{2,5})[，,:：]\s*(.+)$', part)
        if m_term and _is_valid_term_badge(m_term.group(1)) and len(m_term.group(2).strip()) >= 3:
            st_title = m_term.group(1).strip()[:6]
            st_detail = _summarize_step_detail([m_term.group(2)], max_len=22)
        else:
            st_title = f'第{step_num}步'
            cleaned_part = re.sub(
                r'^(?:首先|其次|先|再|然后|接着|最后)[：:、，\s]*',
                '',
                part,
            ).strip('，。！？；：、 ') or part
            st_detail = _summarize_step_detail([cleaned_part], max_len=22) or _strip_dangling_tail(cleaned_part[:22])
        entry = {'num': step_num, 'title': st_title, 'detail': st_detail}
        if at_sec is not None:
            entry['at'] = at_sec
        out.append(entry)
    if not out:
        out.append({'num': start_num, 'title': f'第{start_num}步', 'detail': _strip_dangling_tail(label[:22]) or label[:22]})
    return out


def _metric_priority(item: dict) -> tuple[int, int]:
    """Rank headline metrics: money/percentage > multi-year/age >= 2 > generic 1-unit time."""
    unit = str(item.get('unit') or '')
    val = float(item.get('value') or 0)
    if unit in ('万元', '亿元', '千元', '万块', '千块', '万', '亿', '元', '块', '%', '％', '个百分点', '倍'):
        tier = 3
    elif unit in ('岁', '年', '个月') and val >= 2:
        tier = 2
    else:
        tier = 1
    return (tier, -int(item.get('start', 0)))


def _extract_metric(text: str, cue: str, label: str) -> dict:
    metrics = _find_real_metrics(text)
    if metrics:
        best = max(metrics, key=_metric_priority)
        return {
            'value': best['value'],
            'prefix': '',
            'unit': best['unit'],
            'display': best['display'],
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
    """Extract genuine bar chart rows strictly from real spoken metrics (NEVER fabricate fake 42%/74%/96% data)."""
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
    return []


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
    group_rows = beat.get('_rows') if isinstance(beat.get('_rows'), list) else None
    readable_text = _clean_text(beat.get('_readable_text') or (_join_rows_readable(group_rows) if group_rows else clean_text))
    start = float(beat.get('start', 0.0))
    end = max(start + 0.05, float(beat.get('end', start + 2.0)))

    desc_kind, desc_motif, desc_label, desc_cue, _ = describe(clean_text or title, readable_text=readable_text or title)
    kind = str(beat.get('kind') or '').strip().lower()
    if kind not in VALID_KINDS:
        kind = desc_kind
    motif = str(beat.get('motif') or '').strip().lower()
    if motif not in VALID_MOTIFS:
        motif = desc_motif
    layout = str(beat.get('layout') or '').strip().lower()
    if layout not in VALID_LAYOUTS:
        layout = _pick_layout(readable_text or clean_text, kind, index, total, prev_layout)

    # Guard against ungrounded bars/number layouts (zero fabricated 42%/74%/96% data!)
    explicit_directive = bool(beat.get('_explicit_directive'))
    if layout == 'bars':
        raw_bars_check = beat.get('bars') if isinstance(beat.get('bars'), list) else []
        valid_supplied = [it for it in raw_bars_check if isinstance(it, dict) and _clean_text(it.get('label'))]
        extracted_bars = _extract_bars(readable_text or clean_text, desc_label)
        if len(valid_supplied) < 2 and len(extracted_bars) < 2 and not explicit_directive:
            layout = 'compare' if re.search(KINDS['compare'], readable_text or clean_text) else 'chalk'
    elif layout == 'number':
        raw_m_check = beat.get('metric') if isinstance(beat.get('metric'), dict) else {}
        has_supplied_num = isinstance(raw_m_check.get('value'), (int, float)) and float(raw_m_check.get('value') or 0) > 0
        if not has_supplied_num and not _find_real_metrics(readable_text or clean_text) and not explicit_directive:
            layout = 'warning' if re.search(KINDS['warning'], readable_text or clean_text) else 'chalk'

    raw_label = _clean_text(beat.get('label') or beat.get('headline') or desc_label)
    label = _clean_phrase_limit(raw_label, 16, prefer_second_if_filler=False) if len(raw_label) > 16 else _strip_dangling_tail(raw_label)
    if not label:
        label = desc_label[:16]
    raw_headline = _clean_text(beat.get('headline') or label)
    headline = _clean_phrase_limit(raw_headline, 16, prefer_second_if_filler=False) if len(raw_headline) > 16 else _strip_dangling_tail(raw_headline)
    if not headline:
        headline = label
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

    clauses = _extract_clauses(readable_text or clean_text)
    if beat.get('subline'):
        subline = _clean_phrase_limit(str(beat.get('subline')), 26, prefer_second_if_filler=False)
    elif len(clauses) >= 2:
        # Pick 1-2 complete clauses after the headline clause so subline NEVER truncates mid-word
        picked_sub = clauses[1]
        if len(clauses) >= 3 and len(picked_sub) <= 10 and len(picked_sub) + 1 + len(clauses[2]) <= 24:
            picked_sub = f'{picked_sub}，{clauses[2]}'
        subline = _clean_phrase_limit(picked_sub, 26, prefer_second_if_filler=False)
    else:
        subline = _clean_phrase_limit(clauses[0] if clauses else title, 26, prefer_second_if_filler=False)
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
        'summary': _clean_text(beat.get('summary') or readable_text or clean_text)[:60],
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
        fb = _extract_compare(readable_text or clean_text, label)
        out['compare'] = {
            'left_title': _clean_phrase_limit(str(raw_cmp.get('left_title') or fb['left_title']), 12, prefer_second_if_filler=False) or _clean_text(raw_cmp.get('left_title') or fb['left_title'])[:12],
            'left_body': _clean_phrase_limit(str(raw_cmp.get('left_body') or fb['left_body']), 24, prefer_second_if_filler=False) or _clean_text(raw_cmp.get('left_body') or fb['left_body'])[:24],
            'right_title': _clean_phrase_limit(str(raw_cmp.get('right_title') or fb['right_title']), 12, prefer_second_if_filler=False) or _clean_text(raw_cmp.get('right_title') or fb['right_title'])[:12],
            'right_body': _clean_phrase_limit(str(raw_cmp.get('right_body') or fb['right_body']), 24, prefer_second_if_filler=False) or _clean_text(raw_cmp.get('right_body') or fb['right_body'])[:24],
            'verdict': _clean_phrase_limit(str(raw_cmp.get('verdict') or fb['verdict']), 16, prefer_second_if_filler=False) or _clean_text(raw_cmp.get('verdict') or fb['verdict'])[:16],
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
        if len(cleaned_bars) >= 2:
            out['bars'] = cleaned_bars
        else:
            extracted = _extract_bars(readable_text or clean_text, label)
            if len(extracted) >= 2:
                out['bars'] = extracted
            elif explicit_directive:
                # User explicitly forced `bars` on a beat with <2 numbers: use neutral equal-weight dimension bars (no fake %!)
                dim_labels = [_clean_phrase_limit(c, 8, prefer_second_if_filler=False) for c in clauses[:3] if len(c) >= 2]
                if len(dim_labels) < 2:
                    dim_labels = [_clean_phrase_limit(label, 8, prefer_second_if_filler=False) or '核心维度', '核对要点']
                out['bars'] = [
                    {'label': dl, 'value': 1, 'max': 1, 'value_text': '重点', 'tone': 'accent' if i == 0 else 'default'}
                    for i, dl in enumerate(dim_labels)
                ]
            else:
                out['layout'] = 'chalk'
                out['flow'] = [_clean_phrase_limit(c, 14, prefer_second_if_filler=False) for c in clauses[:3]] or [headline[:14], cue[:14]]
    elif layout == 'number':
        raw_m = beat.get('metric') if isinstance(beat.get('metric'), dict) else {}
        fb = _extract_metric(readable_text or clean_text, cue, label)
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
        out['formula'] = {'parts': parts_clean if len(parts_clean) >= 2 else _extract_formula(readable_text or clean_text, label)}
    elif layout in ('steps', 'receipt'):
        raw_steps = beat.get('steps') if isinstance(beat.get('steps'), list) else []
        cleaned_steps: list[dict] = []
        for idx_s, item in enumerate(raw_steps[:5], 1):
            if isinstance(item, dict):
                detail = _strip_dangling_tail(_clean_text(item.get('detail') or item.get('text') or item.get('title'))[:24])
                if detail:
                    s_num = int(item.get('num') or idx_s)
                    raw_t = _clean_text(item.get('title') or '')[:10]
                    if not raw_t or (_NON_TERM_PREFIX_RE.match(raw_t) and not re.match(r'^第\d+步$', raw_t)):
                        raw_t = f'第{s_num}步'
                    entry = {
                        'num': s_num,
                        'title': raw_t,
                        'detail': detail,
                    }
                    if isinstance(item.get('at'), (int, float)) and math.isfinite(item['at']):
                        entry['at'] = round(float(item['at']), 3)
                    cleaned_steps.append(entry)
            elif isinstance(item, str) and _clean_text(item):
                cleaned_steps.append({'num': idx_s, 'title': f'第{idx_s}步', 'detail': _strip_dangling_tail(_clean_text(item)[:24])})
        if not cleaned_steps:
            cleaned_steps = _extract_steps(readable_text or clean_text, label, group_rows=group_rows)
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
        if beat.get('callout'):
            callout_src = str(beat.get('callout'))
        else:
            # Prefer substantive action/warning clauses over conditional leads like "要是状态还不清楚"
            warn_clauses = [c for c in clauses if re.search(KINDS['warning'], c) or re.match(r'^(?:先查|先看|先确认|核对)', c)]
            if len(warn_clauses) >= 2 and len(warn_clauses[0]) + 1 + len(warn_clauses[1]) <= 26:
                callout_src = f'{warn_clauses[0]}，{warn_clauses[1]}'
            elif warn_clauses:
                callout_src = warn_clauses[0]
            else:
                callout_src = subline or readable_text or clean_text
        cleaned_callout = _clean_text(callout_src)
        out['callout'] = (
            _strip_dangling_tail(cleaned_callout, truncated=False)
            if len(cleaned_callout) <= 28
            else _clean_phrase_limit(cleaned_callout, 28, prefer_second_if_filler=False)
        )
    elif layout == 'chalk':
        raw_flow = beat.get('flow') if isinstance(beat.get('flow'), list) else []
        flow = [_clean_phrase_limit(str(x), 14, prefer_second_if_filler=False) for x in raw_flow[:4] if _clean_text(x)]
        if len(flow) < 2:
            flow = [_clean_phrase_limit(c, 14, prefer_second_if_filler=False) for c in clauses[:3]] or [headline[:14], cue[:14]]
        out['flow'] = flow
    elif layout == 'journey':
        raw_lm = beat.get('landmarks') if isinstance(beat.get('landmarks'), list) else []
        landmarks = [_clean_phrase_limit(str(x), 10, prefer_second_if_filler=False) for x in raw_lm[:4] if _clean_text(x)]
        if len(landmarks) < 2:
            landmarks = [_clean_phrase_limit(c, 10, prefer_second_if_filler=False) for c in clauses[:3]] or ['起点', headline[:10], '达成']
        out['landmarks'] = landmarks
        out['level_up'] = bool(beat.get('level_up', True))
    elif layout == 'dialogue':
        raw_dlg = beat.get('dialogue') if isinstance(beat.get('dialogue'), list) else []
        dlg: list[dict] = []
        for item in raw_dlg[:2]:
            if isinstance(item, dict) and _clean_text(item.get('text')):
                sp = 'client' if str(item.get('speaker') or '').lower() in ('client', 'user', 'guest', 'left') else 'host'
                dlg.append({'speaker': sp, 'text': _clean_phrase_limit(str(item.get('text')), 20, prefer_second_if_filler=False)})
        if len(dlg) < 2:
            dlg = [
                {'speaker': 'client', 'text': _clean_phrase_limit(clauses[0] if clauses else headline, 18, prefer_second_if_filler=False)},
                {'speaker': 'host', 'text': _clean_phrase_limit(clauses[1] if len(clauses) > 1 else subline or label, 18, prefer_second_if_filler=False)},
            ]
        out['dialogue'] = dlg
    elif layout == 'summary':
        raw_tk = beat.get('takeaways') if isinstance(beat.get('takeaways'), list) else []
        takeaways = [_clean_phrase_limit(str(x), 20, prefer_second_if_filler=False) for x in raw_tk[:3] if _clean_text(x)]
        if not takeaways:
            takeaways = [_clean_phrase_limit(c, 20, prefer_second_if_filler=False) for c in clauses[:3]] or [headline[:20]]
        out['takeaways'] = takeaways
        out['points'] = takeaways
    elif layout == 'object_scene':
        raw_objs = beat.get('objects') if isinstance(beat.get('objects'), list) else []
        out['objects'] = raw_objs[:4]

    out.pop('_rows', None)
    out.pop('_readable_text', None)
    out.pop('_explicit_directive', None)
    return out


def _rows_for_beat(rows: list | None, start: float, end: float) -> list[tuple[float, float, str]]:
    if not rows:
        return []
    matched = []
    for r in rows:
        if not isinstance(r, (list, tuple)) or len(r) < 3:
            continue
        rs, re_, rtxt = float(r[0]), float(r[1]), str(r[2])
        if re_ > start + 0.05 and rs < end - 0.05:
            matched.append((rs, re_, rtxt))
    return matched


def _sync_steps_to_captions(beats: list[dict], rows: list | None) -> list[dict]:
    """Align every step's `at` reveal timestamp to the exact spoken second in `captions.json`.

    Works uniformly for BOTH LLM-directed (`ai_storyboard`) and rule-based (`rule_storyboard`) beats.
    Carried-over steps from prior beats stay visible at `beat['start']`; newly introduced steps align
    to their ordinal or keyword match in the beat's caption rows (or spread evenly across the beat).
    """
    if not beats:
        return beats
    for beat in beats:
        if beat.get('layout') != 'steps' or not isinstance(beat.get('steps'), list) or not beat['steps']:
            continue
        b_start = float(beat.get('start', 0.0))
        b_end = max(b_start + 0.2, float(beat.get('end', b_start + 2.0)))
        span = b_end - b_start
        steps = beat['steps']
        active_start = max(0, min(len(steps) - 1, int(beat.get('active_step_start') or 0)))
        beat_rows = _rows_for_beat(rows, b_start, b_end)

        # Keep carried-over steps immediately visible at beat start
        for idx in range(active_start):
            steps[idx]['at'] = round(b_start, 3)

        new_indices = list(range(active_start, len(steps)))
        matched_times: dict[int, float] = {}
        search_cursor = 0
        for idx in new_indices:
            st = steps[idx]
            s_num = int(st.get('num') or (idx + 1))
            cn_num = NUM_TO_CN_MAP.get(s_num, '')
            ord_pats = [f'第{s_num}步', f'第{s_num}点', f'第{s_num}条', f'第{s_num}项']
            if cn_num:
                ord_pats.extend([f'第{cn_num}步', f'第{cn_num}点', f'第{cn_num}条', f'第{cn_num}项', f'步骤{cn_num}'])
            # First look for explicit ordinal match in beat_rows from search_cursor onward
            hit_pos = -1
            for r_idx in range(search_cursor, len(beat_rows)):
                rtxt = _clean_text(beat_rows[r_idx][2])
                if any(pat in rtxt for pat in ord_pats):
                    hit_pos = r_idx
                    break
            # Next try title / detail keyword overlap in beat_rows
            if hit_pos < 0 and beat_rows:
                probe_title = _norm_match(st.get('title') or '')
                probe_detail = _norm_match(st.get('detail') or '')
                probe_title = '' if re.match(r'^第\d+步$', probe_title) else probe_title
                best_score = 0
                best_idx = -1
                for r_idx in range(search_cursor, len(beat_rows)):
                    rnorm = _norm_match(beat_rows[r_idx][2])
                    if not rnorm:
                        continue
                    score = 0
                    if probe_title and len(probe_title) >= 2 and probe_title in rnorm:
                        score += len(probe_title) * 3
                    if len(probe_detail) >= 3:
                        # Count matching 2-char bigrams from detail
                        bigrams = {probe_detail[k:k + 2] for k in range(len(probe_detail) - 1)}
                        score += sum(1 for bg in bigrams if bg in rnorm)
                    if score > best_score:
                        best_score = score
                        best_idx = r_idx
                if best_score >= 2 and best_idx >= 0:
                    hit_pos = best_idx

            if hit_pos >= 0:
                matched_times[idx] = round(max(b_start, min(b_end - 0.15, float(beat_rows[hit_pos][0]))), 3)
                search_cursor = hit_pos + 1
            elif isinstance(st.get('at'), (int, float)) and math.isfinite(st['at']):
                raw_at = float(st['at'])
                if b_start <= raw_at < b_end - 0.1:
                    matched_times[idx] = round(raw_at, 3)

        # Fill any unmatched new steps smoothly between neighboring matched anchors (NEVER bunched at 0.22s!)
        n_new = len(new_indices)
        usable = max(0.35, span - 0.65)
        for pos_k, idx in enumerate(new_indices):
            if idx in matched_times:
                st_at = matched_times[idx]
            else:
                # Find previous and next matched anchors if any
                prev_anchor = next((matched_times[new_indices[p]] for p in range(pos_k - 1, -1, -1) if new_indices[p] in matched_times), None)
                next_anchor = next((matched_times[new_indices[q]] for q in range(pos_k + 1, n_new) if new_indices[q] in matched_times), None)
                if prev_anchor is not None and next_anchor is not None and next_anchor > prev_anchor + 0.3:
                    st_at = round(prev_anchor + (next_anchor - prev_anchor) * 0.5, 3)
                else:
                    st_at = round(min(b_end - 0.15, b_start + 0.12 + usable * pos_k / max(1, n_new)), 3)
            # Enforce monotonicity across newly introduced steps
            if pos_k > 0:
                prev_at = float(steps[new_indices[pos_k - 1]].get('at', b_start))
                st_at = round(min(b_end - 0.12, max(prev_at + 0.18, st_at)), 3)
            steps[idx]['at'] = st_at
            steps[idx].pop('_explicit_ord', None)
        for st in steps:
            st.pop('_explicit_ord', None)
    return beats


def _unify_paragraph_and_step_groups(
    beats: list[dict],
    title: str,
    body: str = '',
    rows: list | None = None,
) -> list[dict]:
    """Enforce unified visual style, rhythm, and continuous step progression within the same paragraph or step series.

    Prevents:
    - Showing only Step 1 and then abruptly switching to compare/receipt/chalk for Step 2/3.
    - Changing visual template/background/rhythm mid-paragraph.
    - Inflating a 3-step script into fake Steps 5..11 when a single step spans multiple beats or caption chunks.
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
    # Pass 1: Detect contiguous step chains (strictly explicit ordinal progressions or same-group enumerated series)
    idx = 0
    while idx < total:
        b = beats[idx]
        if idx in (0, total - 1) and b.get('layout') in ('hero', 'summary'):
            idx += 1
            continue
        b_text = str(b.get('text') or '')
        b_ord = _detect_explicit_step_ordinal(b_text)
        starts_steps = (
            b_ord == 1
            or (b.get('layout') == 'steps' and (b_ord is not None or bool(STEP_INTRO_RE.search(b_text))))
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
            nb_ord = _detect_explicit_step_ordinal(nb_text)
            same_gid = (anchor_gid is not None and nb.get('section_group') == anchor_gid)
            continues_ord = (nb_ord is not None and nb_ord >= max(2, last_ord))
            continues_enum = (
                same_gid
                and nb.get('layout') in ('steps', 'receipt', 'chalk', 'compare')
                and not re.search(r'付完|最后记得|总结|具体以.*为准', nb_text)
            )
            if continues_ord or (same_gid and (nb_ord is not None or continues_enum)):
                chain.append(j)
                if nb_ord is not None:
                    last_ord = nb_ord
                j += 1
            else:
                break

        if len(chain) >= 2:
            # If the chain begins with an intro-only overview beat (e.g. "付款前有三道门，你要走对门、认对人、看清钱")
            # followed by explicit steps (第一步/第二步/第三步), keep that intro beat as an overview (`chalk`)
            # instead of letting it steal step #1 (`01`) from the real `第一步`!
            has_explicit_after_intro = any(
                _detect_explicit_step_ordinal(str(beats[bi].get('text') or '')) is not None
                for bi in chain[1:]
            )
            if (
                has_explicit_after_intro
                and _detect_explicit_step_ordinal(str(beats[chain[0]].get('text') or '')) is None
                and STEP_INTRO_RE.search(str(beats[chain[0]].get('text') or ''))
            ):
                intro_bi = chain.pop(0)
                intro_beat = dict(beats[intro_bi])
                intro_rows = _rows_for_beat(rows, float(intro_beat['start']), float(intro_beat['end'])) if rows else None
                intro_clauses = _extract_clauses(_join_rows_readable(intro_rows) or str(intro_beat.get('text') or ''))
                flow_items = [_clean_phrase_limit(c, 12, prefer_second_if_filler=False) for c in intro_clauses[1:4] if len(c) >= 2]
                if len(flow_items) < 2:
                    flow_items = [_clean_phrase_limit(c, 12, prefer_second_if_filler=False) for c in intro_clauses[:3] if len(c) >= 2]
                for stale_key in ('steps', 'compare', 'bars', 'metric', 'formula', 'receipt', 'callout', 'landmarks', 'dialogue', 'takeaways'):
                    intro_beat.pop(stale_key, None)
                intro_beat['layout'] = 'chalk'
                intro_beat['kind'] = 'scene'
                intro_beat['section_group'] = None
                intro_beat['flow'] = flow_items or [intro_beat.get('headline', title)[:12], '逐项核对']
                beats[intro_bi] = intro_beat

        if len(chain) >= 2:
            # Unify the entire multi-beat step chain into consistent `steps` layout + same scene_bg
            # with progressive cumulative steps grounded strictly in REAL spoken ordinals!
            lead_bg = beats[chain[0]].get('scene_bg') or 'study'
            series_headline = _clean_phrase_limit(title, 15, prefer_second_if_filler=False) or beats[chain[0]].get('headline') or title
            cumulative: list[dict] = []
            seen_nums: set[int] = set()
            is_explicit_series = any(_detect_explicit_step_ordinal(str(beats[bi].get('text') or '')) is not None for bi in chain)

            for c_pos, bi in enumerate(chain):
                cur = dict(beats[bi])
                cur_text = str(cur.get('text') or '')
                cur_rows = _rows_for_beat(rows, float(cur['start']), float(cur['end'])) if rows else None
                cur_explicit = _detect_explicit_step_ordinal(cur_text)

                # If this beat is part of an explicit ordinal series (第一步/第二步/第三步)
                # and contains NO new explicit ordinal (continuation of previous step!), do NOT fabricate a new step!
                if is_explicit_series and cur_explicit is None and cumulative:
                    carried = [{**prev, 'at': float(cur['start'])} for prev in cumulative]
                    visible = carried[-4:]
                    for stale_key in ('compare', 'bars', 'metric', 'formula', 'receipt', 'callout', 'flow', 'landmarks', 'dialogue', 'takeaways'):
                        cur.pop(stale_key, None)
                    cur['layout'] = 'steps'
                    cur['kind'] = 'steps'
                    cur['scene_bg'] = lead_bg
                    cur['steps'] = visible
                    cur['active_step_start'] = max(0, len(visible) - 1)
                    cur['step_chain_size'] = len(chain)
                    cur['step_chain_pos'] = c_pos
                    cur['points'] = [item['detail'] for item in visible]
                    cur['headline'] = series_headline
                    beats[bi] = cur
                    continue

                cur_steps = (
                    cur.get('steps')
                    if (cur.get('layout') == 'steps' and isinstance(cur.get('steps'), list) and cur['steps'])
                    else None
                )
                if not cur_steps:
                    next_fallback_num = (max(seen_nums) + 1) if seen_nums else 1
                    cur_steps = _extract_steps(
                        _join_rows_readable(cur_rows) or cur_text,
                        str(cur.get('headline') or series_headline),
                        start_num=next_fallback_num,
                        group_rows=cur_rows,
                    )

                new_entries: list[dict] = []
                for st in cur_steps:
                    det = _strip_dangling_tail(_clean_text(st.get('detail') or st.get('title') or '')[:24])
                    if not det:
                        continue
                    if any(prev['detail'] == det for prev in cumulative):
                        continue
                    raw_num = int(st.get('num') or ((max(seen_nums) + 1) if seen_nums else 1))
                    if is_explicit_series and raw_num in seen_nums:
                        # Same explicit step continuing across beats — don't duplicate or bump its number!
                        continue
                    if not is_explicit_series and raw_num in seen_nums:
                        raw_num = max(seen_nums) + 1
                    seen_nums.add(raw_num)
                    s_title = _clean_text(st.get('title') or f'第{raw_num}步')[:10]
                    if re.match(r'^第\d+步$', s_title) or (_NON_TERM_PREFIX_RE.match(s_title) and not re.match(r'^第\d+步$', s_title)):
                        s_title = f'第{raw_num}步'
                    entry = {'num': raw_num, 'title': s_title, 'detail': det}
                    if isinstance(st.get('at'), (int, float)) and math.isfinite(st['at']):
                        entry['at'] = round(float(st['at']), 3)
                    new_entries.append(entry)

                carried = [{**prev, 'at': float(cur['start'])} for prev in cumulative]
                cumulative.extend(new_entries)
                visible = (carried + new_entries)[-4:]
                first_new_idx = max(0, len(visible) - max(1, len(new_entries))) if new_entries else max(0, len(visible) - 1)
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
                cur['headline'] = series_headline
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
                existing['_explicit_directive'] = True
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
                existing['_explicit_directive'] = True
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


def _chapter_title_for_beat(beat: dict, index: int, total: int, title: str) -> str:
    """Build a crisp, complete <=10-char chapter title that never slices mid-word or prints outro bio."""
    b_text = str(beat.get('text') or '')
    if index == 0:
        t_clean = _clean_text(title)
        if t_clean and len(t_clean) <= 10:
            return t_clean
        cand = _clean_phrase_limit(t_clean or beat.get('headline') or '核心问题', 10, prefer_second_if_filler=False)
        if len(cand) >= 4:
            return cand
        return '开场问题'
    if index == total - 1 and (beat.get('layout') == 'summary' or OUTRO_RE.search(b_text)):
        return '总结提醒'
    if beat.get('layout') == 'steps' and isinstance(beat.get('steps'), list) and beat['steps']:
        act = max(0, min(len(beat['steps']) - 1, int(beat.get('active_step_start') or 0)))
        st = beat['steps'][act]
        st_title = _clean_text(st.get('title') or '')
        if st_title and not re.match(r'^第\d+步$', st_title):
            return f'第{st.get("num", act + 1)}步·{st_title}'[:10]
        return _clean_phrase_limit(st.get('detail') or beat.get('headline') or title, 10, prefer_second_if_filler=False)
    return _clean_phrase_limit(beat.get('headline') or beat.get('label') or title, 10, prefer_second_if_filler=False)


def build_storyboard(title, body, captions, duration, *, prompt: str = '', pixel_v5: bool = False):
    if not isinstance(body, str) or not body.strip():
        raise ValueError('稿件没有可用于分镜的内容')
    options = _options_from_prompt(prompt)
    rows = caption_intervals(captions, duration)
    groups = group_captions(rows, pace=options.get('pace'), body=body, pixel_v5=pixel_v5)
    row_groups = _map_rows_to_groups(rows, body)
    row_to_gid = {id(r): gid for r, gid in zip(rows, row_groups)}
    beats = []
    prev_layout = ''
    total = len(groups)
    for index, group in enumerate(groups):
        start = group[0][0] if index else 0
        end = groups[index + 1][0][0] if index + 1 < len(groups) else duration
        text = ''.join(row[2] for row in group)
        readable_text = _join_rows_readable(group)
        kind, motif, label, cue, offset = describe(text, readable_text=readable_text)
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
            '_readable_text': readable_text,
            **({'section_group': gid} if gid is not None else {}),
        }
        enriched = _enrich_beat(base, index, total, title, prev_layout)
        beats.append(enriched)
        prev_layout = enriched['layout']
    if not pixel_v5:
        beats = _unify_paragraph_and_step_groups(beats, title, body, rows=rows)
    beats = _sync_steps_to_captions(beats, rows)

    chapter_count = min(5, max(1, math.ceil(len(beats) / 2)))
    chapters = []
    for c_idx in range(chapter_count):
        b_idx = min(len(beats) - 1, round(c_idx * (len(beats) - 1) / max(1, chapter_count - 1))) if chapter_count > 1 else 0
        chapters.append({
            'n': c_idx + 1,
            'title': _chapter_title_for_beat(beats[b_idx], b_idx, len(beats), title),
            'start': beats[b_idx]['start'],
        })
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


def plan_storyboard(title: str, body: str, captions: list, *, prompt: str = '', pixel_v5: bool = False) -> dict:
    duration = max((float(row[1]) for row in captions), default=3.0) if captions else 3.0
    return build_storyboard(
        title, body or title or '讲解内容', captions or [[0.0, duration, title or '讲解内容']], duration,
        prompt=prompt, pixel_v5=pixel_v5,
    )


def enrich_storyboard(
    raw_storyboard: dict | None,
    title: str,
    body: str,
    captions: list,
    *,
    duration: float | None = None,
    prompt: str = '',
    pixel_v5: bool = False,
    preserve_direction: bool = False,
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
            pixel_v5=pixel_v5,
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
            pixel_v5=pixel_v5,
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
    if not pixel_v5 and not preserve_direction:
        enriched = _unify_paragraph_and_step_groups(enriched, title, body, rows=captions)
    enriched = _sync_steps_to_captions(enriched, captions)

    chapters = []
    for idx_c, ch in enumerate(((raw_storyboard or {}).get('chapters') or [])[:5], 1):
        if isinstance(ch, dict) and _clean_text(ch.get('title')):
            chapters.append({
                'n': idx_c,
                'title': _clean_phrase_limit(str(ch.get('title')), 12, prefer_second_if_filler=False) or _clean_text(ch.get('title'))[:12],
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
    # Style preferences were already provided to the director. Never rotate layouts after validation.
    return apply_director_directives(storyboard, prompt, title=title) if prompt and not preserve_direction else storyboard


def srt_time(seconds):
    seconds, millis = divmod(round(seconds * 1000), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02},{millis:03}'


def validate_directed_timing(rows, duration, *, flat=False, max_span=16.0):
    """Reject partial model output before any normalization could stretch it to fill the audio."""
    start, end = ('from', 'to') if flat else ('start', 'end')
    if not isinstance(rows, list) or not rows:
        raise ValueError('AI 分镜为空')
    prev = 0.0
    for idx, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not all(
            type(row.get(k)) in (int, float) and math.isfinite(row[k]) for k in (start, end)
        ):
            raise ValueError(f'第 {idx} 镜缺少有效起止时间')
        a, b = row[start], row[end]
        if (abs(a - prev) > 0.65 or a < 0 or b <= max(a, prev) or b - a > max_span
                or (idx > 1 and a <= rows[idx - 2][start])):
            raise ValueError(f'第 {idx} 镜时间不连续、重叠或过长（{a:g}–{b:g} 秒）')
        if not flat and (not isinstance(row.get('layout'), str) or row.get('layout') not in VALID_LAYOUTS or
                         not all(isinstance(row.get(k), str) and row[k].strip() for k in ('headline', 'text'))):
            raise ValueError(f'第 {idx} 镜缺少有效画面、标题或原句')
        prev = b
    if abs(prev - duration) > 0.65:
        raise ValueError(f'分镜仅覆盖到 {prev:g} 秒，音频时长 {duration:g} 秒，请重新编排')


def require_directed_storyboard(plan, duration, quality='ai'):
    source = 'ai_refined_storyboard' if quality == 'refined' else 'ai_storyboard'
    if not isinstance(plan, dict) or plan.get('source') != source:
        raise ValueError('缺少当前质量对应的 AI 分镜，已停止生成')
    validate_directed_timing(plan.get('beats'), duration)


def prepare_storyboard(directory: Path, payload: dict, *, pixel_v5: bool = False):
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
    if payload.get('strict_ai_director'):
        if not existing_path.is_file():
            raise ValueError('缺少 AI 分镜文件')
        storyboard = json.loads(existing_path.read_text(encoding='utf-8'))
        require_directed_storyboard(storyboard, duration, payload.get('quality'))
        write_subtitles(directory, duration, rows)
        return storyboard
    if existing_path.is_file():
        try:
            existing = json.loads(existing_path.read_text(encoding='utf-8'))
            if isinstance(existing, dict) and str(existing.get('source', '')).startswith('ai_') and existing.get('beats'):
                storyboard = enrich_storyboard(
                    existing, payload['title'], payload['body'], rows, duration=duration, prompt=prompt,
                    pixel_v5=pixel_v5,
                )
        except (OSError, ValueError):
            storyboard = None
    if storyboard is None:
        storyboard = build_storyboard(payload['title'], payload['body'], rows, duration, prompt=prompt, pixel_v5=pixel_v5)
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
