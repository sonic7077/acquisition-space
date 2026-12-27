"""`kepu-caption-formula` integration: source hashtag loading (strictly <= 4) plus
industrialized video cover title & publish caption formatting."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[3]
KEPU_SKILL_ROOT = REPO_ROOT / 'skills' / 'kepu-caption-formula'
MAX_HASHTAGS = 4

# Hashtag regex: captures `#tag` up to whitespace, punctuation, another `#`, or `@`.
_HASHTAG_RE = re.compile(r'#([^\s#，。！？、；：,\.!?;:\[\]()（）【】《》「」"\'<>@]{1,28})')

# Platform promo/spam tags demoted when trimming > MAX_HASHTAGS or skipped during auto-fill.
_NOISE_HASHTAGS = frozenset({
    '创作者中心',
    '创作灵感',
    'dou小助手',
    '抖音小助手',
    '上热门',
    '我要上热门',
    '涨粉',
    '热门',
    '流量扶持',
    '推荐',
    '日常',
    '真实生活分享计划',
    '全球创作者计划',
})

# High-value domain concepts prioritized when distilling a crisp 2-6 char top cover concept.
_KNOWN_CONCEPT_TERMS: tuple[str, ...] = (
    '癌症复发险',
    '百万医疗险',
    '增额终身寿险',
    '增额终身寿',
    '城乡居民养老保险',
    '居民养老保险',
    '商业医疗险',
    '父母医疗险',
    '老人意外险',
    '免费意外险',
    '带病投保',
    '重疾险',
    '医疗险',
    '定期寿险',
    '年金险',
    '分红险',
    '防癌险',
    '防癌医疗险',
    '意外险',
    '长护险',
    '失能险',
    '惠民保',
    '养老保险',
    '养老金',
    '教育金',
    '父母保险',
    '老人保险',
    '宝宝保险',
    '家庭保险',
    '现金价值',
    '健康告知',
    '保证续保',
    '免赔额',
    '等待期',
    '犹豫期',
    '宽限期',
    '保费豁免',
    '免责条款',
    '预定利率',
    '百万医疗',
    '社保',
    '医保',
    '退保',
    '理赔',
    '糖尿病',
    '甲状腺结节',
    '肺结节',
    '结节',
    '房贷',
    '存款',
    '通胀',
)

_COVER_SPLIT_RE = re.compile(r'\s*[｜|/\n]\s*')


def _clean_tag(raw: str) -> str:
    text = str(raw or '').strip()
    if text.startswith('#'):
        text = text[1:].strip()
    text = re.sub(r'[\s#，。！？、；：,\.!?;:\[\]()（）【】《》「」"\'<>@]+$', '', text)
    text = re.sub(r'^[\s#]+', '', text)
    return text[:24].strip()


def extract_hashtags_from_text(text: str) -> list[str]:
    """Extract deduplicated hashtag names (without leading '#') in order of appearance."""
    seen: set[str] = set()
    out: list[str] = []
    for match in _HASHTAG_RE.finditer(str(text or '')):
        tag = _clean_tag(match.group(1))
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(tag)
    return out


def extract_source_hashtags(
    title: str = '',
    body: str = '',
    extra_tags: Iterable[str] | None = None,
    *,
    max_count: int = MAX_HASHTAGS,
) -> list[str]:
    """Load source material `#` citation hashtags, preserving all up to `max_count` (default 4).

    When the source has more than `max_count` tags, platform-noise tags (e.g. `#创作者中心`)
    are deprioritized so domain-relevant tags stay in the top `max_count` slots.
    """
    seen: set[str] = set()
    raw_ordered: list[str] = []

    def _add(tag: str) -> None:
        cleaned = _clean_tag(tag)
        if not cleaned:
            return
        key = cleaned.lower()
        if key in seen:
            return
        seen.add(key)
        raw_ordered.append(cleaned)

    for tag in extract_hashtags_from_text(title):
        _add(tag)
    for tag in extract_hashtags_from_text(body):
        _add(tag)
    if extra_tags:
        for item in extra_tags:
            if isinstance(item, str):
                if '#' in item:
                    for t in extract_hashtags_from_text(item):
                        _add(t)
                else:
                    _add(item)

    if len(raw_ordered) <= max_count:
        return raw_ordered

    # More than max_count: keep domain-meaningful tags ahead of generic platform-campaign tags.
    primary = [t for t in raw_ordered if t.lower() not in _NOISE_HASHTAGS]
    secondary = [t for t in raw_ordered if t.lower() in _NOISE_HASHTAGS]
    return (primary + secondary)[:max_count]


def strip_hashtags_from_text(text: str) -> str:
    """Remove `#tag` tokens from text while keeping clean spacing and punctuation."""
    raw = str(text or '')
    cleaned = _HASHTAG_RE.sub('', raw)
    # Collapse redundant spaces left behind without breaking intentional newlines
    lines = [re.sub(r'[ \t]{2,}', ' ', line).strip() for line in cleaned.splitlines()]
    return '\n'.join(line for line in lines if line).strip()


def reconcile_hashtags(
    publish_copy: str = '',
    tags: Iterable[str] | None = None,
    *,
    source_hashtags: Iterable[str] = (),
    max_count: int = MAX_HASHTAGS,
    copy_limit: int = 500,
) -> tuple[str, list[str]]:
    """Enforce source hashtag loading and strict `<= max_count` (4) `#` cap on both `publish_copy` and `tags`."""
    limit = max(1, int(max_count))
    seen: set[str] = set()
    merged: list[str] = []

    def _push(raw_tag: str, *, allow_noise: bool = True) -> None:
        if len(merged) >= limit:
            return
        cleaned = _clean_tag(raw_tag)
        if not cleaned:
            return
        key = cleaned.lower()
        if key in seen:
            return
        if not allow_noise and key in _NOISE_HASHTAGS:
            return
        seen.add(key)
        merged.append(cleaned)

    # 1. Source material hashtags FIRST (load all up to `limit`, with noise tags deprioritized only if > limit).
    src_list = extract_source_hashtags(extra_tags=source_hashtags, max_count=limit)
    for t in src_list:
        _push(t, allow_noise=True)

    # 2. Fill remaining slots (if < limit) from model's `publish_copy` hashtags and `tags` array.
    model_candidates: list[str] = []
    model_candidates.extend(extract_hashtags_from_text(publish_copy))
    if tags:
        for item in tags:
            if isinstance(item, str):
                if '#' in item:
                    model_candidates.extend(extract_hashtags_from_text(item))
                else:
                    model_candidates.append(item)
    for t in model_candidates:
        _push(t, allow_noise=False)
    for t in model_candidates:
        _push(t, allow_noise=True)

    final_tags = merged[:limit]
    base_copy = strip_hashtags_from_text(publish_copy)
    tag_suffix = ' '.join(f'#{t}' for t in final_tags)

    if not tag_suffix:
        return base_copy[:copy_limit].rstrip(), final_tags

    if not base_copy:
        return tag_suffix[:copy_limit].rstrip(), final_tags

    sep = ' '
    max_base = max(0, copy_limit - len(tag_suffix) - len(sep))
    trimmed_base = base_copy[:max_base].rstrip()
    combined = f'{trimmed_base}{sep}{tag_suffix}' if trimmed_base else tag_suffix[:copy_limit]
    return combined[:copy_limit].rstrip(), final_tags


def build_kepu_caption_prompt_block(
    skill: str,
    *,
    topic: str = '',
    reference_text: str = '',
    source_hashtags: Iterable[str] = (),
    is_generic: bool = False,
) -> str:
    """Build the adapted `kepu-caption-formula` prompt guidance for cover title & publish caption."""
    oral_video = skill in ('original-video-writer', 'viral-rewrite-writer') or is_generic
    src_tags = extract_source_hashtags(extra_tags=source_hashtags, max_count=MAX_HASHTAGS)

    parts: list[str] = []
    if src_tags:
        tag_str = ' '.join(f'#{t}' for t in src_tags)
        parts.append(
            f'\n【原始素材引用话题加载规范（强制保留 · 严禁超过 {MAX_HASHTAGS} 项 # 内容）】\n'
            f'原始素材提取的引用话题共 {len(src_tags)} 项：{tag_str}\n'
            f'1. 必须将上述原始素材引用话题全部加载保留进 publish_copy 末尾与 tags 数组中；\n'
            f'2. 全篇 # 话题标签总数严格不得超过 {MAX_HASHTAGS} 项（≤ {MAX_HASHTAGS}）；若原素材已满 {MAX_HASHTAGS} 项则不再新增；不足 {MAX_HASHTAGS} 项时仅可按精准概念词/泛垂类词补足至最多 {MAX_HASHTAGS} 项。\n'
        )
    else:
        parts.append(
            f'\n【话题标签硬上限】publish_copy 末尾与 tags 数组中的 # 话题总数严格不得超过 {MAX_HASHTAGS} 项（≤ {MAX_HASHTAGS}），禁止堆砌 #上热门 #涨粉 #创作者中心 等无关热词。\n'
        )

    if oral_video:
        parts.append(
            '\n【视频封面标题与配文简介公式（kepu-caption-formula 规范）】\n'
            '一、cover（视频封面文字，采用双层视觉公式）：\n'
            '1. 严格按「顶部核心概念词｜底部口语化问句」两段格式输出（用中文竖线｜分隔）：\n'
            '   - 顶部核心概念词：2–6 字，必须是观众会搜索的核心名词（如「父母保险」「百万医疗险」「重疾险」「现金价值」「带病投保」），与配文第一句核心词保持一致；\n'
            '   - 底部口语化问句：6–14 字，提炼正文最强反常识或切身利益冲突，以问号结尾（如「50岁后先买哪3类？」「同样确诊，凭啥他赔50万？」）。\n'
            '2. 一张封面只聚焦一个核心概念，不写长句子、不堆砌小字、不编造未核实数字。\n'
            '二、publish_copy（视频发布配文简介，默认走 A 体一句话标题体）：\n'
            '1. 核心结构：核心概念词前置（前12字内出现用户搜索词）＋ 提问或反差开头 ＋ 动作承诺（一口气讲清楚 / 3分钟看懂 / 一次理清）＋ 第二钩子（四选一：跟我什么关系 / 背后秘密 / 切身利益 / 反常识，禁止只留干巴巴名词解释）＋ 一句自然口语合规句 ＋ #话题标签（严格 ≤ 4 项）。\n'
            '2. 篇幅控制：不含标签的正文配文控制在 35–120 字，精炼抓人、一句话能读完；不要把整篇口播写成冗长摘要或剧透全文。\n'
            '3. 若本条属于客户真实理赔/情感故事/从业感悟，则走精炼 B 体（场景钩子 → 转折细节 → 1–2 句克制金句 → 轻互动提问 → 标签，100–220 字）。\n'
            '4. 口语合规红线：把条款边界揉成口语金句（如「赔不赔、赔多少，合同里早就写明白了」「写进合同的保证利益才算数」），替代生硬免责声明；禁用「最、第一、稳赚、保本高收益、刚性兑付、100%赔、收益保证」，不把「确诊即赔」写成无条件承诺；保险经纪第一人称统一用「保险经纪从业人员」。\n'
            '5. 不强行编造「第X集｜」合集编号（除非选题本身明确属于连载合集），不套用任何第三方博主个人署名。\n'
        )
    return ''.join(parts)


def _distill_top_concept(title: str, reference_title: str, body: str) -> str:
    """Pick a crisp 2–6 char searchable concept keyword for the top headline of a video cover."""
    candidates_text = f'{title or ""} {reference_title or ""}'
    for term in _KNOWN_CONCEPT_TERMS:
        if term in candidates_text:
            return term
    # Check first 300 chars of body if title didn't hit a known concept
    body_head = str(body or '')[:300]
    for term in _KNOWN_CONCEPT_TERMS:
        if term in body_head:
            return term
    # Otherwise take the clean leading noun phrase from title/reference_title
    raw = strip_hashtags_from_text(title or reference_title)
    raw = re.sub(r'^第\s*\d+\s*集\s*[｜|:：]\s*', '', raw).strip()
    clause = re.split(r'[，,？?！!。：:｜|\n]', raw)[0].strip()
    if 2 <= len(clause) <= 8:
        return clause
    return (clause or raw)[:6].strip() or '保险科普'


def _distill_bottom_question(
    title: str,
    reference_title: str,
    body: str,
    publish_copy: str = '',
    top_concept: str = '',
) -> str:
    """Distill a punchy 6–15 char colloquial question for the bottom of a video cover."""
    def _clean_q(raw: str) -> str:
        text = strip_hashtags_from_text(raw)
        text = re.sub(r'^第\s*\d+\s*集\s*[｜|:：]\s*', '', text).strip()
        return ' '.join(text.split()).strip()

    # 1. Look for explicit question sentences in publish_copy (second hook!) or reference_title/title
    for source_text in (publish_copy, reference_title, title):
        cleaned = _clean_q(source_text)
        if not cleaned:
            continue
        q_parts = [p.strip() for p in re.findall(r'[^。！？!?\n]{4,24}[？?]', cleaned)]
        # Prefer the second hook question (not identical to pure "XX是什么？")
        for qp in q_parts:
            if top_concept and qp.replace('？', '').replace('?', '').strip() == f'{top_concept}是什么':
                continue
            # Trim leading clause if too long
            if len(qp) > 16 and ('，' in qp or ',' in qp):
                tail = re.split(r'[，,]', qp)[-1].strip()
                if 5 <= len(tail) <= 16:
                    return tail
            if 5 <= len(qp) <= 16:
                return qp
        if q_parts:
            first_q = q_parts[0]
            if len(first_q) > 16 and ('，' in first_q or ',' in first_q):
                tail = re.split(r'[，,]', first_q)[-1].strip()
                if 5 <= len(tail) <= 16:
                    return tail
            if 5 <= len(first_q) <= 16:
                return first_q

    # 2. Fallback to opening conflict sentence from body
    sentences = [s.strip() for s in re.split(r'[。！？!?\n]+', str(body or '')) if len(s.strip()) >= 5]
    for s in sentences[:5]:
        if any(w in s for w in ('怎么选', '选哪', '能不能', '值不值', '差在哪', '避坑', '先买', '怎么买', '怎么配', '够不够', '为什么', '凭啥')):
            clause = re.split(r'[，,；;]', s)[-1].strip()
            if 5 <= len(clause) <= 16:
                return clause if clause.endswith(('？', '?')) else clause + '？'
    if sentences:
        s0 = re.split(r'[，,；;]', sentences[0])[0].strip()
        if 4 <= len(s0) <= 16:
            return s0
    fallback = _clean_q(reference_title or title)
    return fallback[:14] if fallback else '一口气讲清楚'


def split_kepu_cover_texts(
    cover_title: str,
    *,
    reference_title: str = '',
    body: str = '',
    publish_copy: str = '',
) -> tuple[str, str]:
    """Return `(top_concept, bottom_hook)` following `kepu-caption-formula` cover rules.

    - If `cover_title` already uses the two-part `顶部概念｜底部问句` format, honor both verbatim.
    - If `cover_title` is a short concept phrase (<= 8 chars), keep it verbatim as `top_concept`
      and distill a matching `bottom_hook` question from `publish_copy` / `reference_title` / `body`.
    - If `cover_title` is a longer headline, distill a 2–6 char `top_concept` and keep the punchy
      question/hook for `bottom_hook` so the cover stays readable on mobile thumbnails.
    """
    clean_cover = strip_hashtags_from_text(cover_title)
    if clean_cover:
        pieces = [p.strip() for p in _COVER_SPLIT_RE.split(clean_cover) if p.strip()]
        if len(pieces) >= 2:
            top = pieces[0][:10].strip()
            bottom = pieces[1][:20].strip()
            if top and bottom:
                return top, bottom
        if len(clean_cover) <= 8:
            top = clean_cover
            bottom = _distill_bottom_question(clean_cover, reference_title, body, publish_copy, top_concept=top)
            return top, bottom

    top = _distill_top_concept(clean_cover, reference_title, body)
    bottom = _distill_bottom_question(clean_cover, reference_title, body, publish_copy, top_concept=top)
    if bottom == top:
        bottom = _distill_bottom_question('', reference_title, body, publish_copy, top_concept=top)
    return top, bottom


def kepu_skill_meta() -> dict[str, Any]:
    return {
        'id': 'kepu-caption-formula',
        'name': '科普短视频封面与配文公式',
        'installed': (KEPU_SKILL_ROOT / 'SKILL.md').is_file(),
        'max_hashtags': MAX_HASHTAGS,
        'cover_pattern': '顶部核心概念词（2-6字）｜底部口语化痛点问句（6-14字）',
        'caption_formula': '核心概念前置＋提问/反差钩子＋动作承诺＋第二钩子＋口语合规句＋#话题（≤4项，优先加载原素材引用）',
    }
