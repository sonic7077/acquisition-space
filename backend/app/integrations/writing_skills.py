"""Unified P0 integration for `gameworld-science-koubo` (5-route oral script skeletons,
5-gate review checks, delivery pack) and `writing-agent-pro` (7 anonymous insurance/finance
style packs, primary+secondary compatibility matrix, and writing-crystal injection)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
KOUBO_SKILL_ROOT = REPO_ROOT / 'skills' / 'gameworld-science-koubo'
WAP_SKILL_ROOT = REPO_ROOT / 'skills' / 'writing-agent-pro'

# ---------------------------------------------------------------------------
# 1. `gameworld-science-koubo`: 5-Route Oral Classification & Skeletons
# ---------------------------------------------------------------------------

KOUBO_ROUTES: tuple[dict[str, Any], ...] = (
    {
        'id': 'auto',
        'name': '智能自动分流（推荐）',
        'short_label': '自动分流',
        'audience_question': '按当前选题自动判定走解释型还是决策型骨架',
        'skeleton': '自动识别 A / B1 / B2 / C / D / E',
        'uses_worldview': False,
        'description': '系统先判定“观众要理解还是要动手”，避免科普讲成清单或决策硬建世界观。',
    },
    {
        'id': 'A',
        'name': 'A 解释型 · 游戏世界观三层通关',
        'short_label': 'A 解释型',
        'audience_question': '这是怎么回事？（原理/机制/条款概念）',
        'skeleton': '七段式 · 冷开场 → 专属世界观+三层地图 → 逐层拆解 → 回到现实 → 三条建议 → 金句',
        'uses_worldview': True,
        'description': '适合免赔额、等待期、现金价值、预定利率、大数法则、医保目录等抽象机制，支持 600–1000 字短集变体。',
    },
    {
        'id': 'B1',
        'name': 'B1 人群已决型 · 时间线三档（清单前置）',
        'short_label': 'B1 已决型',
        'audience_question': '我想买 X，哪个好 / 配几样 / 大概多少钱？',
        'skeleton': '五段式 · 反差钩子 → 前 200 字直接给清单与量级 → 三档时间点 → 量级+上限+摊月 → 底线金句',
        'uses_worldview': False,
        'description': '不建世界观。观众已决定要买，开头 200 字内直接给配置位置和价格量级，再按人生时间节点拆动作。',
    },
    {
        'id': 'B2',
        'name': 'B2 人群待唤型 · 资产—威胁—工具链（先移焦）',
        'short_label': 'B2 待唤型',
        'audience_question': '我想给我妈/给孩子/给家人买一份（线上流量主力）',
        'skeleton': '六段式 · 场景移焦判断句 → 把收入流算成钱 → 威胁×工具及边界 → 投保顺序 → 时间窗 → 接住孝顺+金句',
        'uses_worldview': False,
        'description': '不建世界观。先用判断句移焦（如“顺序是反的”），把家庭收入流算成钱，再讲每种工具管不到哪一段，清单后置。',
    },
    {
        'id': 'C',
        'name': 'C 体况型 · 一份材料走到底（五档核保齐全）',
        'short_label': 'C 体况型',
        'audience_question': '我有结节/乙肝/三高/体检异常，买不买得到？',
        'skeleton': '五段式 · 报告原文钩子 → 医学大白话去恐吓 → 五档结论齐全 → 投保顺序与留痕说明 → 今日三条动作',
        'uses_worldview': False,
        'description': '不建世界观。必须讲齐标准体/除外/加费/延期/拒保五档结论，说清智能与人工通道留痕差别，绝不把除外说成拒保。',
    },
    {
        'id': 'D',
        'name': 'D 测评型 · 拆价签（同条件对比）',
        'short_label': 'D 测评型',
        'audience_question': '两款产品差在哪 / 这个值不值 / 选哪个？',
        'skeleton': '五段式 · 价格/条款反差钩子 → 拆价签原理 → 同条件多维对比 → 主动说缺点与适用边界 → 决策金句',
        'uses_worldview': False,
        'description': '禁止凭直觉断言谁贵谁便宜；须同年龄/同保额/同缴费期比较，价格互有高低就明说，落回续保/责任/灵活性差异。',
    },
    {
        'id': 'E',
        'name': 'E 混合型 · 借景不建镇（≤60 秒借景）',
        'short_label': 'E 混合型',
        'audience_question': '既想搞懂底层机制，又想知道今天怎么动',
        'skeleton': '对照骨架为主 + 仅在机制段借一个生活场景比喻（≤60 秒）',
        'uses_worldview': True,
        'description': '主干走行动对照，只在最难懂的一段借用轻量场景比喻，不硬建整套虚构世界。',
    },
)

KOUBO_ROUTE_MAP: dict[str, dict[str, Any]] = {r['id']: r for r in KOUBO_ROUTES}

_ROUTE_C_RE = re.compile(
    r'结节|息肉|囊肿|乙肝|大三阳|小三阳|三高|高血压|高血脂|糖尿病|脂肪肝|甲状腺|乳腺|'
    r'体检|异常|住院史|手术|术后|带病|体况|买不买得到|能买吗|能不能买|核保|除外|加费|延期|拒保'
)
_ROUTE_D_RE = re.compile(
    r'对比|评测|测评|PK|pk|vs|VS|哪款|选哪个|怎么选|值不值|划算|贵在哪|便宜|差在哪|'
    r'保到70岁|保终身|两款|三款|和.{1,10}比|特药金|优缺点|坑在哪'
)
_ROUTE_B2_RE = re.compile(
    r'给我妈|给父母|给爸妈|给老人|给妈妈|给爸爸|给孩子|给宝宝|给娃|给小孩|给新生儿|婴儿|'
    r'给老公|给老婆|给爱人|给家人|孝顺|先保谁|家庭支柱|先给谁买'
)
_ROUTE_B1_RE = re.compile(
    r'买什么|怎么买|怎么配|配置方案|配置清单|预算|多少钱|30岁|35岁|40岁|50岁|60岁|'
    r'女生|男生|新手爸妈|自由职业|单身|退休前|第一份保险|打工人|月薪|年入'
)
_ROUTE_A_RE = re.compile(
    r'是什么|怎么回事|原理|机制|怎么算|为什么|一口气讲清楚|免赔额|现金价值|等待期|犹豫期|宽限期|'
    r'预定利率|大数法则|偿付能力|理赔调查|医保目录|通胀|通货膨胀|杠杆|复利|准备金|再保险|怎么赚钱'
)


def classify_koubo_route(topic: str, reference_text: str = '') -> dict[str, Any]:
    """Deterministic Step-0 classifier from `gameworld-science-koubo/references/routing.md`."""
    hay = f'{topic or ""}\n{(reference_text or "")[:600]}'
    if _ROUTE_C_RE.search(hay):
        rid = 'C'
        reason = '识别到体检/结节/体况或投保资格判断信号，采用「C 体况型 · 一份材料走到底」，不建世界观并齐全列出五档结论。'
    elif _ROUTE_D_RE.search(hay):
        rid = 'D'
        reason = '识别到产品对比/责任测评/价值拆解信号，采用「D 测评型 · 拆价签」，要求同条件比较并主动说明局限。'
    elif _ROUTE_B2_RE.search(hay):
        rid = 'B2'
        reason = '识别到为家人/父母/孩子投保或需求尚待唤醒场景，采用「B2 人群待唤型」，先移焦算清家庭收入资产再给顺序。'
    elif _ROUTE_B1_RE.search(hay):
        rid = 'B1'
        reason = '识别到明确人群配置与预算清单需求，采用「B1 人群已决型」，前 200 字直接亮出配置清单与价格量级。'
    elif _ROUTE_A_RE.search(hay):
        rid = 'A'
        reason = '识别到保险/财经底层机制与专业概念解读需求，采用「A 解释型 · 七段式三层通关」建立易懂类比。'
    else:
        rid = 'B2'
        reason = '默认面向公域短视频观众，采用「B2 待唤型」先制造场景移焦与核心判断，再落到可执行保障动作。'
    meta = KOUBO_ROUTE_MAP[rid]
    return {
        'route': rid,
        'name': meta['name'],
        'short_label': meta['short_label'],
        'uses_worldview': meta['uses_worldview'],
        'reason': reason,
        'auto_detected': True,
    }


@lru_cache(maxsize=8)
def _read_skill_text(rel_path: str) -> str:
    p = REPO_ROOT / 'skills' / rel_path
    try:
        return p.read_text(encoding='utf-8') if p.is_file() else ''
    except OSError:
        return ''


def _extract_md_section(md: str, heading_prefix: str, max_chars: int = 1600) -> str:
    if not md:
        return ''
    idx = md.find(heading_prefix)
    if idx < 0:
        return ''
    sub = md[idx:]
    # Stop before next sibling level-2 heading (`\n## `)
    m = re.search(r'\n##\s+(?!#)', sub[len(heading_prefix):])
    if m:
        sub = sub[:len(heading_prefix) + m.start()]
    return sub.strip()[:max_chars]


def build_koubo_prompt_block(
    route: str | None,
    topic: str,
    *,
    reference_text: str = '',
    world_name: str = '',
    short_mode: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Compose authentic `gameworld-science-koubo` prompt guidance for oral video writers."""
    req = (route or 'auto').strip()
    if req not in KOUBO_ROUTE_MAP:
        req = 'auto'
    if req == 'auto':
        resolved = classify_koubo_route(topic, reference_text)
    else:
        meta = KOUBO_ROUTE_MAP[req]
        resolved = {
            'route': req,
            'name': meta['name'],
            'short_label': meta['short_label'],
            'uses_worldview': meta['uses_worldview'],
            'reason': f'已按指定口播分型执行：{meta["name"]}。',
            'auto_detected': False,
        }

    rid = resolved['route']
    routing_md = _read_skill_text('gameworld-science-koubo/references/routing.md')
    structure_md = _read_skill_text('gameworld-science-koubo/references/structure.md')

    clean_world = re.sub(r'(?i)地球\s*online|地球\s*ol|生产力\s*online', '', (world_name or '').strip()).strip()
    if rid in ('A', 'E') and not clean_world:
        clean_world = '守夜镇'

    if rid == 'A':
        skeleton_ref = _extract_md_section(structure_md, '## 9. 短集变体' if short_mode else '## 1. 段一', 1400)
        route_guide = (
            f'本篇判定为【A 解释型 · 三层通关】，使用专属类比世界「{clean_world}」（严禁出现「地球Online/生产力Online」等他人品牌词）。\n'
            '结构顺序：冷开场反差故事/对照 → 进入专属世界观并亮出由浅入深三层（或短集一层核心类比）→ 先演故事再给术语命名 → 回到现实并人均化换算数字 → 与前文对应的可执行行动建议 → 一句话可截屏金句 + 本人署名。\n'
            + (f'官方结构参考：\n{skeleton_ref}\n' if skeleton_ref else '')
        )
    elif rid == 'B1':
        sec = _extract_md_section(routing_md, '### B1 已决型', 1400)
        route_guide = (
            '本篇判定为【B1 人群已决型 · 时间线三档】，严禁建虚构世界观！\n'
            '核心纪律：前 200 字直接给配置清单与价格量级，再按「现在 → 三年内 → 十年后」给专属节点与今日动作。\n'
            + (f'官方骨架参考：\n{sec}\n' if sec else '')
        )
    elif rid == 'B2':
        sec = _extract_md_section(routing_md, '### B2 待唤型', 1500)
        route_guide = (
            '本篇判定为【B2 人群待唤型 · 资产—威胁—工具链】，严禁建虚构世界观！\n'
            '核心纪律：先用真实对话/场景移焦并给判断句（如「这个顺序是反的」）→ 把家庭收入流算成具体金额 → 拆 2–3 种威胁对应工具及「它管不到哪一段」→ 按最怕哪一段排投保顺序 → 时间窗讲机制不恐吓 → 接住孝顺/顾虑并收金句。\n'
            + (f'官方骨架参考：\n{sec}\n' if sec else '')
        )
    elif rid == 'C':
        sec = _extract_md_section(routing_md, '## C 体况型', 1500)
        route_guide = (
            '本篇判定为【C 体况型 · 一份材料走到底】，严禁建虚构世界观！\n'
            '核心纪律：读报告原文 → 医学大白话去恐吓 → 讲齐「标准体 / 除外 / 加费 / 延期 / 拒保」五档结论（严禁把除外或延期说成拒保）→ 讲清智能渠道不留痕与人工渠道留档差别、投保顺序与资料整理 → 给出今日可执行的 3 条动作，附「以实际审核结论为准」。\n'
            + (f'官方骨架参考：\n{sec}\n' if sec else '')
        )
    elif rid == 'D':
        sec = _extract_md_section(routing_md, '## D 测评型', 1400)
        route_guide = (
            '本篇判定为【D 测评型 · 拆价签】，不硬建完整世界观！\n'
            '核心纪律：严禁凭直觉断言谁贵谁便宜；须同年龄/同保额/同缴费期比较，价格接近或互有高低就明说，将差异落在续保规则、责任范围、确定性与灵活性，并主动说明缺点与不适合谁。\n'
            + (f'官方骨架参考：\n{sec}\n' if sec else '')
        )
    else:
        route_guide = (
            f'本篇判定为【E 混合型 · 借景不建镇】：以行动对照骨架为主，仅在最难理解的机制段借用「{clean_world}」一个轻量场景（≤60 秒），讲完立刻回现实给动作。\n'
        )

    hard_rules = (
        '\n【科普口播交付硬规则（gameworld-science-koubo 实战规范）】\n'
        '1. 全程第二人称大白话，先给故事/场景再给专业术语，术语首次出现须紧跟大白话解释。\n'
        '2. 标点与读音硬禁令：正文分号（；）必须为 0（改用句号或逗号）；正文禁用「核」字（如「核保」统一改为「看身体状况 / 能不能过」，「核心」改为「关键」，「核对」改为「对一下」）；不加小标题、不加内联注音。\n'
        '3. 价格与合规红线：决策类费用只给量级（一年几百/几千）+ 合计上限 + 摊到每月换算，不虚构精确到十位的保费；严禁「一定赔/保证收益/绝对不会倒/肯定过」等绝对化承诺，不混用拒保/拒赔、中止/终止、保费/保额、报销/给付、等待期/犹豫期/宽限期。\n'
        '4. 去 AI 指纹密度约束：全篇「不是 X，是 Y」翻转句式最多 1–2 次，「很多人/有人/大家」当台阶最多 1–2 次，「本质上/归根结底/说到底」最多 1 次，禁用「你值得」式收尾与「看到这里会愣一下」式假反应描写。\n'
        '5. 严禁出现他人品牌词（如「地球Online」「地球OL」「生产力Online」），拿不准的数字不编造，改用保守范围或标注〔核〕待人工核实。'
    )
    block = f'\n【口播题材分流与骨架指导（{resolved["name"]}）】\n{route_guide}{hard_rules}\n'
    return block, {**resolved, 'world_name': clean_world if rid in ('A', 'E') else ''}


# ---------------------------------------------------------------------------
# 2. `writing-agent-pro`: 7 Anonymous Style Packs + Compatibility Matrix
# ---------------------------------------------------------------------------

STYLE_PACK_ORDER: tuple[str, ...] = (
    '家庭保险测评型',
    '保险小白教练型',
    '普通人理财陪伴型',
    '反共识短句拆解型',
    '行动清单教练型',
    '温柔案例陪伴型',
    '长期主义书信型',
)

STYLE_PACK_BRIEF: dict[str, dict[str, str]] = {
    '反共识短句拆解型': {
        'fit': '商业逻辑、财经观点、保险底层逻辑',
        'tagline': '用短句和公式拆掉表面共识',
        'opening': '直接判断 / 反问',
        'rhetoric': 'X不是Y、A-B=真问题、轻微锋利',
        'taboo': '情绪煽动、粗口、绝对承诺',
    },
    '行动清单教练型': {
        'fit': '从业方法、销售动作、团队管理、年度规划',
        'tagline': '结论先行，把问题拆成立刻执行的动作',
        'opening': '说白了 / 先做三步',
        'rhetoric': '数字清单、动作标准、催执行',
        'taboo': '长段散文、空泛价值观',
    },
    '保险小白教练型': {
        'fit': '保险入门、配置顺序、健康告知、投保规则',
        'tagline': '把保险问题拆成顺序和判断题',
        'opening': '高频问题 / 先别急',
        'rhetoric': '选择题比喻、优先级清单、熟人式建议',
        'taboo': '只推产品、不讲边界',
    },
    '家庭保险测评型': {
        'fit': '产品测评、理赔案例、适合人群与条款边界',
        'tagline': '把产品责任翻译成家庭能不能用',
        'opening': '数字 / 案例 / 问题',
        'rhetoric': '条款转译、适合不适合、数字锚点',
        'taboo': '只夸产品、承诺理赔或通过审核',
    },
    '普通人理财陪伴型': {
        'fit': '家庭资产、教育金、养老金、长期储备',
        'tagline': '从家庭钱包和生活安排讲长期钱',
        'opening': '生活场景 / 账户变化',
        'rhetoric': '钱的岗位、软策略、钱包感',
        'taboo': '确定性收益承诺、制造停售焦虑',
    },
    '温柔案例陪伴型': {
        'fit': '客户故事、成长转型、情绪安抚',
        'tagline': '用案例陪读者看见自己的选择',
        'opening': '如果你也 / 我见过',
        'rhetoric': '案例三段论、温和判断、鼓励收束',
        'taboo': '强命令、冷冰冰清单',
    },
    '长期主义书信型': {
        'fit': '个人品牌、长期主义、真诚信任表达',
        'tagline': '像写信一样讲真诚、长期和选择',
        'opening': '见信感 / 近况切入',
        'rhetoric': '悖论、自省、克制金句',
        'taboo': '硬销售、密集数字、强压迫',
    },
}


@lru_cache(maxsize=1)
def load_mix_matrix() -> dict[str, dict[str, str]]:
    """Parse `skills/writing-agent-pro/风格库/_混合兼容矩阵.md` into ok/caution/forbidden."""
    md = _read_skill_text('writing-agent-pro/风格库/_混合兼容矩阵.md')
    matrix: dict[str, dict[str, str]] = {}
    headers: list[str] = []
    for raw in md.splitlines():
        line = raw.strip()
        if not line.startswith('|'):
            continue
        cells = [c.strip() for c in line.strip('|').split('|')]
        if not headers:
            if len(cells) > 1 and ('主' in cells[0] or '辅' in cells[0]):
                headers = cells[1:]
            continue
        if all(set(c) <= {'-', ':', ' '} for c in cells):
            continue
        row_name = cells[0]
        if row_name not in STYLE_PACK_BRIEF:
            continue
        matrix[row_name] = {}
        for col_name, cell in zip(headers, cells[1:]):
            if col_name == row_name or cell == '-':
                matrix[row_name][col_name] = 'self'
            elif '✅' in cell:
                matrix[row_name][col_name] = 'ok'
            elif '⚠️' in cell:
                matrix[row_name][col_name] = 'caution'
            elif '❌' in cell:
                matrix[row_name][col_name] = 'forbidden'
            else:
                matrix[row_name][col_name] = 'caution'
    return matrix


@lru_cache(maxsize=1)
def load_style_packs() -> list[dict[str, Any]]:
    """Load the 7 anonymous style packs (recipes + crystals) from `skills/writing-agent-pro/风格库/`."""
    packs: list[dict[str, Any]] = []
    lib_dir = WAP_SKILL_ROOT / '风格库'
    for name in STYLE_PACK_ORDER:
        pdir = lib_dir / name
        recipe_path = pdir / '写作配方.md'
        recipe_text = recipe_path.read_text(encoding='utf-8').strip() if recipe_path.is_file() else ''
        crystal_dir = pdir / '写法晶体'
        crystals: list[dict[str, str]] = []
        if crystal_dir.is_dir():
            for cf in sorted(crystal_dir.glob('*.md')):
                if cf.name.startswith('_'):
                    continue
                crystals.append({
                    'id': cf.stem,
                    'title': cf.stem,
                    'text': cf.read_text(encoding='utf-8').strip(),
                })
        brief = STYLE_PACK_BRIEF.get(name, {})
        packs.append({
            'id': name,
            'name': name,
            'fit': brief.get('fit', ''),
            'tagline': brief.get('tagline', ''),
            'opening': brief.get('opening', ''),
            'rhetoric': brief.get('rhetoric', ''),
            'taboo': brief.get('taboo', ''),
            'recipe': recipe_text,
            'crystal_count': len(crystals),
            'crystals': crystals,
        })
    return packs


def validate_style_mix(
    primary_style: str | None,
    secondary_style: str | None = None,
    *,
    custom_pack_names: set[str] | None = None,
) -> dict[str, Any]:
    """Validate primary + optional secondary style mix against `_混合兼容矩阵.md`."""
    pri = (primary_style or '').strip()
    sec = (secondary_style or '').strip()
    custom_names = custom_pack_names or set()
    if not pri:
        if sec:
            return {'ok': False, 'status': 'missing_primary', 'message': '请先选择主风格包，再搭配辅助风格包'}
        return {'ok': True, 'status': 'none', 'message': ''}
    if pri not in STYLE_PACK_BRIEF and pri not in custom_names:
        return {'ok': False, 'status': 'unknown', 'message': f'未知的主风格包：{pri}'}
    if not sec or sec == pri:
        return {'ok': True, 'status': 'single', 'message': f'使用单一主风格：{pri}'}
    if sec not in STYLE_PACK_BRIEF and sec not in custom_names:
        return {'ok': False, 'status': 'unknown', 'message': f'未知的辅助风格包：{sec}'}
    if pri in custom_names or sec in custom_names:
        return {
            'ok': True,
            'status': 'ok',
            'message': f'个人专属风格「{pri}」+「{sec}（≤30% 点缀）」兼容可用。',
        }
    matrix = load_mix_matrix()
    status = matrix.get(pri, {}).get(sec, 'caution')
    if status == 'forbidden':
        return {
            'ok': False,
            'status': 'forbidden',
            'message': f'「{pri}」与「{sec}」在兼容矩阵中为禁止混搭（节奏与语气冲突），请更换辅助风格或单独使用主风格。',
        }
    if status == 'caution':
        return {
            'ok': True,
            'status': 'caution',
            'message': f'「{pri}」+「{sec}」属谨慎混搭：仅借一句钩子或收束点缀，不改变主风格结构与禁忌。',
        }
    return {
        'ok': True,
        'status': 'ok',
        'message': f'「{pri}（≥70% 管结构）」+「{sec}（≤30% 借钩子/修辞）」兼容良好。',
    }


def _pick_relevant_crystals(
    crystals: list[dict[str, str]],
    query: str,
    limit: int,
    *,
    require_match: bool = False,
) -> list[dict[str, str]]:
    if not crystals or limit <= 0:
        return []
    tokens = {t for t in re.findall(r'[\u4e00-\u9fa5]{2,4}|[A-Za-z0-9]{2,}', query or '') if len(t) >= 2}
    scored: list[tuple[int, int, dict[str, str]]] = []
    for idx, c in enumerate(crystals):
        hay = c['title'] + '\n' + c.get('topic', '') + '\n' + c['text']
        score = sum(1 for tok in tokens if tok in hay)
        if require_match and score <= 0:
            continue
        scored.append((score, -idx, c))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [item[2] for item in scored[:limit]]


def build_style_pack_prompt_block(
    primary_style: str | None,
    secondary_style: str | None,
    skill: str,
    topic: str,
    *,
    reference_text: str = '',
    extra_crystals: list[dict[str, str]] | None = None,
    custom_packs: list[dict[str, Any]] | None = None,
    oral_overlay: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Build authentic `writing-agent-pro` prompt block with recipe, mix constraints, and crystals.

    When `oral_overlay=True` (短视频口播/爆款复刻叠加风格包), the style pack governs tone/persona/taboos
    orthogonally while yielding structure and oral hygiene to `gameworld-science-koubo`, and caps crystals to 1.
    """
    pri = (primary_style or '').strip()
    sec = (secondary_style or '').strip()
    if sec == pri:
        sec = ''
    custom_map = {str(p['name']): p for p in (custom_packs or []) if p.get('name')}
    verdict = validate_style_mix(pri, sec, custom_pack_names=set(custom_map.keys()))
    if not verdict['ok']:
        raise ValueError(verdict['message'])
    if not pri:
        return '', {}

    pack_map = {p['id']: p for p in load_style_packs()}
    for cname, cpack in custom_map.items():
        pack_map[cname] = {**cpack, 'crystals': []}
    pri_pack = pack_map[pri]
    all_crystals = [*(extra_crystals or []), *(pri_pack.get('crystals') or [])]
    crystal_limit = 1 if (oral_overlay or skill == 'moments-writer') else (2 if skill == 'tietu-writer' else 3)
    picked = _pick_relevant_crystals(all_crystals, f'{topic}\n{reference_text[:600]}', crystal_limit)

    if oral_overlay:
        parts = [
            f'\n【口播叠加文风指导（与五分法正交协作 · 主文风：{pri}'
            + (f' + 辅助点缀：{sec}' if sec else '')
            + '）】',
            '正交优先级裁决：口播骨架顺序、字数节奏与口播硬规范（正文 0 分号、避用「核」字、价格给量级+摊月、全口语短句）一律以「口播五分法」优先；'
            '以下风格包仅负责说话语气、人设温度、句式节奏与禁忌边界，绝不改写成书面长文。',
            '匿名边界：严禁冒充任何作者/机构、严禁照搬原句、严禁硬推销 CTA、严禁承诺收益/理赔/核保结果。',
            f'\n[主文风配方 · {pri}]\n{pri_pack["recipe"][:1800]}',
        ]
    else:
        parts = [
            f'\n【写作风格包指导（writing-agent-pro · 主风格：{pri}'
            + (f' + 辅助风格：{sec}（占比 ≤30%）' if sec else '')
            + '）】',
            '匿名边界：只学习以下抽象结构、节奏与句式骨架，严禁冒充任何作者/机构、严禁照搬原句、严禁写「欢迎咨询/快来找我买/限时优惠」等硬推销 CTA、严禁承诺收益/理赔/核保结果。',
            f'\n[主风格配方 · {pri}（决定全文结构、节奏与禁忌）]\n{pri_pack["recipe"]}',
        ]
    if sec:
        sec_pack = pack_map[sec]
        mix_note = (
            '谨慎混搭：仅借 1 句钩子或收束，绝不改变主风格骨架；凡与主风格禁忌冲突的辅助元素一律丢弃。'
            if verdict['status'] == 'caution'
            else '辅助风格仅贡献钩子、金句、比喻或反差判断，占比不超过 30%；凡与主风格禁忌冲突的元素一律丢弃。'
        )
        parts.append(
            f'\n[辅助风格点缀 · {sec}]\n{mix_note}\n'
            f'定位：{sec_pack["tagline"]}｜开头参考：{sec_pack["opening"]}｜核心修辞：{sec_pack["rhetoric"]}'
        )
    if picked:
        if oral_overlay:
            parts.append('\n[口播轻量写法晶体（仅限 1 条 · 只借开场钩子/反差转折，严格转成口语短句，绝不照抄书面段落）]')
        else:
            parts.append('\n[精选写法晶体骨架（仅复用可填空结构，不得照抄原文）]')
        for c in picked:
            parts.append(f'--- 晶体：{c["title"]} ---\n{c["text"][:600]}')

    # Attach lightweight structure reminder for moments/gzh/tietu
    if skill == 'moments-writer':
        parts.append('\n朋友圈篇幅建议：3–12 行，段落留呼吸空行，结尾克制无硬 CTA。')
    elif skill == 'gzh-writer':
        parts.append('\n公众号规范：结构清晰、数据事实留口径与边界说明，结尾落回读者行动或温和观点，不写硬推销。')

    meta = {
        'primary_style': pri,
        'secondary_style': sec or None,
        'mix_status': verdict['status'],
        'mix_note': verdict['message'],
        'crystals_used': [c['title'] for c in picked],
        'oral_overlay': oral_overlay,
    }
    return '\n'.join(parts) + '\n', meta


def apply_writing_skill_strategy(
    ctx: dict[str, Any],
    *,
    skill: str,
    topic: str,
    reference_text: str = '',
    koubo_route: str | None = None,
    world_name: str = '',
    primary_style: str | None = None,
    secondary_style: str | None = None,
    db=None,
    user=None,
) -> dict[str, Any]:
    """Attach `gameworld-science-koubo`, orthogonal `writing-agent-pro` style packs (for both article & oral),
    38-topic user/built-in crystals (dose-capped for oral), and account-isolated writer evolution preferences."""
    oral_skills = {'original-video-writer', 'viral-rewrite-writer'}
    article_skills = {'gzh-writer', 'tietu-writer', 'moments-writer'}
    strategy: dict[str, Any] = {}

    if skill in oral_skills and (koubo_route or world_name):
        wl = ctx.get('word_limit')
        short_mode = bool(wl and int(wl) <= 1200)
        block, meta = build_koubo_prompt_block(
            koubo_route or 'auto',
            topic,
            reference_text=reference_text,
            world_name=world_name,
            short_mode=short_mode,
        )
        if block:
            ctx['prompt'] += block
            strategy['koubo'] = meta

    # Resolve user's bound default style pack for this writer when caller did not pick one explicitly
    effective_primary = (primary_style or '').strip()
    bound_default_pack = False
    if not effective_primary and db is not None and user is not None and skill in (oral_skills | article_skills):
        from .. import writing_evolution as we
        overlay = we.get_user_writer_overlay(db, user, skill)
        if overlay and overlay.get('default_style_pack'):
            effective_primary = str(overlay['default_style_pack']).strip()
            bound_default_pack = True

    crystals_injected = False
    if skill in (article_skills | oral_skills) and (effective_primary or secondary_style):
        extra_crystals: list[dict[str, str]] = []
        custom_packs: list[dict[str, Any]] = []
        if db is not None and user is not None:
            from .. import writing_evolution as we
            custom_packs = we.list_user_custom_style_packs(db, user)
            if effective_primary:
                extra_crystals = we.load_user_crystals(db, user, effective_primary)
        try:
            block, meta = build_style_pack_prompt_block(
                effective_primary,
                secondary_style,
                skill,
                topic,
                reference_text=reference_text,
                extra_crystals=extra_crystals,
                custom_packs=custom_packs,
                oral_overlay=(skill in oral_skills),
            )
        except ValueError:
            if bound_default_pack:
                # If a bound default custom pack was later deleted, gracefully skip instead of blocking generation
                block, meta = '', {}
            else:
                raise
        if block:
            ctx['prompt'] += block
            if bound_default_pack:
                meta['from_writer_default'] = True
            strategy['style_pack'] = meta
            crystals_injected = bool(meta.get('crystals_used'))

    # P2: Auto-inject topic-matched 38-topic crystals when no style pack already injected crystals
    if not crystals_injected and skill in (article_skills | oral_skills) and db is not None and user is not None:
        from .. import writing_evolution as we
        query_text = f'{topic}\n{reference_text[:600]}'
        topic_tag = we.classify_corpus_topic(topic, reference_text[:400])
        user_crystals = we.load_user_crystals(db, user)
        builtin_crystals: list[dict[str, str]] = []
        for p in load_style_packs():
            builtin_crystals.extend(p.get('crystals') or [])
        all_pool = [*user_crystals, *builtin_crystals]
        limit = 1 if (skill in oral_skills or skill == 'moments-writer') else (2 if skill == 'tietu-writer' else 3)
        auto_picked = _pick_relevant_crystals(all_pool, f'{topic_tag} {query_text}', limit, require_match=True)
        if auto_picked:
            if skill in oral_skills:
                c_parts = [
                    f'\n【38主题自动匹配口播晶体（命中主题：{topic_tag} · 仅限 1 条）】',
                    '仅可轻量借鉴其开场钩子或反差金句，严格转成口语短句并服从口播五分法骨架，绝不照抄书面长文。',
                ]
            else:
                c_parts = [
                    f'\n【38主题自动匹配写法晶体骨架（命中主题：{topic_tag} · 仅复用可填空结构）】',
                ]
            for c in auto_picked:
                c_parts.append(f'--- 晶体：{c["title"]} ---\n{c["text"][:500]}')
            ctx['prompt'] += '\n'.join(c_parts) + '\n'
            strategy['auto_crystals'] = {
                'topic': topic_tag,
                'titles': [c['title'] for c in auto_picked],
            }

    # Inject account-isolated adopted writer evolution rules + distilled personal preferences
    if db is not None and user is not None:
        from .. import writing_evolution as we
        pref_block, pref_keys = we.build_user_preference_prompt_block(
            db, user, primary_style=effective_primary or primary_style, skill=skill,
        )
        if pref_block:
            ctx['prompt'] += pref_block
            strategy['user_preferences'] = pref_keys

    if strategy:
        ctx['writing_strategy'] = strategy
    return ctx


# ---------------------------------------------------------------------------
# 3. P0-1: 5-Gate Review Checks & Delivery Pack (Verify List + TTS Glossary)
# ---------------------------------------------------------------------------

def _snippet(text: str, start: int, end: int) -> str:
    left = max(0, start - 16)
    right = min(len(text), end + 16)
    s = text[left:right].replace('\n', ' ').strip()
    return ('…' if left > 0 else '') + s + ('…' if right < len(text) else '')


_COMPETITOR_BRAND_RE = re.compile(r'地球\s*(?:Online|OL|online|ol)|生产力\s*(?:Online|online)')
_HE_CHAR_RE = re.compile(r'[\u4e00-\u9fa5]{0,2}核[\u4e00-\u9fa5]{0,2}')
_ABSOLUTE_PROMISE_RE = re.compile(
    r'一定赔|一定能赔|肯定赔|百分百赔|100%赔|保证收益|稳赚不赔|绝对不会倒|肯定能过|一定能过|一定能买|包过|必然便宜|天然更贵|绝对安全'
)
_HARD_CTA_RE = re.compile(r'限时优惠|快来找我买|抓紧上车|马上停售|再不买就晚了|最后上车机会|欢迎来买')
_EXCLUDED_EQ_REJECT_RE = re.compile(r'除外(?:就是|等于|相当于|其实就是)拒保|延期(?:就是|等于)拒保')
_SUICIDE_CI_RE = re.compile(r'重疾险[^。\n]{0,40}两年内自杀|两年内自杀[^。\n]{0,40}重疾险')
_DIAGNOSIS_PAY_RE = re.compile(r'确诊即赔|确诊就赔')
_DIAGNOSIS_QUALIFY_RE = re.compile(r'手术|状态|180\s*天|约定|三类|不是所有|并非所有|不等于|分情况|重疾定义')
_REIMBURSE_ALL_RE = re.compile(r'花多少报多少|全额报销')
_REIMBURSE_QUALIFY_RE = re.compile(r'免赔额|报销范围|目录|比例|不能按全额|不是无条件|社保内|限额')
_UNRESOLVED_CHECK_RE = re.compile(r'〔核〕|\[待核\]|【待核】')
_EXACT_RATE_RE = re.compile(r'(?:一年|每年|保费)[^，。！？\n]{0,8}?[1-9]\d{2,4}\s*元')


def check_koubo_oral_hygiene(payload: dict[str, Any]) -> dict[str, Any]:
    """Gate 3 & 4 oral delivery checks from `gameworld-science-koubo`:
    semicolons == 0, no '核' in spoken body, dash/colon density, no competitor brand leaks."""
    body = str(payload.get('body') or '')
    issues: list[dict[str, str]] = []
    cleaned_body = body

    # 1. Semicolons must be 0 in spoken scripts
    semi_matches = list(re.finditer(r'[；;]', body))
    if semi_matches:
        issues.append({
            'type': '口播标点',
            'matched': f'分号（共 {len(semi_matches)} 处）',
            'excerpt': _snippet(body, semi_matches[0].start(), semi_matches[0].end()),
            'suggestion': '口播念不出分号停顿，正文分号须清零，请改为句号或逗号。',
        })
        cleaned_body = re.sub(r'[；;]', '。', cleaned_body)

    # 2. '核' character taboo in oral body
    he_matches = list(_HE_CHAR_RE.finditer(body))
    if he_matches:
        samples = list(dict.fromkeys(m.group(0) for m in he_matches))[:5]
        issues.append({
            'type': '口播禁字',
            'matched': f'正文含「核」字（共 {len(he_matches)} 处：{"、".join(samples)}）',
            'excerpt': _snippet(body, he_matches[0].start(), he_matches[0].end()),
            'suggestion': '口播正文建议将「核保」改为「看身体状况/能不能过」，「核心」改为「关键」，「核对」改为「对一下」。',
        })

    # 3. Excessive dashes or colons
    dash_count = len(re.findall(r'——|--', body))
    colon_count = len(re.findall(r'[：:]', body))
    if dash_count > 8:
        issues.append({
            'type': '口播标点',
            'matched': f'破折号偏多（{dash_count} 处，建议 ≤8）',
            'excerpt': '全篇破折号超过 8 处，句子偏书面依赖标点停顿',
            'suggestion': '把部分破折号拆成独立短句或改用自然口语过渡。',
        })
    if colon_count > 10:
        issues.append({
            'type': '口播标点',
            'matched': f'冒号偏多（{colon_count} 处，建议 ≤10）',
            'excerpt': '全篇冒号超过 10 处，朗读容易像清单播报',
            'suggestion': '改为口语连接词（如「说白了」「意思是」「比如」）。',
        })

    # 4. Competitor brand leak
    brand_m = _COMPETITOR_BRAND_RE.search(body + '\n' + str(payload.get('title') or ''))
    if brand_m:
        issues.append({
            'type': '品牌隔离',
            'matched': brand_m.group(0),
            'excerpt': _snippet(body or str(payload.get('title') or ''), brand_m.start(), brand_m.end()),
            'suggestion': '「地球Online/生产力Online」为参考范式品牌词，绝不进成稿，请替换为你自己的专属世界名或直接删去。',
        })

    # 5. Exact RMB premium quote caution (decision scripts)
    rate_m = _EXACT_RATE_RE.search(body)
    if rate_m:
        issues.append({
            'type': '费率口径',
            'matched': rate_m.group(0),
            'excerpt': _snippet(body, rate_m.start(), rate_m.end()),
            'suggestion': '费率随年龄/地区/产品变化，口播建议改用量级+上限+摊月换算，或明确注明测算条件。',
        })

    out: dict[str, Any] = {
        'id': 'koubo_oral_hygiene',
        'name': '口播标点与用字复审',
        'passed': not issues,
        'blocking': False,
        'hit_count': len(issues),
        'issues': issues,
        'semicolon_count': len(semi_matches),
        'he_char_count': len(he_matches),
    }
    if semi_matches and cleaned_body != body:
        out['cleaned_fields'] = {'body': cleaned_body}
    return out


def check_insurance_fact_compliance(payload: dict[str, Any]) -> dict[str, Any]:
    """Gate 1 fact accuracy & compliance review from `gameworld-science-koubo` + `writing-agent-pro`."""
    full_text = '\n'.join(str(payload.get(f) or '') for f in ('title', 'cover', 'body', 'publish_copy'))
    body = str(payload.get('body') or '')
    issues: list[dict[str, str]] = []

    for m in _ABSOLUTE_PROMISE_RE.finditer(full_text):
        issues.append({
            'type': '绝对化承诺',
            'matched': m.group(0),
            'excerpt': _snippet(full_text, m.start(), m.end()),
            'suggestion': '金融/保险合规红线：不得承诺一定赔、保证收益、肯定能过或天然更贵/便宜，请改为客观条件与制度说明。',
        })
        if len(issues) >= 3:
            break

    m_cta = _HARD_CTA_RE.search(full_text)
    if m_cta:
        issues.append({
            'type': '硬推销话术',
            'matched': m_cta.group(0),
            'excerpt': _snippet(full_text, m_cta.start(), m_cta.end()),
            'suggestion': '去掉制造焦虑或硬推销黑名单词，改为客观风险提示或轻引导。',
        })

    m_ex = _EXCLUDED_EQ_REJECT_RE.search(body)
    if m_ex:
        issues.append({
            'type': '术语硬伤',
            'matched': m_ex.group(0),
            'excerpt': _snippet(body, m_ex.start(), m_ex.end()),
            'suggestion': '除外/延期不等于拒保：除外是指某部位或特定疾病不赔、其他照常承保；延期是暂缓等复查后再议。',
        })

    m_sui = _SUICIDE_CI_RE.search(body)
    if m_sui:
        issues.append({
            'type': '举例归属',
            'matched': '重疾险与「两年内自杀」混用',
            'excerpt': _snippet(body, m_sui.start(), m_sui.end()),
            'suggestion': '「投保两年内自杀」属寿险身故免责，不属于重疾险常见免责（重疾常见免责为故意犯罪、酒驾、吸毒等）。',
        })

    m_diag = _DIAGNOSIS_PAY_RE.search(body)
    if m_diag and not _DIAGNOSIS_QUALIFY_RE.search(body):
        issues.append({
            'type': '概念限定',
            'matched': m_diag.group(0),
            'excerpt': _snippet(body, m_diag.start(), m_diag.end()),
            'suggestion': '重疾险并非全部「确诊即赔」，还包含实施约定手术、达到约定状态并持续一定天数（如 180 天），建议补充限定避免误导。',
        })

    m_reim = _REIMBURSE_ALL_RE.search(body)
    if m_reim and not _REIMBURSE_QUALIFY_RE.search(body):
        issues.append({
            'type': '概念限定',
            'matched': m_reim.group(0),
            'excerpt': _snippet(body, m_reim.start(), m_reim.end()),
            'suggestion': '医疗险存在免赔额、报销比例和药品/医院目录范围，不宜笼统写成无条件「花多少报多少」或「全额报销」。',
        })

    m_brand = _COMPETITOR_BRAND_RE.search(full_text)
    if m_brand:
        issues.append({
            'type': '品牌隔离',
            'matched': m_brand.group(0),
            'excerpt': _snippet(full_text, m_brand.start(), m_brand.end()),
            'suggestion': '删除参考博主的品牌命名，避免侵权或出戏。',
        })

    unverified = list(_UNRESOLVED_CHECK_RE.finditer(body))
    if unverified:
        issues.append({
            'type': '待核实标记',
            'matched': f'正文仍残留 {len(unverified)} 处〔核〕/[待核] 标记',
            'excerpt': _snippet(body, unverified[0].start(), unverified[0].end()),
            'suggestion': '请核实相关数据并删去〔核〕/[待核] 标记后再进入发布或配音录制。',
        })

    return {
        'id': 'insurance_fact_compliance',
        'name': '保险专业事实与合规复审',
        'passed': not issues,
        'blocking': False,
        'hit_count': len(issues),
        'issues': issues[:10],
    }


_PRONUNCIATION_DICT: tuple[tuple[str, str, str], ...] = (
    ('给付', 'jǐ fù', '「给」读第三声 jǐ，不读 gěi（定额给付/给付型）'),
    ('重疾', 'zhòng jí', '「重」读第四声 zhòng，不读 chóng'),
    ('重创', 'zhòng chuāng', '两字均读第四声，不读 chóng chuàng'),
    ('结节', 'jié jié', '两个第二声，口播清晰咬字'),
    ('复效', 'fù xiào', '合同中止后申请恢复效力，注意与「失效」区分字幕'),
    ('中止', 'zhōng zhǐ', '与「终止」同音异义（中止可复效，终止合同结束），建议配字幕强调'),
    ('终止', 'zhōng zhǐ', '与「中止」同音异义（终止指合同彻底结束），建议配字幕强调'),
    ('免责', 'miǎn zé', '免除保险人责任条款，咬字清晰防字幕误识别为「免则」'),
    ('乙肝', 'yǐ gān', '注意字幕勿被识别为「已干」'),
    ('保费', 'bǎo fèi', '每年交的钱；口播重音与「保额」明确区分'),
    ('保额', 'bǎo é', '最高赔付额度；与「保费」明确区分'),
    ('免赔额', 'miǎn péi é', '理赔门槛线，三个字清晰停顿'),
    ('犹豫期', 'yóu yù qī', '签收后可无损退保期，区别于「等待期」'),
    ('等待期', 'děng dài qī', '生效后初期观察期，区别于「犹豫期/宽限期」'),
    ('宽限期', 'kuān xiàn qī', '续期交费宽限日，区别于「等待期」'),
    ('核保', 'hé bǎo', '正文口播建议换为「看身体状况/能不能过」；如保留须读 hé bǎo'),
    ('特药', 'tè yào', '特定药品（如癌症靶向药/免疫药），防字幕误听为「特要」'),
    ('靶向', 'bǎ xiàng', '「靶」读第三声 bǎ'),
    ('趸交', 'dǔn jiāo', '一次性交清保费，「趸」读第三声 dǔn'),
    ('现金价值', 'xiàn jīn jià zhí', '退保时可拿回的金额，首次出现建议紧跟大白话解释'),
    ('偿付能力', 'cháng fù néng lì', '「偿」读第二声 cháng'),
)

_FACT_NUM_RE = re.compile(
    r'[^，。！？；\n]{0,14}(?:\d+(?:\.\d+)?\s*(?:%|％|万元|万|亿元|亿|元|倍|年|天|个月|岁|级|档)|20[12]\d\s*年)[^，。！？；\n]{0,14}'
)


def _num_to_spoken_hint(token: str) -> str | None:
    m_year = re.fullmatch(r'(20[12]\d)', token)
    if m_year:
        digits = {'0': '零', '1': '一', '2': '二', '3': '三', '4': '四', '5': '五', '6': '六', '7': '七', '8': '八', '9': '九'}
        return ''.join(digits[c] for c in token) + ' 年'
    m_pct = re.fullmatch(r'(\d+(?:\.\d+)?)\s*[%％]', token)
    if m_pct:
        return f'百分之 {m_pct.group(1)}'
    return None


def analyze_delivery_pack(payload: dict[str, Any]) -> dict[str, Any]:
    """Generate Gate-4 delivery helpers: 《待核实数据清单》 + 《配音易错词表》 + detected route."""
    title = str(payload.get('title') or '')
    body = str(payload.get('body') or '')
    skill = str(payload.get('skill') or '')
    full = f'{title}\n{body}'

    # 1. Fact verification checklist
    verify_items: list[dict[str, str]] = []
    seen_snippets: set[str] = set()
    for m in _UNRESOLVED_CHECK_RE.finditer(body):
        snip = _snippet(body, m.start(), m.end())
        if snip not in seen_snippets:
            seen_snippets.add(snip)
            verify_items.append({'kind': '待核标记', 'excerpt': snip, 'tip': '正文含待核标记，请核实后删去标记'})
    for m in _FACT_NUM_RE.finditer(body):
        snip = m.group(0).strip('，。！？；、 ')
        if len(snip) < 4 or snip in seen_snippets:
            continue
        seen_snippets.add(snip)
        verify_items.append({'kind': '数据口径', 'excerpt': snip, 'tip': '核对最新条款、费率条件或数据统计时间口径'})
        if len(verify_items) >= 12:
            break

    # 2. Pronunciation / TTS glossary
    glossary: list[dict[str, str]] = []
    for term, pinyin, tip in _PRONUNCIATION_DICT:
        if term in full:
            glossary.append({'term': term, 'reading': pinyin, 'tip': tip})

    # Add up to 4 numeric spoken hints (years/percentages)
    seen_nums: set[str] = set()
    for m in re.finditer(r'20[12]\d|\d+(?:\.\d+)?\s*[%％]', body):
        tok = m.group(0).strip()
        if tok in seen_nums:
            continue
        hint = _num_to_spoken_hint(tok)
        if hint:
            seen_nums.add(tok)
            glossary.append({'term': tok, 'reading': hint, 'tip': '口播数字念法与字幕卡点提醒'})
        if len(seen_nums) >= 4:
            break

    detected = classify_koubo_route(title, body) if skill in ('original-video-writer', 'viral-rewrite-writer') else None
    return {
        'verify_items': verify_items,
        'pronunciation_glossary': glossary,
        'detected_route': detected,
    }


_MINIMAX_TONE_RULES: tuple[tuple[str, str, str, str], ...] = (
    ('给付', 'jǐ fù', '给付/(ji3)(fu4)', '「给」读第三声 jǐ，不读 gěi'),
    ('重疾', 'zhòng jí', '重疾/(zhong4)(ji2)', '「重」读第四声 zhòng'),
    ('重创', 'zhòng chuāng', '重创/(zhong4)(chuang4)', '两字均读第四声'),
    ('结节', 'jié jié', '结节/(jie2)(jie2)', '两个第二声，防吞字'),
    ('复效', 'fù xiào', '复效/(fu4)(xiao4)', '清晰咬字区分「失效」'),
    ('免责', 'miǎn zé', '免责/(mian3)(ze2)', '清晰咬字防听错'),
    ('趸交', 'dǔn jiāo', '趸交/(dun3)(jiao1)', '「趸」读第三声 dǔn'),
    ('靶向', 'bǎ xiàng', '靶向/(ba3)(xiang4)', '「靶」读第三声 bǎ'),
    ('偿付', 'cháng fù', '偿付/(chang2)(fu4)', '「偿」读第二声 cháng'),
    ('保额', 'bǎo é', '保额/(bao3)(e2)', '重音与「保费」区分'),
    ('特药', 'tè yào', '特药/(te4)(yao4)', '清晰读出「特药」'),
)


def prepare_tts_pronunciation(text: str) -> dict[str, Any]:
    """Scan narration text for insurance polyphones and build MiniMax `pronunciation_dict.tone` rules."""
    src = str(text or '')
    glossary: list[dict[str, str]] = []
    tone_rules: list[str] = []
    for term, reading, minimax_rule, tip in _MINIMAX_TONE_RULES:
        if term in src:
            glossary.append({'term': term, 'reading': reading, 'minimax_rule': minimax_rule, 'tip': tip})
            tone_rules.append(minimax_rule)
    return {
        'enabled': True,
        'hit_count': len(glossary),
        'glossary': glossary,
        'minimax_tone_rules': tone_rules,
    }


def writing_skills_meta(custom_packs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Metadata payload returned to frontend writing dialogs."""
    packs = [
        {k: v for k, v in p.items() if k != 'crystals'}
        for p in load_style_packs()
    ]
    matrix = {k: dict(v) for k, v in load_mix_matrix().items()}
    for cp in (custom_packs or []):
        cname = str(cp.get('name') or '').strip()
        if not cname or any(p['id'] == cname for p in packs):
            continue
        packs.append({
            'id': cname,
            'name': cname,
            'fit': str(cp.get('fit') or '个人定制'),
            'tagline': str(cp.get('tagline') or ''),
            'opening': str(cp.get('opening') or ''),
            'rhetoric': str(cp.get('rhetoric') or ''),
            'taboo': str(cp.get('taboo') or ''),
            'recipe': str(cp.get('recipe') or ''),
            'crystal_count': int(cp.get('crystal_count') or 0),
            'is_custom': True,
        })
        all_names = [p['id'] for p in packs]
        matrix[cname] = {n: ('self' if n == cname else 'ok') for n in all_names}
        for existing_name, row in matrix.items():
            if existing_name != cname:
                row[cname] = 'ok'

    return {
        'koubo_skill': {
            'id': 'gameworld-science-koubo',
            'installed': (KOUBO_SKILL_ROOT / 'SKILL.md').is_file(),
            'routes': list(KOUBO_ROUTES),
            'default_world_name': '守夜镇',
        },
        'style_pack_skill': {
            'id': 'writing-agent-pro',
            'installed': (WAP_SKILL_ROOT / 'SKILL.md').is_file(),
            'packs': packs,
            'mix_matrix': matrix,
        },
    }
