"""TikHub platform protocols, verified from official OpenAPI 2026-11-17."""
from datetime import datetime, timezone
import html
import math
import re
from typing import Any
from zoneinfo import ZoneInfo
from . import tikhub
from .common import IntegrationError

SHANGHAI_TZ = ZoneInfo('Asia/Shanghai')

LOW_FAN_RULE_PLATFORMS: tuple[str, ...] = ('douyin', 'xiaohongshu', 'wechat_channels')
LOW_FAN_RULE_LABELS: dict[str, str] = {
    'douyin': '抖音',
    'xiaohongshu': '小红书',
    'wechat_channels': '视频号',
}
# Platform-calibrated defaults reflecting traffic pool size, engagement habits & follower monetization weight:
# - Douyin (~600M DAU, high-velocity public feed): higher likes/comments & 30k fan cap, >=0.10 like/fan ratio
# - Xiaohongshu (~110M DAU, search + high-save decision community, hard-to-grow fans): 10k fan cap, lower likes, >=0.08 ratio
# - WeChat Channels (~600M DAU social graph, high-ticket 30+ audience, restrained public likes/comments): 20k fan cap, 100 likes / 5 cmts, >=0.05 ratio
DEFAULT_LOW_FAN_RULES: dict[str, dict[str, int | float]] = {
    'douyin': {'min_likes': 500, 'min_comments': 15, 'max_followers': 30000, 'min_like_fan_ratio': 0.1},
    'xiaohongshu': {'min_likes': 150, 'min_comments': 10, 'max_followers': 10000, 'min_like_fan_ratio': 0.08},
    'wechat_channels': {'min_likes': 100, 'min_comments': 5, 'max_followers': 20000, 'min_like_fan_ratio': 0.05},
}
_LOW_FAN_LIMITS: dict[str, tuple[float, float, str, bool]] = {
    'min_likes': (0, 10_000_000, '最低点赞数', True),
    'min_comments': (0, 1_000_000, '最低评论数', True),
    'max_followers': (0, 100_000_000, '博主粉丝上限', True),
    'min_like_fan_ratio': (0.0, 1000.0, '最低赞/粉比', False),
}
LOW_FAN_RELAX_STEP_PCT: int = 20
LOW_FAN_MAX_RELAX_ROUNDS: int = 4  # Round 1=100%, Round 2=80% (-20%), Round 3=60% (-40%), Round 4=40% (-60%), Round 5=20% (-80% quality floor; never relaxes to 0)
# Minimum engagement floor enforced during auto-relaxation so weak low-interaction videos
# (e.g. 17-24 likes / 1 comment) are never admitted into the viral material pool.
LOW_FAN_MIN_QUALITY_FLOOR: dict[str, dict[str, int | float]] = {
    'douyin': {'min_likes': 100, 'min_comments': 3, 'min_like_fan_ratio': 0.02},
    'xiaohongshu': {'min_likes': 30, 'min_comments': 2, 'min_like_fan_ratio': 0.016},
    'wechat_channels': {'min_likes': 20, 'min_comments': 1, 'min_like_fan_ratio': 0.01},
}


def relax_low_fan_rule(
    rule: dict[str, int | float],
    step: int,
    platform: str | None = None,
) -> dict[str, int | float]:
    """Relax one platform's low-fan viral rule by `step * 20%`, capped at 20% floor (never 0).

    - Lower bounds (`min_likes`, `min_comments`, `min_like_fan_ratio`) reduce by 20% per step,
      stopping at Round 5 (20%) and never dropping below the platform quality floor (when configured > 0).
    - Upper bound (`max_followers`, when > 0) widens by +20% per step up to 180% (+80%), never becoming unlimited.
    """
    base_likes = int(rule.get('min_likes') or 0)
    base_cmts = int(rule.get('min_comments') or 0)
    base_fans = int(rule.get('max_followers') or 0)
    base_ratio = float(rule.get('min_like_fan_ratio') or 0.0)
    if step <= 0:
        return {
            'min_likes': base_likes,
            'min_comments': base_cmts,
            'max_followers': base_fans,
            'min_like_fan_ratio': round(base_ratio, 4),
        }
    clamped_step = min(int(step), LOW_FAN_MAX_RELAX_ROUNDS)
    pct_down = max(LOW_FAN_RELAX_STEP_PCT, 100 - LOW_FAN_RELAX_STEP_PCT * clamped_step)
    pct_up = 100 + LOW_FAN_RELAX_STEP_PCT * clamped_step
    floor = LOW_FAN_MIN_QUALITY_FLOOR.get(platform or '') or {}

    likes = (base_likes * pct_down) // 100
    if base_likes > 0 and floor.get('min_likes'):
        likes = max(likes, min(base_likes, int(floor['min_likes'])))
    cmts = (base_cmts * pct_down) // 100
    if base_cmts > 0 and floor.get('min_comments'):
        cmts = max(cmts, min(base_cmts, int(floor['min_comments'])))
    ratio = round(base_ratio * pct_down / 100.0, 4)
    if base_ratio > 0 and floor.get('min_like_fan_ratio'):
        ratio = max(ratio, min(base_ratio, float(floor['min_like_fan_ratio'])))
    return {
        'min_likes': likes,
        'min_comments': cmts,
        'max_followers': ((base_fans * pct_up) + 50) // 100 if base_fans > 0 else 0,
        'min_like_fan_ratio': round(ratio, 4),
    }


def relaxed_opts_for_round(platform: str, opts: dict | None, step: int) -> tuple[dict, dict[str, int | float]]:
    """Return a copy of `opts` with `platform`'s low-fan thresholds relaxed by `step * 20%` (capped at quality floor)."""
    base_opts = dict(opts or {})
    all_rules = low_fan_rules_for({'low_fan_rules': base_opts.get('low_fan_rules')})
    base_rule = all_rules.get(platform) or DEFAULT_LOW_FAN_RULES['douyin']
    relaxed_rule = relax_low_fan_rule(base_rule, step, platform=platform)
    clamped_step = max(0, min(int(step), LOW_FAN_MAX_RELAX_ROUNDS))
    pct_down = 100 if clamped_step == 0 else max(LOW_FAN_RELAX_STEP_PCT, 100 - LOW_FAN_RELAX_STEP_PCT * clamped_step)
    pct_up = 100 + LOW_FAN_RELAX_STEP_PCT * clamped_step
    base_opts['low_fan_rules'] = {**all_rules, platform: relaxed_rule}
    if base_opts.get('filter_min_likes'):
        base_opts['filter_min_likes'] = (int(base_opts['filter_min_likes']) * pct_down) // 100
    if base_opts.get('filter_min_comments'):
        base_opts['filter_min_comments'] = (int(base_opts['filter_min_comments']) * pct_down) // 100
    if base_opts.get('filter_max_followers'):
        base_opts['filter_max_followers'] = ((int(base_opts['filter_max_followers']) * pct_up) + 50) // 100
    return base_opts, relaxed_rule


def low_fan_rules_for(collection_cfg: dict | None) -> dict[str, dict[str, int | float]]:
    """Return normalized per-platform low-fan viral rules from collection settings."""
    raw = (collection_cfg or {}).get('low_fan_rules')
    raw_map = raw if isinstance(raw, dict) else {}
    out: dict[str, dict[str, int | float]] = {}
    for plat in LOW_FAN_RULE_PLATFORMS:
        defaults = DEFAULT_LOW_FAN_RULES[plat]
        src = raw_map.get(plat) if isinstance(raw_map.get(plat), dict) else {}
        item: dict[str, int | float] = {}
        for field, (lo, hi, _, is_int) in _LOW_FAN_LIMITS.items():
            val = src.get(field, defaults[field])
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                item[field] = defaults[field]
            elif is_int:
                item[field] = max(int(lo), min(int(hi), int(val)))
            else:
                item[field] = round(max(float(lo), min(float(hi), float(val))), 4)
        out[plat] = item
    return out


def validate_low_fan_rules(patch: object, existing: object = None) -> dict[str, dict[str, int | float]]:
    """Validate and merge admin-configured per-platform low-fan viral rules."""
    if not isinstance(patch, dict):
        raise ValueError('低粉爆款配置必须为对象')
    base = low_fan_rules_for({'low_fan_rules': existing})
    for plat, cfg in patch.items():
        if plat not in LOW_FAN_RULE_PLATFORMS:
            raise ValueError(f'不支持的低粉爆款配置平台：{plat}')
        if not isinstance(cfg, dict):
            raise ValueError(f'{LOW_FAN_RULE_LABELS[plat]}低粉爆款配置必须为对象')
        merged = dict(base[plat])
        for field, val in cfg.items():
            if field not in _LOW_FAN_LIMITS:
                raise ValueError(f'未知的低粉爆款配置字段：{field}')
            lo, hi, label, is_int = _LOW_FAN_LIMITS[field]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise ValueError(f'{LOW_FAN_RULE_LABELS[plat]}{label}必须为有效数字')
            if is_int:
                if int(val) != val:
                    raise ValueError(f'{LOW_FAN_RULE_LABELS[plat]}{label}必须为整数')
                ival = int(val)
                if not (int(lo) <= ival <= int(hi)):
                    raise ValueError(f'{LOW_FAN_RULE_LABELS[plat]}{label}须为 {int(lo)} 至 {int(hi)}')
                merged[field] = ival
            else:
                fval = round(float(val), 4)
                if not (float(lo) <= fval <= float(hi)):
                    raise ValueError(f'{LOW_FAN_RULE_LABELS[plat]}{label}须为 {lo:g} 至 {hi:g}')
                merged[field] = fval
        base[plat] = merged
    return base

# Disjoint bidirectional domain synonym groups so colloquial high-engagement titles
# (e.g. "50岁父母保险" for "老人保险", "宝宝保险/少儿医疗险" for "婴儿商业保险") are matched rather than dropped,
# while specific product queries (e.g. "重疾险", "百万医疗险") stay focused on their own product family.
_AUDIENCE_ELDERLY: tuple[str, ...] = (
    '老人', '老年人', '老年', '父母', '爸妈', '长辈', '妈妈', '爸爸',
    '银发', '中老年', '50岁', '55岁', '60岁', '65岁', '70岁', '养老',
)
_AUDIENCE_CHILD: tuple[str, ...] = (
    '孩子', '小孩', '宝宝', '小宝宝', '少儿', '儿童', '新生儿', '婴儿', '婴幼儿',
    '幼儿', '幼童', '小朋友', '娃', '小娃', '有娃', '有娃家庭', '宝妈', '宝爸', '新手爸妈',
    '家长', '满月', '刚出生', '儿子', '女儿', '子女', '一家三口', '学生',
)
_AUDIENCE_GROUPS: tuple[tuple[str, ...], ...] = (_AUDIENCE_ELDERLY, _AUDIENCE_CHILD)

_INSURANCE_MEDICAL: tuple[str, ...] = (
    '百万医疗险', '百万医疗', '长期医疗险', '长期医疗', '商业医疗险', '高端医疗险', '中端医疗险', '小额医疗险',
    '医疗险', '中端医疗', '高端医疗', '小额医疗', '门诊险', '防癌医疗',
    '尊享e生', '众民保', '好医保', '蓝医保', '金医保', '长相安', '星相守', 'e生保', '医享无忧',
)
_INSURANCE_CRITICAL: tuple[str, ...] = (
    '少儿重疾险', '成人重疾险', '重疾险', '少儿重疾', '重疾', '重大疾病险', '重大疾病', '大病险',
    '超级玛丽', '达尔文', '守卫者', '小青龙', '大黄蜂', '青云卫', '慧馨安', '完美人生',
)
_INSURANCE_ACCIDENT: tuple[str, ...] = (
    '少儿意外险', '儿童意外险', '成人意外险', '老人意外险', '综合意外险', '意外伤害险', '意外险', '意外保障', '意外医疗',
    '大护甲', '小蜜蜂', '青龙卫', '小神童', '孝心安',
)
_INSURANCE_CANCER: tuple[str, ...] = ('防癌医疗险', '防癌医疗', '防癌险')
_INSURANCE_SAVINGS: tuple[str, ...] = (
    '增额终身寿险', '增额终身寿', '增额寿', '养老年金险', '养老年金',
    '年金险', '储蓄险', '教育金', '分红险', '养老险',
    '星海赢家', '快享福', '福满佳', '一生中意', '鑫玺越',
)
_INSURANCE_LIFE: tuple[str, ...] = ('定期寿险', '终身寿险', '寿险', '大麦', '定海柱', '擎天柱')
_INSURANCE_TAX: tuple[str, ...] = (
    '税优健康险', '税优医疗险', '税优护理险', '税优重疾险', '税优险', '税优商业健康险', '岁岁享',
)

# Known specific commercial insurance product lines (normalized lowercase for matching & product-mode detection).
KNOWN_PRODUCT_TERMS: tuple[str, ...] = tuple(sorted({
    '尊享e生', '众民保', '好医保', '蓝医保', '金医保', '长相安', '星相守', 'e生保', '医享无忧',
    '平安e生保', '众安尊享e生', '太平洋蓝医保', '人保金医保', '支付宝好医保',
    '超级玛丽', '达尔文', '守卫者', '小青龙', '大黄蜂', '青云卫', '慧馨安', '完美人生',
    '大护甲', '小蜜蜂', '小神童', '孝心安', '定海柱', '大麦', '擎天柱',
    '岁岁享', '星海赢家', '快享福', '福满佳', '一生中意', '鑫玺越',
}, key=len, reverse=True))

_PRODUCT_EDITION_TOKEN_RE = re.compile(r'^(?:20\d{2}版?|plus|pro|max|mini|\d+号|\d+版|版|升级版|旗舰版|经典版)$', re.I)
_MIXED_PRODUCT_RE = re.compile(r'(?:[\u4e00-\u9fff]+[a-z][\u4e00-\u9fff]+|[\u4e00-\u9fff]{2,}(?:plus|pro|max|\d{1,2}号|20\d{2}版?))', re.I)
_INSURANCE_SUBTYPE_GROUPS: tuple[tuple[str, ...], ...] = (
    _INSURANCE_MEDICAL,
    _INSURANCE_CRITICAL,
    _INSURANCE_ACCIDENT,
    _INSURANCE_CANCER,
    _INSURANCE_SAVINGS,
    _INSURANCE_LIFE,
    _INSURANCE_TAX,
)

# Generic adult / salaried / household modifiers that creators often omit from titles
# when the query already names a highly specific insurance product (e.g. 税优健康险 / 个人养老金).
_SOFT_ADULT_PREFIXES: frozenset[str] = frozenset({
    '工薪族', '工薪', '工薪家庭', '上班族', '上班', '打工人', '职场人', '职场',
    '白领', '中产', '普通人', '普通家庭', '家庭', '成人', '成年人', '年轻人',
})

_TAX_BENEFIT_TERMS: tuple[str, ...] = ('抵扣', '抵税', '节税', '退税', '减税', '免税', '省税', '个税抵扣')

_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    _AUDIENCE_ELDERLY,
    _AUDIENCE_CHILD,
    *_INSURANCE_SUBTYPE_GROUPS,
    _TAX_BENEFIT_TERMS,
    ('工薪族', '工薪', '上班族', '打工人', '职场人', '白领'),
    ('退休', '养老金', '退休金', '社保'),
    ('获客', '引流', '拓客', '成交', '客源', '找客户'),
    ('创业', '副业', '生意', '变现', '摆摊', '实体'),
)

# One-way umbrella expansion: broad terms ("保险", "商业保险", "商保") match specific life/health subtypes,
# without diluting specific queries ("百万医疗险", "重疾险") and never matching car insurance ("车险").
_BROAD_INSURANCE_TARGETS: tuple[str, ...] = (
    '商业保险', '商保', '保险', '医疗险', '百万医疗险', '百万医疗', '长期医疗', '长期医疗险',
    '重疾险', '重疾', '意外险', '寿险', '年金险', '养老险', '防癌险', '增额寿', '增额终身寿',
    '税优健康险', '税优医疗险', '税优护理险', '税优险', '个人养老金',
    '惠民保', '长护险', '学平险', '失能险', '护理险', '尊享e生', '众民保', '好医保', '蓝医保', '金医保', '长相安', 'e生保',
    '投保', '保单', '理赔', '保障',
)
_BROAD_SYNONYMS: dict[str, tuple[str, ...]] = {
    '保险': _BROAD_INSURANCE_TARGETS,
    '商业保险': _BROAD_INSURANCE_TARGETS,
    '商保': _BROAD_INSURANCE_TARGETS,
}

# Longest-match Chinese domain vocabulary so multi-char terms like "工薪族税优健康险", "新生儿百万医疗险",
# or "家庭税优险抵扣" segment cleanly into semantic words instead of broken 2/3-char slices ("族税优", "险抵扣").
# Intentionally keeps "个人养老金" segmented as ["个人", "养老金"] so plain "养老金上调" stays caught as drift.
_DOMAIN_TERMS: tuple[str, ...] = tuple(sorted({
    '税优商业健康险', '增额终身寿险', '增额终身寿',
    '税优健康险', '税优医疗险', '税优护理险', '税优重疾险',
    '百万医疗险', '长期医疗险', '商业医疗险', '高端医疗险', '中端医疗险', '小额医疗险', '意外医疗险',
    '少儿重疾险', '成人重疾险', '少儿意外险', '儿童意外险', '成人意外险', '老人意外险', '综合意外险', '意外伤害险',
    '防癌医疗险', '养老年金险', '重大疾病险', '商业养老险',
    '商业保险', '百万医疗', '长期医疗', '中端医疗', '高端医疗', '小额医疗', '防癌医疗',
    '少儿重疾', '重大疾病', '定期寿险', '终身寿险', '养老年金', '健康告知', '带病投保',
    '意外保障', '意外医疗', '新手爸妈', '全屋定制', '私域流量', '企业服务', '排行榜',
    '有娃家庭', '工薪家庭', '普通家庭', '一家三口', '个税抵扣', '幼小衔接', '分离焦虑',
    '新生儿', '婴幼儿', '小宝宝', '小朋友', '中老年', '老年人', '刚出生', '幼儿园',
    '工薪族', '上班族', '打工人', '职场人', '普通人', '年轻人', '成年人', '免赔额', '等待期', '高血压', '糖尿病',
    '税优险', '岁岁享', '门诊险',
    '尊享e生', '众民保', '长相安', '星相守', 'e生保', '医享无忧',
    '超级玛丽', '达尔文', '守卫者', '小青龙', '大黄蜂', '青云卫', '慧馨安', '完美人生',
    '大护甲', '小蜜蜂', '小神童', '孝心安', '定海柱', '大麦', '擎天柱',
    '星海赢家', '快享福', '福满佳', '一生中意', '鑫玺越',
    '中高端', '家庭版', '既往症', '外购药', '续保规则', '续保', '费率', '拒赔',
    '众安', '平安', '太平洋', '人保', '国寿', '泰康', '复星联合',
    '医疗险', '重疾险', '意外险', '防癌险', '年金险', '养老险', '增额寿', '储蓄险', '分红险',
    '教育金', '惠民保', '长护险', '学平险', '失能险', '护理险', '好医保', '蓝医保', '金医保',
    '健康险', '大病险', '养老金', '退休金', '交强险', '车损险', '三者险', '医保卡', '社保卡',
    '轻创业', '短视频', '汽车保险',
    '婴儿', '宝宝', '少儿', '儿童', '孩子', '小孩', '幼儿', '幼童', '小娃', '有娃', '宝妈', '宝爸', '家长', '满月', '子女',
    '入园', '择园', '托班', '托育', '早教', '学前', '择校',
    '老人', '父母', '爸妈', '长辈', '银发', '家庭', '成人', '个人', '工薪', '上班', '职场', '白领', '中产', '退休', '养老',
    '税优', '个税', '抵扣', '抵税', '节税', '退税', '减税', '免税', '省税', '报税', '汇算',
    '结节', '三高', '保费', '保额',
    '保险', '商保', '重疾', '寿险', '车险', '核保', '理赔', '保单', '投保', '保障', '社保', '医保',
    '获客', '引流', '拓客', '创业', '副业', '咨询', '服务', '财税', '装修', '家装', '私域', '直播',
    '选购', '避坑', '防坑', '踩坑', '搭配', '配置', '方案', '攻略', '测评', '对比',
    '推荐', '指南', '清单', '科普', '解析', '顺序', '排行', '必看', '技巧', '方法', '干货', '教程', '全套', '合集', '规划',
}, key=len, reverse=True))

# Non-mandatory search-intent modifiers: stripped from required core parts when substantive domain parts exist.
_OPTIONAL_MODIFIERS: frozenset[str] = frozenset({
    '选购', '避坑', '防坑', '踩坑', '搭配', '配置', '方案', '攻略', '测评', '对比',
    '推荐', '指南', '清单', '科普', '解析', '顺序', '排行', '排行榜', '必看', '技巧',
    '方法', '干货', '教程', '全套', '合集', '规划',
})


def _part_variants(part: str) -> tuple[str, ...]:
    if part in _BROAD_SYNONYMS:
        return _BROAD_SYNONYMS[part]
    variants = [part]
    for group in _SYNONYM_GROUPS:
        if part in group:
            variants.extend(group)
    return tuple(dict.fromkeys(variants))


def _part_in_text(part: str, compact_text: str) -> bool:
    return any(v in compact_text for v in _part_variants(part))


def _is_audience_part(part: str) -> bool:
    return any(part in group for group in _AUDIENCE_GROUPS)


def _is_insurance_subtype_part(part: str) -> bool:
    return any(part in group for group in _INSURANCE_SUBTYPE_GROUPS)

PLATFORMS = {'douyin': '抖音', 'xiaohongshu': '小红书', 'wechat_channels': '视频号'}
DEFAULT_PUBLISH_TIMES = {'douyin': '180', 'xiaohongshu': '0', 'wechat_channels': '180'}
NATIVE_PUBLISH_TIMES = {'0', '1', '7', '180'}
XHS_SEARCH = '/api/v1/xiaohongshu/app_v2/search_notes'
XHS_SEARCH_SUGGEST = '/api/v1/xiaohongshu/web_v3/fetch_search_suggest'
XHS_COMMENTS = '/api/v1/xiaohongshu/app_v2/get_note_comments'
WX_SEARCH = '/api/v1/wechat_search/v2/fetch_search_videos'
WX_DETAIL = '/api/v1/wechat_channels/v2/fetch_video_detail'
WX_COMMENTS = '/api/v1/wechat_channels/v2/fetch_video_comments'


def text(value):
    return html.unescape(re.sub(r'<[^>]*>', '', str(value or '')))


def num(value):
    if value is None or value == '':
        return None
    try:
        s = str(value).strip().replace(',', '').replace(' ', '')
        # Strip trailing/leading approximation signs such as XHS "1万+" / "10+"
        s = s.rstrip('+').strip()
        if not s:
            return None
        lower = s.lower()
        if lower.endswith('亿'):
            return max(0, int(float(s[:-1]) * 100_000_000))
        if lower.endswith('万') or lower.endswith('w'):
            return max(0, int(float(s[:-1]) * 10_000))
        if lower.endswith('千') or lower.endswith('k'):
            return max(0, int(float(s[:-1]) * 1_000))
        return max(0, int(float(s)))
    except (ValueError, TypeError, OverflowError):
        return None


def timestamp(value):
    n=num(value)
    return n // 1000 if n and n > 10**12 else n


def envelope(data, fields):
    for _ in range(3):
        if not isinstance(data, dict) or data.get('success') is False or data.get('code', 0) not in (0,200):
            raise IntegrationError('平台返回错误或未知响应结构，未自动重试')
        if any(k in data for k in fields):
            return data
        data=data.get('data')
    raise IntegrationError('平台列表响应结构无效，已停止')


def listing(data, key):
    items=data.get(key)
    if not isinstance(items,list):
        raise IntegrationError('平台列表格式无效，已停止')
    return [x for x in items if isinstance(x,dict)]


def resolve_publish_time(platform, publish_time):
    raw = DEFAULT_PUBLISH_TIMES[platform] if publish_time == 'platform_default' else str(publish_time or '0').strip()
    if raw == '0':
        return '0', None
    days = int(raw)
    if days <= 1:
        bucket = '1'
    elif days <= 7:
        bucket = '7'
    elif days <= 180:
        bucket = '180'
    else:
        bucket = '0'
    # Native platform buckets (0/1/7/180) are filtered directly by upstream; custom ranges
    # like 30 days (最近一个月) or user-entered days fetch the enclosing bucket and apply exact local cutoff.
    cutoff_days = None if raw in NATIVE_PUBLISH_TIMES else days
    return bucket, cutoff_days


def _parse_xhs_time_text(raw_text) -> int | None:
    """Parse XHS card relative/short date labels (e.g. '3天前', '昨天', '12-10', '2026-11-20')."""
    if raw_text is None:
        return None
    s = str(raw_text).strip()
    if not s:
        return None
    if s.isdigit():
        return timestamp(s)
    # Strip trailing IP-location suffixes like "3天前 广东" or "编辑于 12-10"
    s = re.sub(r'^(?:发布于|编辑于)\s*', '', s).strip()
    token = s.split()[0] if s.split() else s
    now_dt = datetime.now(SHANGHAI_TZ)
    now_ts = int(now_dt.timestamp())
    if token == '刚刚' or token.endswith('秒前'):
        return now_ts
    m_min = re.match(r'^(\d+)\s*分钟前', token)
    if m_min:
        return now_ts - int(m_min.group(1)) * 60
    m_hr = re.match(r'^(\d+)\s*小时前', token)
    if m_hr:
        return now_ts - int(m_hr.group(1)) * 3600
    if token.startswith('今天'):
        return now_ts - 3600
    if token.startswith('昨天'):
        return now_ts - 86400
    if token.startswith('前天'):
        return now_ts - 2 * 86400
    m_day = re.match(r'^(\d+)\s*天前', token)
    if m_day:
        return now_ts - int(m_day.group(1)) * 86400
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%Y/%m/%d'):
        try:
            dt = datetime.strptime(token, fmt).replace(tzinfo=SHANGHAI_TZ)
            return int(dt.astimezone(timezone.utc).timestamp())
        except ValueError:
            continue
    m_md = re.match(r'^(\d{1,2})-(\d{1,2})$', token)
    if m_md:
        month_i, day_i = int(m_md.group(1)), int(m_md.group(2))
        for yr in (now_dt.year, now_dt.year - 1):
            try:
                cand = datetime(yr, month_i, day_i, 12, 0, tzinfo=SHANGHAI_TZ)
                if cand <= now_dt:
                    return int(cand.astimezone(timezone.utc).timestamp())
            except ValueError:
                break
    return None


def _xhs_published_at(note: dict) -> int | None:
    if not isinstance(note, dict):
        return None
    direct = timestamp(
        note.get('timestamp')
        or note.get('time')
        or note.get('create_time')
        or note.get('update_time')
        or note.get('last_update_time')
    )
    if direct:
        return direct
    for key in ('publish_time', 'date', 'time_desc'):
        parsed = _parse_xhs_time_text(note.get(key))
        if parsed:
            return parsed
    tags = note.get('corner_tag_info')
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, dict):
                parsed = _parse_xhs_time_text(tag.get('text'))
                if parsed:
                    return parsed
    return None


def raw_published_at(platform, raw):
    if not isinstance(raw, dict):
        return None
    if platform == 'douyin':
        if raw.get('_v3_item'):
            return _parse_v3_time(raw.get('createTime'))
        return timestamp(raw.get('create_time'))
    if platform == 'xiaohongshu':
        note = raw.get('note_card') or raw.get('note') or raw
        if not isinstance(note, dict):
            return None
        return _xhs_published_at(note)
    return timestamp(raw.get('create_time') or raw.get('publish_time'))


def _parse_v3_time(raw_ts):
    if raw_ts is None or raw_ts == '':
        return None
    if isinstance(raw_ts, (int, float)):
        return timestamp(raw_ts)
    s = str(raw_ts).strip()
    if s.isdigit():
        return timestamp(s)
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=SHANGHAI_TZ)
            return int(dt.astimezone(timezone.utc).timestamp())
        except ValueError:
            continue
    return None


def raw_searchable_text(platform, raw):
    if not isinstance(raw, dict):
        return ''
    parts = []
    if platform == 'douyin':
        if raw.get('_v3_item'):
            parts.append(text(raw.get('title')))
            return ' '.join(p for p in parts if p).strip()
        parts.append(text(raw.get('desc')))
        for extra in raw.get('text_extra') or []:
            if isinstance(extra, dict) and extra.get('hashtag_name'):
                parts.append(text(extra.get('hashtag_name')))
        seo = raw.get('seo_info')
        if isinstance(seo, dict) and seo.get('ocr_content'):
            parts.append(text(seo.get('ocr_content')))
    elif platform == 'xiaohongshu':
        note = raw.get('note_card') or raw.get('note') or raw
        if isinstance(note, dict):
            parts.append(text(note.get('display_title') or note.get('title')))
            parts.append(text(note.get('desc')))
            for tag in note.get('tag_list') or []:
                if isinstance(tag, dict) and tag.get('name'):
                    parts.append(text(tag.get('name')))
    else:
        parts.append(text(raw.get('title')))
        parts.append(text(raw.get('desc')))
    return ' '.join(p for p in parts if p).strip()


def _normalize_match_text(value):
    return re.sub(r'[\s#＃【】\[\]()（）「」『』《》“”"\'、，,。！？!?：:；;·\-—_]+', '', str(value or '')).lower()


_QUERY_FILLER_RE = re.compile(
    r'(?:'
    r'怎么买|如何买|怎么选|如何选|怎么配|如何配|怎么挑|如何挑|怎么交|如何交|'
    r'怎么领|如何领|怎么算|如何算|怎么查|如何查|怎么办|如何办|怎么做|如何做|'
    r'怎么样|好不好|值不值得买|值不值得|值得买吗|值得买|靠谱吗|划算吗|最划算|'
    r'要不要买|要不要|需不需要|需要吗|有什么用|是什么|为什么|有哪些|哪家好|哪个好|哪款好|'
    r'怎么|如何|怎样|什么|哪些|哪里|哪个|哪家|哪款|'
    r'给|帮|替|吗|呢|啊|吧'
    r'|买(?=保险|医疗险|重疾险|意外险|寿险|年金险|养老险|社保|学平险|惠民保)'
    r'|的(?=[\u4e00-\u9fff])'
    r')'
)


def _fallback_split_cjk(span):
    if not span:
        return []
    if len(span) <= 3:
        return [span]
    if len(span) <= 5:
        return [span[:2], span[2:]]
    parts = [span[i:i + 2] for i in range(0, len(span) - 1, 2)]
    if len(span) % 2 == 1:
        parts[-1] = span[-3:]
    return parts


def _split_cjk_run_with_dict(run):
    if not run:
        return []
    out = []
    buf = []
    i = 0
    n = len(run)
    while i < n:
        matched_term = None
        for term in _DOMAIN_TERMS:
            if run.startswith(term, i):
                matched_term = term
                break
        if matched_term:
            if buf:
                out.extend(_fallback_split_cjk(''.join(buf)))
                buf = []
            out.append(matched_term)
            i += len(matched_term)
        else:
            buf.append(run[i])
            i += 1
    if buf:
        out.extend(_fallback_split_cjk(''.join(buf)))
    return out


def is_specific_product_keyword(keyword: str) -> bool:
    """Return True when the query targets a concrete commercial product/model (e.g. 尊享e生, 蓝医保2026, 超级玛丽18号)."""
    compact = _normalize_match_text(keyword)
    if not compact:
        return False
    if any(prod in compact for prod in KNOWN_PRODUCT_TERMS):
        return True
    if _MIXED_PRODUCT_RE.search(compact):
        return True
    return False


def _split_cjk_chunk(chunk):
    if not chunk:
        return []
    # Keep known mixed-script product tokens (e.g. 尊享e生, e生保) intact instead of fragmenting around ASCII letters.
    low = chunk.lower()
    mixed_terms = tuple(t for t in _DOMAIN_TERMS if any('a' <= ch <= 'z' for ch in t))
    out = []
    pos = 0
    buf_start = 0
    n = len(low)

    def flush_plain(sub: str):
        if not sub:
            return
        segments = re.findall(r'\d+岁|[a-z0-9]+|[\u4e00-\u9fff]+', sub)
        if not segments:
            out.append(sub)
            return
        for seg in segments:
            if re.fullmatch(r'[\u4e00-\u9fff]+', seg):
                out.extend(_split_cjk_run_with_dict(seg))
            else:
                out.append(seg)

    while pos < n:
        hit = None
        for term in mixed_terms:
            if low.startswith(term, pos):
                hit = term
                break
        if hit:
            flush_plain(low[buf_start:pos])
            out.append(hit)
            pos += len(hit)
            buf_start = pos
        else:
            pos += 1
    flush_plain(low[buf_start:])
    return out


def _dedup_synonym_parts(parts):
    """Avoid requiring multiple tokens from the same synonym group (e.g. 50岁 + 父母)."""
    out = []
    seen_groups = set()
    has_broad_ins = False
    for p in parts:
        if not p:
            continue
        if p in _BROAD_SYNONYMS:
            if has_broad_ins:
                continue
            has_broad_ins = True
            out.append(p)
            continue
        group_idx = None
        for idx, group in enumerate(_SYNONYM_GROUPS):
            if p in group:
                group_idx = idx
                break
        if group_idx is not None:
            if group_idx in seen_groups:
                continue
            seen_groups.add(group_idx)
        if p not in out:
            out.append(p)
    return out


def _keyword_parts(keyword):
    raw = str(keyword or '').strip()
    if not raw:
        return [], False
    tokens = [t for t in re.split(r'[\s、，,/+|]+', raw) if t]
    is_multi_token = len(tokens) > 1
    parts = []
    for token in tokens:
        compact = _normalize_match_text(token)
        if not compact:
            continue
        stripped = [seg for seg in _QUERY_FILLER_RE.split(compact) if seg]
        if not stripped:
            parts.append(compact)
            continue
        for seg in stripped:
            parts.extend(_split_cjk_chunk(seg))
    parts = _dedup_synonym_parts(parts)
    substantive = [p for p in parts if p not in _OPTIONAL_MODIFIERS]
    if substantive:
        parts = substantive
    if not parts:
        compact = _normalize_match_text(raw)
        return ([compact] if compact else []), is_multi_token
    return parts, is_multi_token


def _keyword_hit_ratio(keyword, candidate_text) -> float:
    compact_kw = _normalize_match_text(keyword)
    compact_text = _normalize_match_text(candidate_text)
    if not compact_kw or not compact_text:
        return 0.0
    if compact_kw in compact_text:
        return 1.0
    parts, _ = _keyword_parts(keyword)
    if not parts:
        return 0.0
    hits = sum(1 for p in parts if _part_in_text(p, compact_text))
    return hits / len(parts)


def keyword_matches_text(keyword, candidate_text):
    compact_kw = _normalize_match_text(keyword)
    compact_text = _normalize_match_text(candidate_text)
    if not compact_kw or not compact_text:
        return False
    if compact_kw in compact_text:
        return True
    parts, is_multi_token = _keyword_parts(keyword)
    if len(parts) <= 1:
        return _part_in_text(parts[0] if parts else compact_kw, compact_text)

    # Specialized tax-advantaged insurance queries (e.g. 工薪族税优健康险 / 家庭税优险抵扣 / 有娃家庭税优险):
    # creators almost always put 税优健康险/税优险 in titles without repeating 工薪族/上班族/家庭 literally.
    tax_parts = [p for p in parts if p in _INSURANCE_TAX]
    if tax_parts:
        matched_tax = any(_part_in_text(p, compact_text) for p in tax_parts) or (
            '税优' in compact_text
            and any(
                k in compact_text
                for k in ('健康险', '医疗险', '护理险', '重疾险', '保险', '商保', *_TAX_BENEFIT_TERMS)
            )
        )
        if not matched_tax:
            return False
        # Guard against opposite-audience mismatch (e.g. child tax-insurance query vs elderly-only video)
        if any(p in _AUDIENCE_CHILD for p in parts) and any(t in compact_text for t in _AUDIENCE_ELDERLY) and not any(t in compact_text for t in _AUDIENCE_CHILD):
            return False
        if any(p in _AUDIENCE_ELDERLY for p in parts) and any(t in compact_text for t in _AUDIENCE_CHILD) and not any(t in compact_text for t in _AUDIENCE_ELDERLY):
            return False
        return True

    # Compound "个人养老金" with optional adult prefix (e.g. 上班族个人养老金):
    # MUST match both 个人 and 养老金 (so plain 养老金上调 is still blocked), without requiring literal 上班族.
    if '个人' in parts and '养老金' in parts:
        return ('个人' in compact_text and '养老金' in compact_text) or ('个人养老' in compact_text)

    # When a query pairs a soft adult/salaried prefix (e.g. 工薪族/上班族/家庭) with a specific insurance subtype
    # (e.g. 百万医疗险/重疾险/增额终身寿), matching the specific subtype is sufficient (with higher hit ratio ranked first).
    subtype_parts = [p for p in parts if _is_insurance_subtype_part(p)]
    audience_parts = [p for p in parts if _is_audience_part(p)]
    non_soft_parts = [p for p in parts if p not in _SOFT_ADULT_PREFIXES]
    if subtype_parts and not audience_parts and non_soft_parts and len(non_soft_parts) < len(parts):
        return all(_part_in_text(p, compact_text) for p in non_soft_parts)

    # Specific product name + trailing year/edition suffix (e.g. 尊享e生2026 / 蓝医保2026版):
    # matching the exact product name satisfies relevance while exact edition hits still rank higher via _keyword_hit_ratio.
    product_parts = [p for p in parts if p in KNOWN_PRODUCT_TERMS]
    if product_parts:
        non_edition_parts = [p for p in parts if not _PRODUCT_EDITION_TOKEN_RE.fullmatch(p)]
        if non_edition_parts and len(non_edition_parts) < len(parts):
            return all(_part_in_text(p, compact_text) for p in non_edition_parts)

    if len(parts) == 2:
        return all(_part_in_text(p, compact_text) for p in parts)
    # 3+ substantive parts:
    # 1) Any audience part (老人/父母 or 孩子/宝宝/婴儿/儿童) is mandatory so child queries never match elderly videos.
    if audience_parts and not all(_part_in_text(p, compact_text) for p in audience_parts):
        return False
    other_parts = [p for p in parts if p not in audience_parts]
    # 2) When multiple specific insurance subtypes are listed together (e.g. "儿童意外险医疗险搭配" -> 意外险 + 医疗险),
    #    matching the audience plus at least one of the listed insurance subtypes counts as a valid hit.
    if audience_parts and len(other_parts) >= 2 and all(_is_insurance_subtype_part(p) for p in other_parts):
        return any(_part_in_text(p, compact_text) for p in other_parts)
    hits = sum(1 for p in parts if _part_in_text(p, compact_text))
    if is_multi_token:
        required = max(2, (len(parts) * 3 + 3) // 4)
        return hits >= required
    required = max(2, (len(parts) * 2 + 2) // 3)
    return hits >= required


def keyword_is_partial_drift(keyword, candidate_text):
    """Detect split-word drift on narrow compound terms (e.g. 个人养老金 -> only 养老金 without 个人)."""
    if keyword_matches_text(keyword, candidate_text):
        return False
    compact_text = _normalize_match_text(candidate_text)
    if not compact_text:
        return False
    parts, is_multi_token = _keyword_parts(keyword)
    if len(parts) < 2:
        return False
    # Measure cleaned core length (after stripping question fillers like 怎么买/如何/给),
    # so conversational queries like 老人怎么买保险 (core: 老人+保险, len=4) are never over-pruned,
    # while narrow 5+ char compounds (个人养老金, 税优健康险, 百万医疗险, 增额终身寿) stay protected.
    core_len = sum(len(p) for p in parts)
    if not is_multi_token and core_len < 5:
        return False
    hits = [p for p in parts if _part_in_text(p, compact_text)]
    return 0 < len(hits) < len(parts)


def _raw_engagement_fields(platform, raw) -> tuple[bool, int, int | None, int | None, int | None]:
    """Return (has_known_stats, score, likes_opt, comments_opt, collects_opt), preserving None when a field is omitted."""
    if not isinstance(raw, dict):
        return False, 0, None, None, None
    if platform == 'douyin':
        if raw.get('_v3_item'):
            likes = num(raw.get('likes'))
            if likes is None:
                return False, 0, None, None, None
            return True, likes, likes, None, None
        stats = raw.get('statistics') or {}
        if not isinstance(stats, dict) or not stats:
            return False, 0, None, None, None
        likes = num(stats.get('digg_count'))
        cmts = num(stats.get('comment_count'))
        collects = num(stats.get('collect_count'))
    elif platform == 'xiaohongshu':
        note = raw.get('note_card') or raw.get('note') or raw
        if not isinstance(note, dict):
            return False, 0, None, None, None
        stats = note.get('interact_info') or note
        if not isinstance(stats, dict):
            return False, 0, None, None, None
        likes = num(stats.get('liked_count', stats.get('likes')))
        cmts = num(stats.get('comment_count', stats.get('comments_count')))
        collects = num(stats.get('collected_count'))
    else:
        likes = num(raw.get('like_count') if raw.get('like_count') is not None else raw.get('likeCount'))
        cmts = num(raw.get('comment_count') if raw.get('comment_count') is not None else raw.get('commentCount'))
        collects = num(raw.get('fav_count') if raw.get('fav_count') is not None else raw.get('favCount'))
    known = any(v is not None for v in (likes, cmts, collects))
    if not known:
        return False, 0, None, None, None
    score = (likes or 0) + (cmts or 0) * 3 + (collects or 0)
    return True, score, likes, cmts, collects


def _raw_engagement(platform, raw):
    """Return (has_known_stats, score, likes, comments, collects) for ranking and filtering."""
    known, score, likes, cmts, collects = _raw_engagement_fields(platform, raw)
    if not known:
        return False, 0, 0, 0, 0
    return True, score, likes or 0, cmts or 0, collects or 0


def raw_author_followers(platform, raw) -> int | None:
    """Return known positive author follower count straight from the search item, or None if unavailable."""
    if not isinstance(raw, dict):
        return None
    if platform == 'douyin':
        if raw.get('_v3_item'):
            val = num(raw.get('fans'))
            return val if val and val > 0 else None
        author = raw.get('author') if isinstance(raw.get('author'), dict) else {}
        for cand in (author.get('follower_count'), author.get('mplatform_followers_count')):
            val = num(cand)
            if val and val > 0:
                return val
        return None
    if platform == 'xiaohongshu':
        note = raw.get('note_card') or raw.get('note') or raw
        user = (note.get('user') or note.get('user_info') or {}) if isinstance(note, dict) else {}
        if isinstance(user, dict):
            val = num(user.get('fans') or user.get('follower_count'))
            return val if val and val > 0 else None
        return None
    if platform == 'wechat_channels':
        contact = raw.get('contact') if isinstance(raw.get('contact'), dict) else {}
        for cand in (
            raw.get('fans_count'),
            raw.get('follower_count'),
            raw.get('fansCount'),
            contact.get('fansCount'),
            contact.get('fans_count'),
            contact.get('follower_count'),
        ):
            val = num(cand)
            if val and val > 0:
                return val
        return None
    return None


def effective_prefilter_thresholds(platform: str, opts: dict | None) -> tuple[int, int, int, float]:
    """Return (min_likes, min_comments, max_followers, min_like_fan_ratio) for the platform under current opts."""
    opts = opts or {}
    # Official Douyin low-fan viral direct search (`low_fan_v3`) already curates hits upstream.
    if platform == 'douyin' and str(opts.get('douyin_search_mode') or '') == 'low_fan_v3':
        return 0, 0, 0, 0.0
    min_likes = int(opts.get('filter_min_likes') or 0)
    min_comments = int(opts.get('filter_min_comments') or 0)
    max_followers = int(opts.get('filter_max_followers') or 0)
    min_ratio = 0.0
    low_fan_only = bool(opts.get('low_fan_only'))
    if low_fan_only:
        plat_rule = low_fan_rules_for({'low_fan_rules': opts.get('low_fan_rules')}).get(platform)
        if plat_rule:
            rule_min_likes = int(plat_rule['min_likes'])
            rule_min_comments = int(plat_rule['min_comments'])
            rule_max_followers = int(plat_rule['max_followers'])
            min_likes = max(min_likes, rule_min_likes)
            min_comments = max(min_comments, rule_min_comments)
            if max_followers > 0 and rule_max_followers > 0:
                max_followers = min(max_followers, rule_max_followers)
            else:
                max_followers = max_followers if max_followers > 0 else rule_max_followers
            min_ratio = float(plat_rule.get('min_like_fan_ratio') or 0.0)
    return min_likes, min_comments, max_followers, min_ratio


def raw_passes_prefilter(platform, raw, opts) -> bool:
    """Apply pre-admission engagement & low-fan viral filters BEFORE spending author/comment/transcript calls."""
    effective_min_likes, effective_min_comments, effective_max_followers, effective_min_ratio = effective_prefilter_thresholds(platform, opts)
    if not (effective_min_likes or effective_min_comments or effective_max_followers or effective_min_ratio > 0):
        return True

    is_v3_item = platform == 'douyin' and isinstance(raw, dict) and bool(raw.get('_v3_item'))
    if bool((opts or {}).get('low_fan_only')) and is_v3_item and raw.get('isLowFansButHot'):
        return True

    known, _score, likes_opt, cmts_opt, _collects_opt = _raw_engagement_fields(platform, raw)
    if known:
        if effective_min_likes > 0 and likes_opt is not None and likes_opt < effective_min_likes:
            return False
        # Do NOT reject search cards (especially Xiaohongshu search_notes / Douyin V3) when comment_count is omitted (None).
        if effective_min_comments > 0 and not is_v3_item and cmts_opt is not None and cmts_opt < effective_min_comments:
            return False

    fans = raw_author_followers(platform, raw)
    if effective_max_followers > 0 and fans is not None and fans > effective_max_followers:
        return False

    if effective_min_ratio > 0 and likes_opt is not None and fans is not None and fans > 0 and (likes_opt / fans) < effective_min_ratio:
        return False

    return True


def material_passes_prefilter(platform: str, material: dict | None, author: dict | None, opts: dict | None) -> bool:
    """Enforce per-platform engagement & low-fan viral thresholds after detail/profile resolution."""
    effective_min_likes, effective_min_comments, effective_max_followers, effective_min_ratio = effective_prefilter_thresholds(platform, opts)
    if not (effective_min_likes or effective_min_comments or effective_max_followers or effective_min_ratio > 0):
        return True

    mat = material or {}
    auth = author or {}
    v3_tags = mat.get('v3_tags') or []
    if bool((opts or {}).get('low_fan_only')) and '抖音官方低粉爆款' in v3_tags:
        return True

    likes = num(mat.get('likes'))
    if effective_min_likes > 0 and likes is not None and likes < effective_min_likes:
        return False

    cmts = num(mat.get('comments_count'))
    if effective_min_comments > 0 and cmts is not None and cmts < effective_min_comments:
        return False

    fans = num(auth.get('followers'))
    if effective_max_followers > 0 and fans is not None and fans > 0 and fans > effective_max_followers:
        return False

    if effective_min_ratio > 0 and likes is not None and fans is not None and fans > 0 and (likes / fans) < effective_min_ratio:
        return False

    return True


def filter_relevant_items(platform, keyword, items):
    """Keep ONLY keyword/synonym-matched items, dropping partial-drift and 0-hit off-topic noise
    (such as car insurance or parenting tips mixed in by upstream fuzzy search)."""
    if not items or not str(keyword or '').strip():
        return items
    matched: list[tuple[dict, float]] = []
    for raw in items:
        searchable = raw_searchable_text(platform, raw)
        if keyword_matches_text(keyword, searchable):
            matched.append((raw, _keyword_hit_ratio(keyword, searchable)))
        elif platform == 'wechat_channels' and not searchable:
            # WeChat Channels search cards can omit title/desc until WX_DETAIL resolves the item.
            matched.append((raw, 0.1))
    if not matched:
        return []
    if len(matched) == 1:
        return [matched[0][0]]
    analyzed = [
        (idx, raw, *_raw_engagement_fields(platform, raw), ratio)
        for idx, (raw, ratio) in enumerate(matched)
    ]
    is_v3 = any(platform == 'douyin' and isinstance(row[1], dict) and row[1].get('_v3_item') for row in analyzed)
    if is_v3:
        analyzed.sort(key=lambda row: (1 if row[1].get('isLowFansButHot') else 0, row[3], row[7], -row[0]), reverse=True)
        return [row[1] for row in analyzed]
    # Drop explicit zero-like or zero-comment rows when engaged candidates exist,
    # WITHOUT discarding high-like notes whose search cards omit comment_count (cmts_opt is None, e.g. XHS).
    engaged = [
        row for row in analyzed
        if row[2] and (row[4] or 0) > 0 and ((row[5] or 0) > 0 or row[5] is None)
    ]
    if engaged:
        unknown_stats = [row for row in analyzed if not row[2]]
        analyzed = engaged + unknown_stats
        def _rank_key(row):
            # row = (idx, raw, known, score, likes_opt, cmts_opt, collects_opt, ratio)
            known, score, likes_opt, cmts_opt, _col_opt, ratio = row[2], row[3], row[4], row[5], row[6], row[7]
            both_pos = 1 if (known and (likes_opt or 0) > 0 and (cmts_opt or 0) > 0) else 0
            likes_missing_cmt = 1 if (known and (likes_opt or 0) > 0 and cmts_opt is None) else 0
            tier = 3 if both_pos else (2 if likes_missing_cmt else (1 if known else 0))
            return (tier, score, ratio, -row[0])
        analyzed.sort(key=_rank_key, reverse=True)
    else:
        positive = [row for row in analyzed if row[2] and row[3] > 0]
        if positive:
            unknown_stats = [row for row in analyzed if not row[2]]
            analyzed = positive + unknown_stats
            analyzed.sort(key=lambda row: (1 if row[2] else 0, row[3], row[7], -row[0]), reverse=True)
    return [row[1] for row in analyzed]


def parse_search_suggestions(platform: str, payload: Any, *, seed: str = '', limit: int = 12) -> list[str]:
    """Extract clean autocomplete/related keyword strings from TikHub Douyin / Xiaohongshu suggest payloads."""
    if not isinstance(payload, dict):
        return []
    candidates: list[str] = []

    def add_str(val: Any):
        s = text(val).strip()
        s = re.sub(r'\s+', ' ', s)
        if not s or len(s) < 2 or len(s) > 36:
            return
        candidates.append(s)

    def walk(obj: Any, depth: int = 0):
        if depth > 4 or obj is None:
            return
        if isinstance(obj, str):
            add_str(obj)
            return
        if isinstance(obj, list):
            for item in obj[:30]:
                if isinstance(item, str):
                    add_str(item)
                elif isinstance(item, dict):
                    for k in ('content', 'words_content', 'word', 'text', 'query', 'keyword', 'title', 'name', 'search_word'):
                        if isinstance(item.get(k), str) and item.get(k).strip():
                            add_str(item[k])
                            break
                    else:
                        wr = item.get('word_record')
                        if isinstance(wr, dict) and isinstance(wr.get('words_content'), str):
                            add_str(wr['words_content'])
            return
        if isinstance(obj, dict):
            for list_key in ('words', 'sug_list', 'sug_items', 'queries', 'suggestions', 'items', 'list', 'search_sug_list'):
                if list_key in obj and isinstance(obj[list_key], list):
                    walk(obj[list_key], depth + 1)
            if 'data' in obj and isinstance(obj['data'], (dict, list)):
                walk(obj['data'], depth + 1)

    walk(payload)
    seed_norm = _normalize_match_text(seed)
    seen: set[str] = set()
    out: list[str] = []
    for cand in candidates:
        norm = _normalize_match_text(cand)
        if not norm or norm == seed_norm or norm in seen:
            continue
        seen.add(norm)
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def _extract_douyin_awemes(data):
    """Extract video aweme_info objects from both general_search_v1 and video_search_v1 cards."""
    entries = listing(data, 'data')
    items = []
    seen = set()

    def add_aweme(info):
        if not isinstance(info, dict):
            return
        aid = str(info.get('aweme_id') or '')
        if not aid or aid in seen:
            return
        # Skip pure image/article cards when video-only is requested
        if info.get('aweme_type') == 68 and not info.get('video'):
            return
        seen.add(aid)
        items.append(info)

    for card in entries:
        add_aweme(card.get('aweme_info'))
        for sub in card.get('sub_card_list') or []:
            if isinstance(sub, dict):
                add_aweme(sub.get('aweme_info'))
        for aweme in card.get('aweme_list') or []:
            add_aweme(aweme)
    return items


def _douyin_v3_date_type(publish_time_opt: str) -> int:
    raw = str(publish_time_opt or '0').strip()
    if raw in ('0', 'platform_default', '180'):
        return 0
    if raw.isdigit():
        days = int(raw)
        if days <= 3:
            return 3
        if days <= 7:
            return 7
        if days <= 30:
            return 30
    return 0


def search(request, platform, keyword, opts, page, state):
    publish_time, _ = resolve_publish_time(platform, opts['publish_time'])
    sort_raw = str(opts.get('sort_type') or '0')
    dur_raw = str(opts.get('duration_filter') or 'all')
    if platform == 'douyin':
        dy_mode = str(opts.get('douyin_search_mode') or 'general')
        if dy_mode == 'low_fan_v3':
            date_type = _douyin_v3_date_type(opts.get('publish_time', '30'))
            label_type = int(opts.get('douyin_label_type') if opts.get('douyin_label_type') is not None else 1)
            dur_type = {'all': 0, 'short': 6, 'medium': 7, 'long': 9}.get(dur_raw, 0)
            data = request(
                tikhub.VIDEO_SEARCH_V3,
                body={
                    'query': keyword,
                    'date_type': date_type,
                    'label_type': label_type,
                    'duration_type': dur_type,
                },
            )
            raw_list = data.get('data') if isinstance(data, dict) else []
            if not isinstance(raw_list, list):
                raw_list = []
            items = [{**item, '_v3_item': True} for item in raw_list if isinstance(item, dict) and item.get('itemId')]
            return items, False, {}

        if page > 1 and not state.get('search_id'):
            raise IntegrationError('抖音未返回翻页所需的搜索 ID，已保留已采集数据')
        dy_sort = sort_raw if sort_raw in ('0', '1', '2') else '1'
        dy_dur = {'all': '0', 'short': '0-1', 'medium': '1-5', 'long': '5-10000'}.get(dur_raw, '0')
        endpoint = tikhub.VIDEO_SEARCH if dy_mode == 'video' else tikhub.SEARCH
        content_type = '0' if dy_mode == 'video' else '1'
        data = request(
            endpoint,
            body={
                'keyword': keyword,
                'cursor': state.get('cursor', 0),
                'search_id': state.get('search_id', ''),
                'backtrace': state.get('backtrace', ''),
                'sort_type': dy_sort,
                'publish_time': publish_time,
                'filter_duration': dy_dur,
                'content_type': content_type,
            },
        )
        items = _extract_douyin_awemes(data)
        log = data.get('log_pb')
        log = log if isinstance(log, dict) else {}
        search_id = data.get('search_id') or log.get('search_id') or log.get('impr_id') or state.get('search_id', '')
        nxt = {'cursor': data.get('cursor'), 'search_id': search_id,
               'backtrace': data.get('backtrace') or state.get('backtrace', '')}
        return items, bool(data.get('has_more')), nxt
    if platform == 'xiaohongshu':
        xhs_sort = {
            '0': 'general',
            '1': 'popularity_descending',
            '2': 'time_descending',
            'comment': 'comment_descending',
            'collect': 'collect_descending',
        }.get(sort_raw, 'general')
        note_type = str(opts.get('xhs_note_type') or '不限')
        if note_type not in ('不限', '视频笔记', '普通笔记'):
            note_type = '不限'
        data = request(
            XHS_SEARCH,
            keyword=keyword,
            page=page,
            sort_type=xhs_sort,
            time_filter={'0': '不限', '1': '一天内', '7': '一周内', '180': '半年内'}[publish_time],
            note_type=note_type,
            **{k: v for k, v in state.items() if k in ('search_id', 'search_session_id') and v},
        )
        data = envelope(data, ('items', 'notes'))
        items = listing(data, 'items' if 'items' in data else 'notes')
        return items, bool(data.get('has_more', data.get('hasMore', False))), {
            'search_id': data.get('search_id', state.get('search_id', '')),
            'search_session_id': data.get('search_session_id', state.get('search_session_id', '')),
            'cursor': page + 1,
        }
    wx_sort = {'0': 'default', '1': 'hot', '2': 'latest', 'comment': 'hot', 'collect': 'hot'}.get(sort_raw, 'default')
    wx_dur = dur_raw if dur_raw in ('all', 'short', 'medium', 'long') else 'all'
    body = {
        'keyword': keyword,
        'raw': False,
        'duration': wx_dur,
        'sort': wx_sort,
        'publish_time': {'0': 'all', '1': 'day', '7': 'week', '180': 'half_year'}[publish_time],
    }
    if state.get('cursor'):
        body['cursor'] = state['cursor']
    data = request(WX_SEARCH, body=body)
    return listing(data, 'items'), bool(data.get('continue_flag')), {'cursor': data.get('cursor')}


def upgrade_xhs_cover_url(raw_url: Any) -> str:
    url = str(raw_url or '').strip()
    if not url:
        return ''
    if url.startswith('//'):
        url = 'https:' + url
    elif url.startswith('http://') and any(
        host in url.lower() for host in ('xhscdn.com', 'xiaohongshu.com', 'rednotecdn.com')
    ):
        url = 'https://' + url[len('http://'):]
    # Unsigned CDN imageView2 parameters can safely request webp instead of browser-unsupported heif
    if 'format/heif' in url and 'sign=' not in url:
        url = url.replace('format/heif', 'format/webp')
    return url


def extract_xhs_cover(note: dict) -> str:
    if not isinstance(note, dict):
        return ''
    candidates: list[str] = []
    sources: list[dict] = []
    cov = note.get('cover')
    if isinstance(cov, dict) and cov:
        sources.append(cov)
    elif isinstance(cov, str) and cov.strip():
        candidates.append(cov.strip())
    for list_key in ('images_list', 'image_list'):
        imgs = note.get(list_key)
        if isinstance(imgs, list):
            for img in imgs[:2]:
                if isinstance(img, dict) and img:
                    sources.append(img)
                elif isinstance(img, str) and img.strip():
                    candidates.append(img.strip())
    video_obj = note.get('video') if isinstance(note.get('video'), dict) else {}
    v_cov = video_obj.get('cover') or (note.get('video_info_v2') or {}).get('cover') if isinstance(note.get('video_info_v2'), dict) else None
    if isinstance(v_cov, dict) and v_cov:
        sources.append(v_cov)

    for src in sources:
        info_list = src.get('info_list')
        if isinstance(info_list, list):
            for info in info_list:
                if isinstance(info, dict) and info.get('url'):
                    candidates.append(str(info['url']))
        for k in ('url_default', 'url_pre', 'url_size_large', 'url', 'original', 'thumb_url'):
            if src.get(k):
                candidates.append(str(src[k]))

    cleaned = [u for raw_u in candidates if (u := upgrade_xhs_cover_url(raw_u))]
    if not cleaned:
        return ''
    # Prefer browser-native formats (webp/jpg/png) over signed format/heif URLs whenever available
    for u in cleaned:
        if 'format/heif' not in u.lower() and not u.lower().endswith(('.heic', '.heif')):
            return u
    return cleaned[0]


def extract_xhs_images(note: dict, *, limit: int = 18) -> list[str]:
    """Extract all carousel images for a Xiaohongshu note (upgraded to HTTPS, preferring webp/jpg over heif)."""
    if not isinstance(note, dict):
        return []

    def _pick_url_from_item(item: Any) -> str:
        if isinstance(item, str):
            return upgrade_xhs_cover_url(item)
        if not isinstance(item, dict):
            return ''
        cands: list[str] = []
        info_list = item.get('info_list')
        if isinstance(info_list, list):
            for info in info_list:
                if isinstance(info, dict):
                    for ik in ('url', 'url_default', 'url_pre'):
                        if info.get(ik):
                            cands.append(str(info[ik]))
        multi = item.get('url_multi_level')
        if isinstance(multi, dict):
            for mk in ('high', 'origin', 'default', 'medium', 'low'):
                if multi.get(mk):
                    cands.append(str(multi[mk]))
        for k in ('url_size_large', 'url_default', 'original', 'origin_url', 'url_pre', 'url', 'pic_url', 'thumb_url'):
            if item.get(k):
                cands.append(str(item[k]))
        cleaned = [u for raw_u in cands if (u := upgrade_xhs_cover_url(raw_u))]
        if not cleaned:
            return ''
        for u in cleaned:
            if 'format/heif' not in u.lower() and not u.lower().endswith(('.heic', '.heif')):
                return u
        return cleaned[0]

    # Inspect both the note itself and any nested note_card/note envelope, picking the richest list
    search_dicts: list[dict] = [note]
    for sub_k in ('note_card', 'note'):
        sub_v = note.get(sub_k)
        if isinstance(sub_v, dict) and sub_v:
            search_dicts.append(sub_v)

    best_out: list[str] = []
    for src in search_dicts:
        for list_key in ('images_list', 'image_list', 'images', 'image_info_list', 'pics', 'pic_list'):
            imgs = src.get(list_key)
            if isinstance(imgs, list) and imgs:
                cur_out: list[str] = []
                seen: set[str] = set()
                for entry in imgs:
                    u = _pick_url_from_item(entry)
                    if u and u not in seen:
                        seen.add(u)
                        cur_out.append(u)
                        if len(cur_out) >= limit:
                            break
                if len(cur_out) > len(best_out):
                    best_out = cur_out
                    if len(best_out) >= limit:
                        return best_out

    if best_out:
        return best_out
    cov = extract_xhs_cover(note)
    if cov:
        return [cov]
    return []


def build_xhs_note_url(note_id: str, note: dict | None = None, raw: dict | None = None, fallback_url: str = '') -> tuple[str, str]:
    """Build a Xiaohongshu note URL preserving `xsec_token` whenever present (bare /explore/{id} triggers web 404)."""
    from urllib.parse import parse_qs, quote, urlsplit

    nid = str(note_id or '').strip()
    token = ''
    xsec_source = ''
    extra_objs: list[dict] = []
    for root in (raw, note):
        if not isinstance(root, dict):
            continue
        extra_objs.append(root)
        for nest_k in ('items', 'note_list', 'data'):
            nv = root.get(nest_k)
            if isinstance(nv, dict):
                extra_objs.append(nv)
                if isinstance(nv.get('items'), list) and nv['items'] and isinstance(nv['items'][0], dict):
                    extra_objs.append(nv['items'][0])
            elif isinstance(nv, list) and nv and isinstance(nv[0], dict):
                extra_objs.append(nv[0])
    for obj in extra_objs:
        if not token:
            t = str(obj.get('xsec_token') or '').strip()
            if t:
                token = t
        if not xsec_source:
            s = str(obj.get('xsec_source') or '').strip()
            if s:
                xsec_source = s
    # Also inspect any raw share_url/note_url/fallback_url for an embedded xsec_token
    for cand_url in (
        (raw or {}).get('share_url') if isinstance(raw, dict) else '',
        (note or {}).get('share_url') if isinstance(note, dict) else '',
        (note or {}).get('note_url') if isinstance(note, dict) else '',
        (raw or {}).get('url') if isinstance(raw, dict) else '',
        fallback_url,
    ):
        s_url = str(cand_url or '').strip()
        if not s_url or not s_url.startswith(('http://', 'https://')):
            continue
        try:
            qs = parse_qs(urlsplit(s_url).query)
        except ValueError:
            qs = {}
        if not token and qs.get('xsec_token'):
            token = str(qs['xsec_token'][0] or '').strip()
        if not xsec_source and qs.get('xsec_source'):
            xsec_source = str(qs['xsec_source'][0] or '').strip()
    if nid:
        if token:
            src_val = xsec_source or 'pc_search'
            return f'https://www.xiaohongshu.com/explore/{nid}?xsec_token={quote(token, safe="-_")}&xsec_source={quote(src_val, safe="-_")}', token
        return f'https://www.xiaohongshu.com/explore/{nid}', ''
    return fallback_url, token


def extract_xhs_duration(note: dict) -> int | None:
    if not isinstance(note, dict):
        return None
    video = note.get('video') if isinstance(note.get('video'), dict) else {}
    v2 = note.get('video_info_v2') if isinstance(note.get('video_info_v2'), dict) else {}
    v_info = note.get('video_info') if isinstance(note.get('video_info'), dict) else {}
    raw_candidates = [
        note.get('duration'),
        video.get('duration'),
        (video.get('capa') or {}).get('duration') if isinstance(video.get('capa'), dict) else None,
        (((video.get('media') or {}).get('video') or {}).get('capa') or {}).get('duration')
        if isinstance(video.get('media'), dict) else None,
        (((v2.get('media') or {}).get('video') or {}).get('capa') or {}).get('duration')
        if isinstance(v2.get('media'), dict) else None,
        v_info.get('duration'),
    ]
    for cand in raw_candidates:
        val = num(cand)
        if val is not None and val > 0:
            # XHS stream metadata occasionally reports milliseconds (e.g. 64200 for 64.2s)
            if val >= 10000:
                return max(1, round(val / 1000))
            return val
    return None


def normalize(request, platform, raw):
    if platform == 'douyin':
        if isinstance(raw, dict) and raw.get('_v3_item'):
            key = str(raw.get('itemId') or '').strip()
            if not key:
                return None, None
            nick = text(raw.get('nickname') or '未知作者') or '未知作者'
            fans_val = num(raw.get('fans'))
            author_key = f'dyv3_{nick}'
            a = {
                'platform': '抖音',
                'platform_id': author_key,
                'sec_uid': '',
                'title': nick,
                'body': '',
                'followers': fans_val if (fans_val is not None and fans_val > 0) else None,
                'avatar': str(raw.get('avatarUrl') or ''),
                'source': '',
                'source_type': 'tikhub',
                'collected_at': None,
            }
            v3_tags = []
            if raw.get('isLowFansButHot'):
                v3_tags.append('抖音官方低粉爆款')
            if raw.get('isHighLikeRate'):
                v3_tags.append('高点赞率')
            if raw.get('isHighPlayOverRate'):
                v3_tags.append('高完播率')
            if raw.get('isHighFansRiseRate'):
                v3_tags.append('高涨粉率')
            title_val = text(raw.get('title') or '无标题作品') or '无标题作品'
            m = {
                'platform': '抖音',
                'platform_id': key,
                'title': title_val,
                'body': title_val,
                'source': str(raw.get('url') or f'https://www.douyin.com/video/{key}'),
                'author': nick,
                'duration': num(raw.get('duration')),
                'cover': str(raw.get('thumbnail') or ''),
                'published_at': _parse_v3_time(raw.get('createTime')),
                'likes': num(raw.get('likes')),
                'comments_count': None,
                'collects': None,
                'shares': None,
                'plays': None,
                'source_type': 'tikhub',
                'unavailable': False,
                'v3_tags': v3_tags,
            }
            return m, a
        return tikhub.material(raw), tikhub.author(raw.get('author') or {}, from_search=True)
    if platform=='xiaohongshu':
        note=raw.get('note_card') or raw.get('note') or raw
        if not isinstance(note,dict):return None,None
        key=str(note.get('note_id') or raw.get('id') or note.get('id') or '')
        # Ads / suggestion groups are not notes.
        if not key or raw.get('model_type','note') not in ('note','note_card'):return None,None
        user=note.get('user') or note.get('user_info') or {};stats=note.get('interact_info') or note
        author_id=str(user.get('user_id') or user.get('userid') or user.get('id') or '')
        raw_fans = user.get('fans')
        is_masked_fans = isinstance(raw_fans, str) and raw_fans.strip().endswith('+') and not any(
            u in raw_fans.lower() for u in ('万', 'w', '亿')
        )
        a={'platform':'小红书','platform_id':author_id,'title':user.get('nickname') or user.get('nick_name') or '未知作者','body':'','followers':None if is_masked_fans else num(raw_fans),'avatar':user.get('avatar') or user.get('image') or user.get('images') or '', 'source':f'https://www.xiaohongshu.com/user/profile/{author_id}' if author_id else '', 'source_type':'tikhub'}
        title=text(note.get('display_title') or note.get('title') or note.get('desc'))
        duration=extract_xhs_duration(note)
        cover_url=extract_xhs_cover(note)
        xhs_images=extract_xhs_images(note)
        xhs_source_url, xhs_xsec_token = build_xhs_note_url(key, note=note, raw=raw)
        pub_ts = _xhs_published_at(note)
        share_val = stats.get('share_count') if stats.get('share_count') is not None else stats.get('shared_count')
        from .transcript_network import xhs_video_urls
        from .transcript import media_url
        xhs_urls = list(dict.fromkeys(
            u for raw_u in xhs_video_urls(note)
            if (u := media_url(raw_u, '小红书', allow_http_upgrade=True))
        ))[:3]
        raw_type = str(note.get('type') or '').strip().lower()
        is_video_note = raw_type == 'video' or bool(xhs_urls) or (duration is not None and duration > 0)
        content_type = 'video' if is_video_note else (raw_type or 'normal')
        m={'platform':'小红书','platform_id':key,'title':title or '无标题笔记','body':text(note.get('desc') or title),'author':a['title'],'source':xhs_source_url,'duration':duration,'cover':cover_url or (xhs_images[0] if xhs_images else ''), 'published_at':pub_ts,'likes':num(stats.get('liked_count',stats.get('likes'))),'comments_count':num(stats.get('comment_count',stats.get('comments_count'))),'collects':num(stats.get('collected_count')),'shares':num(share_val),'plays':None,'source_type':'tikhub','content_type':content_type,'unavailable':False}
        if xhs_xsec_token:
            m['xsec_token'] = xhs_xsec_token
        if xhs_images:
            m['images'] = xhs_images
        if xhs_urls:
            m['media_urls'] = xhs_urls
        return m,a
    export=str(raw.get('exportId') or '')
    jump=raw.get('jumpInfo') or {};ext=jump.get('extInfo') or {}
    object_id=str(raw.get('object_id') or '')
    if not export and not object_id:return None,None
    body={'raw':False}
    if object_id:body['object_id']=object_id
    else:body['export_id']=export
    if ext.get('feedNonceId'):body['object_nonce_id']=str(ext['feedNonceId'])
    detail=request(WX_DETAIL,body=body)
    key=str(detail.get('id') or '')
    if not key.isdigit():raise IntegrationError('视频号详情缺少有效作品ID，已停止该作品采集')
    uid=str(detail.get('username') or '')
    wx_contact = detail.get('contact') if isinstance(detail.get('contact'), dict) else {}
    wx_fans = None
    for cand in (
        detail.get('fans_count'),
        detail.get('follower_count'),
        detail.get('fansCount'),
        wx_contact.get('fansCount'),
        wx_contact.get('fans_count'),
        wx_contact.get('follower_count'),
        raw_author_followers('wechat_channels', raw),
    ):
        val = num(cand)
        if val and val > 0:
            wx_fans = val
            break
    a={'platform':'视频号','platform_id':uid,'title':detail.get('nickname') or jump.get('nickName') or '未知作者','body':'','followers':wx_fans,'source':'','source_type':'tikhub'}
    media=detail.get('media') or {};media=media if isinstance(media,dict) else {}
    # Do not store encrypted media URLs, tokens or decode keys as source-page URLs.
    from .transcript import media_url as _safe_media_url
    wx_urls = []
    if not media.get('decode_key'):
        raw_wx_url = media.get('full_url') or (
            (media.get('url') + (media.get('url_token') or ''))
            if isinstance(media.get('url'), str) and isinstance(media.get('url_token') or '', str)
            else ''
        )
        safe_wx = _safe_media_url(raw_wx_url, '视频号', allow_http_upgrade=True) if raw_wx_url else None
        if safe_wx:
            wx_urls = [safe_wx]
    m={'platform':'视频号','platform_id':key,'title':text(detail.get('title') or raw.get('title')) or '无标题视频','body':text(detail.get('title') or raw.get('desc') or raw.get('title')),'author':a['title'],'source':raw.get('share_url') or detail.get('share_url') or '', 'duration':num(detail.get('duration')),'cover':media.get('thumb_url') or media.get('cover_url') or '', 'published_at':timestamp(detail.get('create_time')),'likes':num(detail.get('like_count')),'comments_count':num(detail.get('comment_count')),'collects':num(detail.get('fav_count')),'shares':num(detail.get('forward_count')),'plays':num(detail.get('read_count')),'source_type':'tikhub','unavailable':False}
    if wx_urls:
        m['media_urls'] = wx_urls
    return m,a


def comments(request, platform, material, state, *, count: int = 20):
    key = material['platform_id']
    if platform == 'douyin':
        req_count = max(1, min(int(count or 20), 20))
        data = request(tikhub.COMMENTS, aweme_id=key, cursor=state.get('cursor', 0), count=req_count)
        # Douyin reports an empty final page as null rather than an empty list.
        if 'comments' in data and data['comments'] is None and data.get('total') == 0 and data.get('has_more') == 0:
            return [], False, {'cursor': data.get('cursor')}
        entries=listing(data,'comments'); more=bool(data.get('has_more')); nxt={'cursor':data.get('cursor')}
        mapped=[{'id':str(c.get('cid') or ''),'text':c.get('text') or '','name':(c.get('user') or {}).get('nickname'),'user_id':str((c.get('user') or {}).get('uid') or ''),'likes':tikhub.number(c.get('digg_count')),'time':c.get('create_time')} for c in entries]
    elif platform=='xiaohongshu':
        data=request(XHS_COMMENTS,note_id=key,cursor=state.get('cursor',''),index=state.get('index',0),pageArea=state.get('pageArea','UNFOLDED'),sort_strategy='latest_v2')
        data=envelope(data,('comments',));entries=listing(data,'comments');more=bool(data.get('has_more',data.get('hasMore',False)));nxt={'cursor':data.get('cursor'),'index':data.get('index',0),'pageArea':data.get('pageArea','UNFOLDED')}
        mapped=[{'id':str(c.get('id') or c.get('comment_id') or ''),'text':c.get('content') or '', 'name':(c.get('user_info') or c.get('user') or {}).get('nickname'),'user_id':str((c.get('user_info') or c.get('user') or {}).get('user_id') or ''),'likes':num(c.get('like_count')),'time':timestamp(c.get('create_time'))} for c in entries]
    else:
        data=request(WX_COMMENTS,body={'object_id':key,'raw':False,'last_buffer':state.get('cursor','')})
        entries=listing(data,'comments');more=bool(data.get('down_continue'));nxt={'cursor':data.get('last_buffer')}
        mapped=[{'id':str(c.get('comment_id') or ''),'text':c.get('content') or '','name':c.get('nickname'),'user_id':str(c.get('username') or ''),'likes':num(c.get('like_count')),'time':timestamp(c.get('create_time'))} for c in entries]
    for mapped_comment, raw_comment in zip(mapped, entries):
        parent = raw_comment.get('reply_id') or raw_comment.get('parent_comment_id') or raw_comment.get('root_comment_id')
        if parent is not None and str(parent) not in ('', '0'):
            mapped_comment['parent_comment_id'] = str(parent)
        reply_count = raw_comment.get('reply_comment_total', raw_comment.get('sub_comment_count', raw_comment.get('reply_count')))
        if reply_count is not None:
            mapped_comment['reply_count'] = num(reply_count)
    return mapped,more,nxt
