"""Tests for free-mode ASR accuracy upgrades and deterministic insurance glossary cleaning."""
from backend.app.integrations.transcript_corrector import (
    INSURANCE_ASR_INITIAL_PROMPT,
    apply_asr_glossary_fixes,
)


def test_insurance_asr_glossary_cleans_real_screenshot_homophones():
    sample = (
        '三千九百一十三,五十五岁,爸妈两个人,一年的保险,就这么个数。'
        '这里面没有重机显,一分钱都没放,不是我审啊。是这个钱格重机显上,解决不了咱们要解决的问题。'
        '我经过太多人了,给爸妈配保险这事儿,最容易出的兆子不是买少了,是买偏了。'
        '看着挺权,什么都有点,真到用的时候才发现,最花钱的那块压根没都住。'
        '三千九百一十三,拆开就三比,八百四百二千七百一十三。咱一比一比说,'
        '同一比,八百,两个人,一个人四百,成乡居民一宝,一年就这个数,前提是爸妈没有职工一宝啊。'
        '有职工一宝的,这比跳过,居民一宝报效比例真不算高,真碰上大事儿,他都不住。'
        '后面买一了显会贵。买百万一了的时候会让你选一个身份,有射宝还是没射宝。'
        '出来的就是两个架。这八百不是能省的内笔,它是地积,地积不电,后面每一年都得按没射宝的架补回去。'
    )
    cleaned, count = apply_asr_glossary_fixes(sample)
    assert count >= 20
    for expected in (
        '重疾险',
        '不是我省啊',
        '钱搁重疾险上',
        '我见过太多人了',
        '最容易出的岔子',
        '看着挺全',
        '压根没兜住',
        '拆开就三笔',
        '咱一笔一笔说',
        '第一笔,',
        '城乡居民医保',
        '职工医保',
        '这笔跳过',
        '报销比例',
        '他兜不住',
        '买医疗险',
        '买百万医疗',
        '有社保还是没社保',
        '两个价',
        '能省的那笔',
        '它是地基,地基不垫',
        '没社保的价',
    ):
        assert expected in cleaned, f'missing {expected!r} in:\n{cleaned}'
    for bad in ('重机显', '射宝', '一宝', '地积不电', '报效比例', '压根没都住'):
        assert bad not in cleaned


def test_insurance_asr_glossary_cleans_diabetes_and_claims_homophones():
    sample = (
        '这条视频讲一下50家的父母有唐靖病怎么买,从三个唯独来讲,'
        '面临哪几个合宝结果,标题也就是标准的健康体,据保就是不让你买。'
        '普通白医疗除外,缅甸告的产品可保可培,甚病、眼病、糖尿病族、新脑血管疾病。'
        '投宝之前有了激病发症,第四年开始把几宝争保进来。不要矛目的去买防癌线或会民宝。'
        '不要无脑冲免贱高的医疗线。不同产品的并发生清单不同,动卖半块算不算。'
        '住院今天每天补贴,礼培流程怎么申请。我给你旅渔旅。'
    )
    cleaned, count = apply_asr_glossary_fixes(sample)
    assert count >= 15
    for expected in (
        '50+的父母',
        '糖尿病',
        '三个维度',
        '核保',
        '标体也就是标准的健康体',
        '拒保',
        '免健康告知',
        '可保可赔',
        '肾病',
        '糖尿病足',
        '心脑血管',
        '投保',
        '及并发症',
        '既往症',
        '盲目的',
        '防癌险',
        '惠民保',
        '医疗险',
        '并发症清单',
        '动脉斑块',
        '住院津贴',
        '理赔',
        '捋一捋',
    ):
        assert expected in cleaned


def test_insurance_asr_glossary_leaves_normal_text_untouched():
    normal = '今天给家里老人整理保单，先核对合同责任和免责条款，再确认预算边界。'
    cleaned, count = apply_asr_glossary_fixes(normal)
    assert cleaned == normal
    assert count == 0
    assert '重疾险' in INSURANCE_ASR_INITIAL_PROMPT
    assert '城乡居民医保' in INSURANCE_ASR_INITIAL_PROMPT
