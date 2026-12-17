"""Built-in anti-AI-flavor style constraints for content writers and draft review checks."""
from __future__ import annotations

import re

FIELD_LABELS = {
    'title': '标题',
    'cover': '封面字',
    'body': '正文',
    'publish_copy': '简述',
}

BUILTIN_STYLE_RULES = [
    {
        'id': 'anti-ai-vocab',
        'category': '高频词汇',
        'title': '禁用高频 AI 味与营销号套词（繁简体均适用）',
        'summary': '避免使用泛化氛围词、互联网黑话、营销情绪标签与职场腔词汇，改用平实具体的业务表述。',
        'items': [
            '不要写：接住；稳稳地 / 稳稳的；拉满；极其；松弛（尤其不要不分场合地形容一切）；塌陷；对味；给到（用「提供」「给出」替代）；软乎乎、糯叽叽这类 ABB 式叠词。',
            '不要写：扎心、硬核、反直觉、反常识（不要当情绪标签到处用）；算一笔账；立住了；认了 / 我认；兜底、长出、焊死、焊牢、焊住。',
            '不要写：钩子、锚点、护城河、定星盘、双轮驱动、底层逻辑；甜点位、很加分、很在线、收束、盯什么什么、凭什么、口径、安排呢？',
        ],
    },
    {
        'id': 'anti-ai-patterns',
        'category': '标志性句式',
        'title': '禁用模板化开头、转折、夸大与收尾句式',
        'summary': '直接讲事实、讲判断与具体场景，不用固定套路制造廉价反转或强行煽情。',
        'items': [
            '不要用「不是……而是……」，一篇里更不要出现两次。',
            '不要用「这就够了」「补上了最后一块拼图」收尾。',
            '不要用「先说结论」「不绕弯子」「一句话总结」「告诉你一个扎心的真相」这类自我标榜或套路开场。',
            '不要用「你以为……错！」「不仅……简直是！」这种套路转折或突兀拉高情绪的递进。',
            '不要用「最……的 xx」这类夸张定语（如「最狠的是」「最硬的」），效果描述不用「最」「第一」做绝对化包装（「最后」「最近」照常）。',
            '不要用两三字敷衍超短句对话模拟（如连续「嗯」「不去」「我知道」），不要用「不烧心」「铁律」，不要用「我守着你」「记住这个感觉」等硬凑亲密感表达。',
        ],
    },
    {
        'id': 'anti-ai-structure',
        'category': '结构习惯',
        'title': '保持完整自然的语句节奏（繁简体同样生效）',
        'summary': '用完整主谓宾自然叙述，避免电报式单字堆砌、机械待办体和误用句号切碎句子。',
        'items': [
            '不要单字动词罗列（拆、盘、点、理、掰、贴、筛），后面不说完整会读成病句。',
            '不要写成任务清单体（如「任务 1:xxx 任务 2:xxx」）。',
            '不要堆叠「死死的」「狠狠地」「稳稳地」这类副词。',
            '不要一句话还没说完先用句号断开再接着说。',
            '上述禁用词与禁用句式在繁体输出中同样不要使用。',
        ],
    },
    {
        'id': 'anti-ai-other',
        'category': '其他特征',
        'title': '禁用尴尬网感比喻、翻译腔与空洞递进',
        'summary': '用贴合真实业务与生活经验的细节推进论证。',
        'items': [
            '不要用莫名其妙夸张的网络化比喻（如「语气轻松得好像在问今天吃什么」）。',
            '不要用「xxxx 的存在」这种说法。',
            '不要靠「很真实」「更魔幻」「更狠的是」来制造递进。',
        ],
    },
]

ANTI_AI_PROMPT_RULES = (
    '\n【系统通用去 AI 味表达约束（简繁体输出均须遵守）】\n'
    '1. 高频禁词：不要使用「接住、稳稳地/稳稳的、拉满、极其、松弛、塌陷、对味、给到（改用提供/给出）、'
    '软乎乎/糯叽叽等 ABB 叠词、扎心、硬核、反直觉、反常识、算一笔账、立住了、认了/我认、兜底、长出、'
    '焊死/焊牢/焊住、钩子、锚点、护城河、定星盘、双轮驱动、底层逻辑、甜点位、很加分、很在线、收束、'
    '盯……、凭什么、口径、安排呢？」。\n'
    '2. 禁用句式：不要使用「不是……而是……」（全篇不得出现，更不能连用）、不要以「这就够了」「补上了最后一块拼图」收尾、'
    '不要用「先说结论」「不绕弯子」「一句话总结」「告诉你一个扎心的真相」开头、不要用「你以为……错！」「不仅……简直是！」、'
    '不要用「最狠的是/最硬的」类夸张定语或用「最」「第一」做绝对化效果包装（「最后」「最近」照常）、'
    '不要模拟两三字敷衍超短对话、不要用「不烧心」「铁律」「我守着你」「记住这个感觉」。\n'
    '3. 结构习惯：不要罗列不完整的单字动词（拆/盘/点/理/掰/贴/筛）、不要写成「任务 1:」「任务 2:」待办体、'
    '不要堆叠「死死的/狠狠地/稳稳地」等副词、不要一句话未说完就用句号硬切。\n'
    '4. 其他特征：不要用生硬夸张的网络化比喻、不要写「……的存在」、不要用「很真实」「更魔幻」「更狠的是」制造递进。\n'
    '请直接用自然、平实、具体的事实与口语叙述替代上述模板化表达。'
)


def format_anti_ai_skill_markdown() -> str:
    """Format built-in anti-AI-flavor rules as a Markdown section embedded into every default writer SKILL."""
    lines = ['', '## 去 AI 味儿表达规则（内置生效）', '所有输出与改写均默认遵守以下约束（繁简体同样生效）：']
    for idx, group in enumerate(BUILTIN_STYLE_RULES, 1):
        lines.append(f"\n### {idx}. {group['category']} · {group['title']}")
        lines.append(group['summary'])
        for item in group.get('items', []):
            lines.append(f'- {item}')
    return '\n'.join(lines) + '\n'

# (pattern, category, label, suggestion)
_EXACT_VOCAB_TERMS: tuple[tuple[str, str], ...] = (
    ('接住', '改用具体动作，如「承接」「回应」「处理」'),
    ('稳稳地', '删去修饰副词，直接陈述动作结果'),
    ('稳稳的', '删去泛化修饰，用具体事实说明稳定'),
    ('穩穩地', '删去修饰副词，直接陈述动作结果'),
    ('穩穩的', '删去泛化修饰，用具体事实说明稳定'),
    ('拉满', '改用具体程度或细节描写'),
    ('拉滿', '改用具体程度或细节描写'),
    ('极其', '删去空泛程度副词，直接给客观事实'),
    ('極其', '删去空泛程度副词，直接给客观事实'),
    ('松弛', '结合具体语境改写为「自然」「从容」「不紧绷」等'),
    ('鬆弛', '结合具体语境改写为「自然」「从容」等'),
    ('塌陷', '按真实语境改为「失衡」「滑坡」「落空」等'),
    ('对味', '改为「契合」「贴近需求」「顺耳」'),
    ('對味', '改为「契合」「贴近需求」'),
    ('给到', '改为「提供」或「给出」'),
    ('給到', '改为「提供」或「给出」'),
    ('扎心', '删去情绪标签，直接描述让读者产生共鸣的处境'),
    ('硬核', '改为具体说明专业点、数据或方法'),
    ('反直觉', '直接呈现前后反差事实，不必贴标签'),
    ('反直覺', '直接呈现前后反差事实，不必贴标签'),
    ('反常识', '直接讲出常见误区与真实情况的差异'),
    ('反常識', '直接讲出常见误区与真实情况的差异'),
    ('算一笔账', '直接把费用、投入和结果逐项列清'),
    ('算一筆賬', '直接把费用、投入和结果逐项列清'),
    ('算一筆帳', '直接把费用、投入和结果逐项列清'),
    ('立住了', '改为具体说明为何站得住脚或让人信服'),
    ('兜底', '改为「托底」「保障退路」或写明具体保障责任'),
    ('长出', '改为「形成」「建立」「积累出」'),
    ('長出', '改为「形成」「建立」「积累出」'),
    ('焊死', '改为「固定」「绑定」「锁定」'),
    ('焊牢', '改为「固定」「锁定」'),
    ('焊住', '改为「固定」「锁定」'),
    ('钩子', '改为「切入点」「开场问题」「吸引点」'),
    ('鉤子', '改为「切入点」「开场问题」'),
    ('锚点', '改为「参照标准」「核心依据」'),
    ('錨點', '改为「参照标准」「核心依据」'),
    ('护城河', '改为「长期壁垒」「核心优势」'),
    ('護城河', '改为「长期壁垒」「核心优势」'),
    ('定星盘', '改为「判断基准」「核心参考」'),
    ('定星盤', '改为「判断基准」「核心参考」'),
    ('双轮驱动', '直接说明哪两件事如何配合推进'),
    ('雙輪驅動', '直接说明哪两件事如何配合推进'),
    ('底层逻辑', '直接说清原因、机制或核心原则'),
    ('底層邏輯', '直接说清原因、机制或核心原则'),
    ('甜点位', '改为「合适区间」「平衡点」'),
    ('甜點位', '改为「合适区间」「平衡点」'),
    ('很加分', '改为具体说明带来的好处'),
    ('很在线', '改为具体表现，如「响应快」「表达清晰」'),
    ('很在線', '改为具体表现，如「响应快」「表达清晰」'),
    ('收束', '改为「收尾」「总结」「落回主题」'),
    ('凭什么', '改为平和具体的设问，如「为什么」「靠什么」'),
    ('憑什麼', '改为平和具体的设问，如「为什么」「靠什么」'),
    ('口径', '改为「说法」「标准」「表达方式」'),
    ('口徑', '改为「说法」「标准」'),
    ('不烧心', '改用平实具体的感受描述'),
    ('不燒心', '改用平实具体的感受描述'),
    ('铁律', '改为「基本原则」「常见规律」'),
    ('鐵律', '改为「基本原则」「常见规律」'),
)

_REGEX_RULES: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    # 高频词汇 - 特殊模式
    (
        re.compile(r'(?:软乎乎|糯叽叽|脆生生|香喷喷|暖呼呼|甜丝丝|滑溜溜|胖乎乎|圆滚滚|軟乎乎|糯嘰嘰)'),
        '高频词汇',
        'ABB 式叠词',
        '改用自然平实的形容词或具体细节',
    ),
    (
        re.compile(r'(?:我认(?=[，。！？!?\s]|$)|(?<![承确否默认辨])认了(?=[，。！？!?\s]|$)|我認(?=[，。！？!?\s]|$)|(?<![承確否默認辨])認了(?=[，。！？!?\s]|$))'),
        '高频词汇',
        '认了 / 我认',
        '改用具体态度表达，避免套话',
    ),
    (
        re.compile(r'安排呢[？?]'),
        '高频词汇',
        '安排呢？',
        '改为自然的过渡或提问句',
    ),
    (
        re.compile(r'盯[^，。！？!?\n]{1,6}盯'),
        '高频词汇',
        '「盯……」重复句式',
        '改为具体关注点说明',
    ),
    # 标志性句式
    (
        re.compile(r'不是[^。！？!?\n]{1,42}?而是'),
        '标志性句式',
        '「不是……而是……」句式',
        '改用直接陈述、具体对比或因果解释',
    ),
    (
        re.compile(r'(?:这就够了|這就夠了)[。！!]?\s*$', re.MULTILINE),
        '标志性句式',
        '「这就够了」收尾',
        '改为落到具体行动建议或清晰结论',
    ),
    (
        re.compile(r'(?:先说结论|不绕弯子|一句话总结|先說結論|不繞彎子|一句話總結)'),
        '标志性句式',
        '自我标榜式开头',
        '删掉铺垫，直接抛出核心观点或事实',
    ),
    (
        re.compile(r'(?:你以为|你以為)[^。！？!?\n]{1,36}?(?:错|錯)[！!]'),
        '标志性句式',
        '「你以为……错！」套路转折',
        '改为平和指出常见误区与真实情况',
    ),
    (
        re.compile(r'(?:最狠的是|最硬的是|最绝的是|最炸的是|最牛的是|最狠的|最硬的|最絕的是|全网第一|绝对第一|行业第一|全網第一|絕對第一|行業第一)'),
        '标志性句式',
        '夸张定语或绝对化包装',
        '去掉「最」「第一」等绝对化修饰，用客观事实替代',
    ),
    (
        re.compile(r'(?:告诉你一个扎心的真相|告訴你一個扎心的真相)'),
        '标志性句式',
        '「告诉你一个扎心的真相」开场',
        '删掉套路开场，直接呈现真实问题',
    ),
    (
        re.compile(r'(?:补上了最后一块拼图|補上了最後一塊拼圖)'),
        '标志性句式',
        '「补上了最后一块拼图」收尾',
        '直接说明补齐了哪一环及带来的实际变化',
    ),
    (
        re.compile(r'(?:不仅|不僅)[^。！？!?\n]{1,42}?(?:简直是|簡直是)'),
        '标志性句式',
        '「不仅……简直是」突兀拔高递进',
        '用具体细节平实展开，避免强行拉高情绪',
    ),
    (
        re.compile(r'(?:我守着你|记住这个感觉|我守著你|記住這個感覺)'),
        '标志性句式',
        '硬凑亲密感表达',
        '改为符合人设边界的真诚沟通语气',
    ),
    (
        re.compile(r'(?:[「“"](?:嗯|不去|我知道|好的|行|没事|沒事)[」”"][。，、\s]*){2,}'),
        '标志性句式',
        '超短敷衍对话模拟',
        '改为自然完整的对话或直接叙述场景',
    ),
    # 结构习惯
    (
        re.compile(r'[拆盘点理掰贴筛盤點貼篩][、，,/\s]+[拆盘点理掰贴筛盤點貼篩](?:[、，,/\s]+[拆盘点理掰贴筛盤點貼篩])*'),
        '结构习惯',
        '无宾语单字动词罗列',
        '把每个动词补全为完整短语，避免读成病句',
    ),
    (
        re.compile(r'(?:任务|任務)\s*[1-9一二三四五六七八九]\s*[:：]'),
        '结构习惯',
        '「任务 1: / 任务 2:」清单体',
        '改为自然段落或步骤叙述',
    ),
    (
        re.compile(r'(?:死死的|死死地|狠狠地|狠狠的)'),
        '结构习惯',
        '副词堆砌',
        '删去夸张副词，用具体动词表达力度',
    ),
    # 其他特征
    (
        re.compile(r'的存在(?=[，。！？!?\s]|$)'),
        '其他特征',
        '「……的存在」表达',
        '删去「的存在」，直接主谓表达',
    ),
    (
        re.compile(r'(?:很真实|更魔幻|很真實)'),
        '其他特征',
        '空洞递进词',
        '用具体对比事实推进，不靠标签硬拔递进',
    ),
    (
        re.compile(r'(?:好像在问今天吃什么|好像在問今天吃什麼)'),
        '其他特征',
        '夸张网络化比喻',
        '改为贴合真实场景的自然描写',
    ),
    # 融合 gameworld-science-koubo / dbs-ai-check 去 AI 指纹项
    (
        re.compile(r'(?:很多人|大家|你|对方)?(?:看到这里|听到这里|列完|算完|看完)[^。！？\n]{0,8}?(?:会沉默|会愣一下|会倒吸一口凉气|可能也会愣)'),
        'AI指纹',
        '替读者演假反应',
        '不要替读者描写现场反应，改为客观推测结果（如「列完常常会发现」）',
    ),
    (
        re.compile(r'(?:你值得拥有|你值得更好|你值得被|你值得拥有更好的)[^。！？\n]{0,18}[。！!]?\s*$', re.MULTILINE),
        'AI指纹',
        '「你值得」式鸡汤收尾',
        '金句或行动建议后直接收尾署名，不加鸡汤祝福句',
    ),
)

# Quantified density rules (判密度，不判有无 — from gameworld-science-koubo/references/ai-flavor.md)
_DENSITY_RULES: tuple[tuple[str, re.Pattern[str], int, str, str], ...] = (
    (
        'flip_count',
        re.compile(r'(?:不是[^。！？!?\n]{1,36}?[，,、]?\s*(?:而是|是)|不在[^。！？!?\n]{1,28}?[，,、]?\s*是)'),
        3,
        '翻转句式过密（「不是 X，是 Y」）',
        '判密度原则：全篇建议 ≤3 次；保留最强的 1 处核心判断，其余改为直陈句',
    ),
    (
        'step_word_count',
        re.compile(r'(?:很多人|有人会问|有人说|大家总|大家都|大家常)'),
        2,
        '「很多人/大家」台阶词过密',
        '判密度原则：全篇建议 ≤2 次；仅保留开场建立误解的 1 处，其余改为不指认人群的陈述',
    ),
    (
        'elevate_count',
        re.compile(r'(?:本质上|归根结底|说到底|更根本的|从根本上说)'),
        1,
        '升维词过密（硬凑深刻）',
        '判密度原则：全篇建议 ≤1 次；删掉多余升维词，直接说结论',
    ),
)

_ORAL_TRANSLATIONESE_RE = re.compile(r'对于[^，。！？\n]{1,12}而言|基于[^，。！？\n]{1,12}进行')


def _excerpt(text: str, start: int, end: int) -> str:
    left = max(0, start - 18)
    right = min(len(text), end + 18)
    snippet = text[left:right].replace('\n', ' ').strip()
    return ('…' if left > 0 else '') + snippet + ('…' if right < len(text) else '')


def scan_anti_ai_style(payload: dict) -> list[dict]:
    """Scan title/cover/body/publish_copy for banned AI-flavor terms, structures & density."""
    hits: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    skill = str(payload.get('skill') or '')
    for field in ('title', 'cover', 'body', 'publish_copy'):
        raw = payload.get(field)
        if not isinstance(raw, str) or not raw.strip():
            continue
        for term, suggestion in _EXACT_VOCAB_TERMS:
            pos = raw.find(term)
            if pos != -1:
                key = (field, '高频词汇', term)
                if key not in seen:
                    seen.add(key)
                    hits.append({
                        'field': field,
                        'field_label': FIELD_LABELS[field],
                        'category': '高频词汇',
                        'matched': term,
                        'excerpt': _excerpt(raw, pos, pos + len(term)),
                        'suggestion': suggestion,
                    })
        for pattern, category, label, suggestion in _REGEX_RULES:
            matches = list(pattern.finditer(raw))
            if not matches:
                continue
            first = matches[0]
            matched_text = first.group(0).strip()
            detail_suggestion = suggestion
            if label == '「不是……而是……」句式' and len(matches) >= 2:
                detail_suggestion = f'全文出现 {len(matches)} 次，建议留一次最强判断或全部改写为直接陈述'
            key = (field, category, label)
            if key not in seen:
                seen.add(key)
                hits.append({
                    'field': field,
                    'field_label': FIELD_LABELS[field],
                    'category': category,
                    'matched': matched_text if len(matched_text) <= 28 else f'{label}（{matched_text[:24]}…）',
                    'excerpt': _excerpt(raw, first.start(), first.end()),
                    'suggestion': detail_suggestion,
                })

    # Quantified density check on body (判密度，不判有无)
    body = payload.get('body')
    if isinstance(body, str) and body.strip():
        for _stat_key, pattern, limit, label, suggestion in _DENSITY_RULES:
            matches = list(pattern.finditer(body))
            if len(matches) > limit:
                first = matches[0]
                key = ('body', 'AI指纹密度', label)
                if key not in seen:
                    seen.add(key)
                    hits.append({
                        'field': 'body',
                        'field_label': FIELD_LABELS['body'],
                        'category': 'AI指纹密度',
                        'matched': f'{label}（{len(matches)} 次，阈值 ≤{limit}）',
                        'excerpt': _excerpt(body, first.start(), first.end()),
                        'suggestion': suggestion,
                    })
        if skill in ('original-video-writer', 'viral-rewrite-writer'):
            m_tr = _ORAL_TRANSLATIONESE_RE.search(body)
            if m_tr:
                key = ('body', 'AI指纹', '口播书面翻译腔')
                if key not in seen:
                    seen.add(key)
                    hits.append({
                        'field': 'body',
                        'field_label': FIELD_LABELS['body'],
                        'category': 'AI指纹',
                        'matched': m_tr.group(0),
                        'excerpt': _excerpt(body, m_tr.start(), m_tr.end()),
                        'suggestion': '口播念起来偏书面翻译腔，建议换成嘴上会说的自然短句',
                    })
    return hits


def check_anti_ai_style(payload: dict) -> dict:
    hits = scan_anti_ai_style(payload)
    body = payload.get('body') if isinstance(payload.get('body'), str) else ''
    density_stats = {
        stat_key: len(pattern.findall(body))
        for stat_key, pattern, _limit, _label, _suggestion in _DENSITY_RULES
    }
    return {
        'id': 'anti_ai_style',
        'name': '去 AI 味表达检查',
        'passed': not hits,
        'blocking': False,
        'hit_count': len(hits),
        'style_hits': hits[:20],
        'density_stats': density_stats,
    }
