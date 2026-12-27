"""Free-mode ASR accuracy helpers: shared insurance hotword prompt and deterministic homophone glossary fixes.

Zero external API calls and sub-millisecond runtime. Designed strictly to correct
indisputable Chinese speech-recognition homophone glitches (e.g. 重机显→重疾险,
有射宝→有社保, 居民一宝→居民医保) without rewriting or summarizing the speaker's words.
"""
from __future__ import annotations

import re

INSURANCE_ASR_INITIAL_PROMPT = (
    '以下是简体中文保险与家庭保障口播，请按原话使用简体中文和规范标点逐字记录。'
    '常见专业词与口语词：百万医疗险、重疾险、意外险、防癌险、癌症复发险、定期寿险、'
    '增额终身寿险、年金险、税优健康险、惠民保、城乡居民医保、职工医保、社保、'
    '免健康告知、健康告知、智能核保、人工核保、核保、标体、除外、加费、延期、拒保、'
    '既往症、并发症、免赔额、等待期、犹豫期、宽限期、保额、保费、理赔、报销比例、'
    '续保、保证续保、豁免、住院津贴、门诊、住院、糖尿病足、动脉斑块、心脑血管、'
    '兜住、地基、岔子、捋一捋。'
)

# Order matters: longer / more specific phrases must precede shorter sub-phrases.
_EXACT_GLOSSARY_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    # Insurance product categories
    ('百万一老险', '百万医疗险'),
    ('百万一了险', '百万医疗险'),
    ('百万一导险', '百万医疗险'),
    ('百万医老险', '百万医疗险'),
    ('百万一了', '百万医疗'),
    ('百万一老', '百万医疗'),
    ('百万一导', '百万医疗'),
    ('百万医了', '百万医疗'),
    ('百万医导', '百万医疗'),
    ('普通的白医疗', '普通的百万医疗'),
    ('重机显', '重疾险'),
    ('重极险', '重疾险'),
    ('重机险', '重疾险'),
    ('终极险', '重疾险'),
    ('重剂险', '重疾险'),
    ('重吉险', '重疾险'),
    ('一了显', '医疗险'),
    ('一老险', '医疗险'),
    ('防癌线', '防癌险'),
    ('防挨险', '防癌险'),
    ('房挨险', '防癌险'),
    ('防癌显', '防癌险'),
    ('会民宝', '惠民保'),
    ('惠民宝', '惠民保'),
    ('慧民保', '惠民保'),
    ('老年连意外选', '老年人意外险'),
    ('老年一外险', '老年人意外险'),
    ('灭费意外险', '免费意外险'),
    ('一外险', '意外险'),
    ('意外选', '意外险'),
    # Social & medical insurance
    ('成乡居民一宝', '城乡居民医保'),
    ('城乡居民一宝', '城乡居民医保'),
    ('居民一宝', '居民医保'),
    ('职工一宝', '职工医保'),
    ('一宝为什么', '医保为什么'),
    ('一宝本来', '医保本来'),
    ('一宝报销', '医保报销'),
    ('一宝报效', '医保报销'),
    ('报效比例', '报销比例'),
    ('有射宝', '有社保'),
    ('没射宝', '没社保'),
    ('射宝', '社保'),
    ('社宝', '社保'),
    # Underwriting, claims & medical terms
    ('缅甸告', '免健康告知'),
    ('免贱高', '免健康告知'),
    ('面前高', '免健康告知'),
    ('免健高', '免健康告知'),
    ('免建告', '免健康告知'),
    ('可保可培', '可保可赔'),
    ('可保可陪', '可保可赔'),
    ('礼培', '理赔'),
    ('离赔', '理赔'),
    ('理培', '理赔'),
    ('合宝', '核保'),
    ('核宝', '核保'),
    ('据保', '拒保'),
    ('投宝', '投保'),
    ('激病发症', '及并发症'),
    ('病发症', '并发症'),
    ('并发生清单', '并发症清单'),
    ('并发生的定义', '并发症的定义'),
    ('几宝争', '既往症'),
    ('计往症', '既往症'),
    ('既忘症', '既往症'),
    ('唐靖病', '糖尿病'),
    ('糖尿病族', '糖尿病足'),
    ('新脑血管', '心脑血管'),
    ('动卖半块', '动脉斑块'),
    ('动脉半块', '动脉斑块'),
    ('住院今天', '住院津贴'),
    # Context-anchored spoken homophone glitches verified in real transcripts
    ('不是我审啊', '不是我省啊'),
    ('压根没都住', '压根没兜住'),
    ('他都不住', '他兜不住'),
    ('看着挺权', '看着挺全'),
    ('最容易出的兆子', '最容易出的岔子'),
    ('我经过太多人了', '我见过太多人了'),
    ('地积不电', '地基不垫'),
    ('它是地积', '它是地基'),
    ('拆开就三比', '拆开就三笔'),
    ('咱一比一比说', '咱一笔一笔说'),
    ('同一比,', '第一笔,'),
    ('同一比，', '第一笔，'),
    ('这比跳过', '这笔跳过'),
    ('能省的内笔', '能省的那笔'),
    ('两个架', '两个价'),
    ('这个架', '这个价'),
    ('没社保的架', '没社保的价'),
    ('你要是不教这个', '你要是不交这个'),
    ('所以你交着四百', '所以你交这四百'),
    ('是不是因为他抱得多', '是不是因为他报得多'),
    ('上面蓋的东西', '上面盖的东西'),
    ('三个唯独', '三个维度'),
    ('几上天花', '锦上添花'),
    ('矛目的', '盲目的'),
    ('旅渔旅', '捋一捋'),
    ('50家的父母', '50+的父母'),
    ('江西神老年人', '江西省老年人'),
    ('老商朋友们', '老乡朋友们'),
)

_REGEX_GLOSSARY_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    # "买...一个医疗线" -> "医疗险"
    (re.compile(r'(买|选|配|保|一个|这个|这种|的)医疗线'), r'\1医疗险'),
    # "选免健康告知的一条线" -> "医疗险"
    (re.compile(r'(免健康告知的)一条线'), r'\1医疗险'),
    # "没有计划证,买百万医疗" -> "既往症"
    (re.compile(r'(没有|有|含|保|除外)计划证'), r'\1既往症'),
    # "标题也就是标准的健康体" / "可能就是标题" -> "标体"
    (re.compile(r'标题(?=也就是标准|，也就是标准|,也就是标准)'), '标体'),
    (re.compile(r'(可能就是|就是|属于|按)标题(?=[，,。.\s]|$)', re.M), r'\1标体'),
    # "甚病、眼病" -> "肾病"
    (re.compile(r'甚病(?=[、，,\s]*眼病|.*糖尿病)'), '肾病'),
    # "这个钱格重疾险上" -> "搁重疾险上"
    (re.compile(r'钱格(?=重疾险|医疗险|意外险)'), '钱搁'),
)


def apply_asr_glossary_fixes(text: str) -> tuple[str, int]:
    """Deterministically correct known Chinese insurance ASR homophone errors.

    Returns ``(cleaned_text, replacement_count)`` while preserving original
    structure, phrasing, and line breaks.
    """
    if not isinstance(text, str) or not text:
        return (text or '', 0)
    out = text
    fixes = 0
    for bad, good in _EXACT_GLOSSARY_REPLACEMENTS:
        if bad in out:
            count = out.count(bad)
            out = out.replace(bad, good)
            fixes += count
    for pattern, repl in _REGEX_GLOSSARY_REPLACEMENTS:
        out, count = pattern.subn(repl, out)
        fixes += count
    return out, fixes
