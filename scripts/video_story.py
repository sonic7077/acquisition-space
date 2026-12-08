"""Use measured narration intervals to plan scenes for either video renderer."""
import json
import math
from pathlib import Path
import re
import wave


MOTIFS = {
    'health': r'医疗险|重疾险|住院|看病|医院|医生|治疗|健康|疾病|手术',
    'document': r'合同|条款|保单|凭证|清单|文件|资料|规则|说明|证明|材料|记录',
    'money': r'预算|保费|花费|收入|赔付|赔款|金额|基金|费用|钱|付费|投资|消费|价格',
    'shield': r'保障|责任|风险|意外|防护|保护|安全|保险',
    'clock': r'时间|等待期|到期|截止|期限|小时|分钟|年份|年内|个月|续期',
    'people': r'同事|客户|用户|家人|孩子|父母|朋友|同学|学生|居民|观众',
    'home': r'家庭生活|房贷|居住|搬家|工作台|回家|卫生间|小区|社区|街道',
    'map': r'路线|路径|下一步|流程|顺序|方向|选择|入口|出口',
    'light': r'想法|发现|学习|理解|记住|注意|原理|解释|问题|重点',
}
QUANTITY_UNIT = r'(?:个百分点|[万亿千]元|小时|分钟|个月|[%％万亿千元岁年天倍人件条项步次])'
KINDS = {
    'compare': r'对比|比较|区别|差别|相比|两种|一个是|还是|不同|一边',
    'steps': r'首先|第一|其次|再看|再对照|下一步|先.{1,12}[，、]?再|步骤|依次|流程',
    'warning': r'别忘|别误|一定要|注意|陷阱|误区|避免|不能|并不|不要|千万|风险',
    'number': rf'(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百千万亿]+)\s*{QUANTITY_UNIT}',
}
PUNCTUATION = re.compile(r'[，。！？：；、,.!?:;\s]+')
TARGET_SHOT_SECONDS = 5.5
MAX_SHOT_SECONDS = 9


def caption_intervals(captions, duration):
    if not math.isfinite(duration) or not 0 < duration <= 300:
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
    first = next((phrase for phrase in phrases if len(phrase) > 2), phrases[0] if phrases else text)
    label = first[:18]
    if kind == 'number':
        cue, offset = action_cue, action_offset
    else:
        cue = motif_cue or action_cue or label
        offset = motif_offset if motif_cue else action_offset if action_cue else text.index(label)
    return kind or 'scene', motif or 'light', label, cue, offset


def group_captions(rows):
    groups = []
    group = []
    last = len(rows) - 1
    for index, row in enumerate(rows):
        if group:
            elapsed = group[-1][1] - group[0][0]
            current_kind, current_motif, *_ = describe(row[2])
            previous_kind, previous_motif, *_ = describe(group[-1][2])
            new_idea = (current_kind, current_motif) != (previous_kind, previous_motif)
            if (row[1] - group[0][0] > MAX_SHOT_SECONDS or elapsed >= TARGET_SHOT_SECONDS
                    or elapsed >= 1.5 and (new_idea or index == last)
                    or index == 1 and elapsed >= 1.2):
                groups.append(group)
                group = []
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


def build_storyboard(title, body, captions, duration):
    if not isinstance(body, str) or not body.strip():
        raise ValueError('稿件没有可用于分镜的内容')
    rows = caption_intervals(captions, duration)
    groups = group_captions(rows)
    beats = []
    for index, group in enumerate(groups):
        start = group[0][0] if index else 0
        end = groups[index + 1][0][0] if index + 1 < len(groups) else duration
        text = ''.join(row[2] for row in group)
        kind, motif, label, cue, offset = describe(text)
        if len(groups) > 1:
            if index == 0:
                kind = 'opening'
            elif index == len(groups) - 1:
                kind = 'close'
        beats.append({
            'start': start, 'end': end, 'text': text, 'label': label, 'cue': cue,
            'cue_at': cue_time(group, offset, cue), 'kind': kind, 'motif': motif,
        })
    return {'title': title, 'duration': duration, 'beats': beats}


def srt_time(seconds):
    seconds, millis = divmod(round(seconds * 1000), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02},{millis:03}'


def prepare_storyboard(directory: Path, payload: dict):
    with wave.open(str(directory / 'narration.wav'), 'rb') as audio:
        duration = audio.getnframes() / audio.getframerate()
    rows = json.loads((directory / 'captions.json').read_text(encoding='utf-8'))
    storyboard = build_storyboard(payload['title'], payload['body'], rows, duration)
    (directory / 'storyboard.json').write_text(json.dumps(storyboard, ensure_ascii=False), encoding='utf-8')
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
