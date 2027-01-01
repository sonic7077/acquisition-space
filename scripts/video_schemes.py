"""Video options shared by the API and the local renderers."""
import re

NARRATION_SPEED = 1.1

# Local adaptations of the two upstream skills. Stable variant names are API identifiers.
PIXEL_STYLES = {
    'arcade': ('街机闯关', 'Jaycen v5 完全体 · 按文案绘制专属 16-bit 像素物件并跨片学习复用，搭配 6 套实景皮肤、人物反应、2× 特写硬切与 15 音色广播混音'),
    'console': ('科技终端', 'Jaycen v5 完全体 · 按文案绘制专属像素器件与动态 chart_kit 数据台，搭配 5 套深青商务皮肤、分析师表演与 2× 聚焦特写'),
    'quest': ('冒险图鉴', 'Jaycen v5 完全体 · 按文案现场绘制像素道具与机制演变，搭配夜市剧场、7 套暖调皮肤、2× 特写与官方预检/QA 校验'),
}
LANSHU_STYLES = {
    'editorial': ('留白', '暖白纸与朱红重点，支持按文案现场绘制矢量物件/机制图示，并搭配数据条、账单小票、印章与公式拆解'),
    'signal': ('信号', '暗色科技仪表盘，支持按文案绘制动态组件图示，搭配信号连线、遥测数据条与指标大字'),
    'notebook': ('手帐', '方格纸钢笔手写、按文案现绘插图组件、荧光笔重点、便签对比与分步笔记'),
    'paper': ('立体书', '纸艺折页、立体弹出卡片、按文案现绘物件与多层次信息图'),
    'comic': ('波普漫画', '网点边框、按文案现绘波普物件、拟声词冲击波、对话气泡与漫画数据条'),
    'drafting': ('图纸与注脚', '工程蓝图网格、按文案现绘矢量结构图、标注引线、公式拆解与印章批注'),
    'chalkboard': ('黑板报', '真实粉笔板书、按文案粉笔线绘物件、柱状图/公式与多步骤推演'),
    'reasoning': ('推演', '按讲稿逐步展开逻辑公式、按文案现绘机制图、推导箭头与高亮关键词'),
    'casefile': ('案卷', '软木板证据卡、按文案现绘证物图示、图钉红线、打字机清单与红色结论印章'),
    'sitcom': ('小剧场', '双人角色舞台、对白气泡与按文案现绘的现场黑板/图示道具'),
}
MARKMAP_STYLES = {
    'mindmap': ('思维导图', 'Markmap 完全体：4 层双向导图、极简白板/丰富手绘双模式、支持自录 MP3+SRT 与稿件对齐、0 警告+抽帧视觉 QA，并同步交付交互导图 HTML 与全览大图'),
}
FLAT_STYLES = {
    'vector': ('平涂矢量', '5 套氛围世界 + 纪录片吊牌/章节条 + 侧身人物表演 + 发光计量格/对比票据/分配托盘与自绘实物；支持切换「深度定制画布」高推理专属 Canvas 2D 编导与视觉抽检'),
}
FRAMEVIDEO_STYLES = {
    'presenter': ('数字人口播', '用数字人形象和统一音频生成 16:9 口播'),
    'agent': ('数字人口播', '用数字人形象和统一音频生成 16:9 口播'),
}
STYLES = {
    'pixel': PIXEL_STYLES,
    'lanshu': LANSHU_STYLES,
    'markmap': MARKMAP_STYLES,
    'flat': FLAT_STYLES,
    'framevideo': FRAMEVIDEO_STYLES,
}

VALID_ASPECT_RATIOS = {
    'pixel': ('16:9',),
    'lanshu': ('16:9',),
    'markmap': ('16:9',),
    'flat': ('16:9',),
    'framevideo': ('16:9',),
}
DEFAULT_ASPECT_RATIO = {
    'pixel': '16:9',
    'lanshu': '16:9',
    'markmap': '16:9',
    'flat': '16:9',
    'framevideo': '16:9',
}
VALID_QUALITIES = ('ai', 'refined')


def normalize_aspect_ratio(scheme: str, aspect_ratio: str | None) -> str:
    allowed = VALID_ASPECT_RATIOS.get(scheme, ('16:9',))
    cleaned = (aspect_ratio or '').strip()
    if cleaned in allowed:
        return cleaned
    return DEFAULT_ASPECT_RATIO.get(scheme, allowed[0])


def normalize_quality(quality: str | None) -> str:
    cleaned = (quality or '').strip().lower()
    return cleaned if cleaned in VALID_QUALITIES else 'ai'


def catalog(*, framevideo_available=False, framevideo_description='需管理员启用数字人并配置运行环境',
            agent_available=False, agent_description='需管理员启用数字人并配置凭证'):
    return [
        {'id': 'pixel', 'name': '像素风', 'aspect': '16:9',
         'supported_aspects': ['16:9'], 'default_aspect': '16:9',
         'variants': [
             {'id': key, 'name': name, 'description': description}
             for key, (name, description) in PIXEL_STYLES.items()
         ]},
        {'id': 'lanshu', 'name': '信息图', 'aspect': '16:9',
         'supported_aspects': ['16:9'], 'default_aspect': '16:9',
         'variants': [
             {'id': key, 'name': name, 'description': description}
             for key, (name, description) in LANSHU_STYLES.items()
         ]},
        {'id': 'markmap', 'name': '思维导图', 'aspect': '16:9',
         'supported_aspects': ['16:9'], 'default_aspect': '16:9',
         'variants': [
             {'id': key, 'name': name, 'description': description}
             for key, (name, description) in MARKMAP_STYLES.items()
         ]},
        {'id': 'flat', 'name': '平涂矢量', 'aspect': '16:9',
         'supported_aspects': ['16:9'], 'default_aspect': '16:9',
         'variants': [
             {'id': key, 'name': name, 'description': description}
             for key, (name, description) in FLAT_STYLES.items()
         ]},
        {'id': 'framevideo', 'name': '数字人', 'aspect': '16:9',
         'supported_aspects': ['16:9'], 'default_aspect': '16:9',
         'variants': [
             {'id': 'presenter', 'name': FRAMEVIDEO_STYLES['presenter'][0],
              'description': framevideo_description, 'available': bool(framevideo_available or agent_available)},
         ]},
    ]


_CN_NUM_MAP = {
    '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6,
    '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12,
}
_LAYOUT_SYNONYMS: tuple[tuple[str, str], ...] = (
    ('bars', r'柱状图|条形图|数据条|数据图|柱图|图表对比'),
    ('compare', r'双栏对比|左右对比|对比卡|对比图|对比|对照|PK|pk'),
    ('formula', r'公式|计算式|拆解公式|逻辑公式'),
    ('receipt', r'小票|账单|核对清单|清单'),
    ('steps', r'分步|步骤|流程图|流程|三步|四步|两步'),
    ('number', r'大数字|大字数字|跳动数字|关键数字|数字卡片|数字指标'),
    ('warning', r'避坑|警示|警告|红章|提醒框'),
    ('chalk', r'黑板报|黑板|板书|推导流|逻辑流'),
    ('journey', r'闯关|路径|时间线|里程碑|升级'),
    ('dialogue', r'对话|问答|气泡|双人'),
    ('summary', r'总结|收尾|金句|回顾|成就'),
)
_LAYOUT_PATTERN = '|'.join(f'(?P<ly_{k}>{pat})' for k, pat in _LAYOUT_SYNONYMS)
_SEG_PREFIX_RE = re.compile(
    r'(?:第\s*(?P<num>\d{1,2}|十二|十一|[一二两三四五六七八九十])\s*[段拍幕节句]'
    r'|(?P<edge>开头|开场|首段|第一幕|结尾|最后一段|尾段|收尾))'
    r'[^，。；;\r\n]{0,18}?'
    r'(?:' + _LAYOUT_PATTERN + r')'
)
_EMPH_STOP_RE = re.compile(
    r'(?:不要|去掉|关闭|无|节奏|暖色|冷色|大字幕|字幕|封面|横屏|竖屏|16\s*[:：比]\s*9|9\s*[:：比]\s*16|第[\d一二三四五六七八九十]+[段拍幕节]).*$'
)


def _parse_cn_index(token: str) -> int | None:
    tok = (token or '').strip()
    if tok.isdigit():
        val = int(tok)
        return val if 1 <= val <= 20 else None
    return _CN_NUM_MAP.get(tok)


def split_emphasis_terms(raw: str) -> list[str]:
    """Split user emphasis phrase (supporting 、，, 和 与 及 / whitespace) into clean terms."""
    text = (raw or '').strip().strip('「」“”"\' ')
    if not text:
        return []
    text = _EMPH_STOP_RE.sub('', text).strip(' ，,、。；;：:')
    parts = [p.strip('「」“”"\'（）() ') for p in re.split(r'[、，,；;/\s]+|(?:以及|还有|[和与及])', text)]
    out: list[str] = []
    for p in parts:
        if p and 1 <= len(p) <= 16 and p not in out:
            out.append(p)
    return out[:6]


def render_options(prompt):
    """Interpret supported deterministic visual directives without treating user text as shell commands."""
    fields = {}
    prompt = (prompt or '').strip()
    if not prompt:
        return fields
    cover_match = re.search(
        r'封面(?:文案|标题)[^\S\r\n]*[：:][^\S\r\n]*([^\r\n；;]{1,48})',
        prompt,
    )
    if not cover_match:
        cover_match = re.search(
            r'封面(?:写|改为|换成|用)[^\S\r\n]*[「“"\']([^」”"\'\r\n]{1,40})[」”"\']',
            prompt,
        )
    if cover_match:
        fields['cover'] = cover_match[1].strip().strip('「」“”"\' ')

    emph_terms: list[str] = []
    emph_colon = re.search(r'重点(?:词|突出)?[^\S\r\n]*[：:][^\S\r\n]*([^\r\n；;。]{1,48})', prompt)
    if emph_colon:
        emph_terms.extend(split_emphasis_terms(emph_colon[1]))
    else:
        emph_nat = re.search(
            r'(?:重点突出|重点强调|突出显示|高亮显示|高亮|强调)[^\S\r\n：:]*([^\r\n；;。，,]{1,42})',
            prompt,
        )
        if emph_nat:
            emph_terms.extend(split_emphasis_terms(emph_nat[1]))
    if emph_terms:
        deduped = list(dict.fromkeys(emph_terms))[:6]
        fields['emphasis'] = '、'.join(deduped)
        fields['emphasis_terms'] = deduped

    if re.search(r'(不要|去掉|关闭|无|静音)[\s任何]*(配乐|背景音乐|音乐|BGM)', prompt, re.I):
        fields['music'] = False
    if re.search(r'暖色|暖色调|温暖色调|橙红配色|温馨暖', prompt):
        fields['tone'] = 'warm'
    elif re.search(r'冷色|冷色调|科技蓝|冷静蓝|青蓝配色', prompt):
        fields['tone'] = 'cool'
    if re.search(r'大字幕|字幕加大|放大字幕|字体加大|加粗字幕', prompt):
        fields['large_captions'] = True
    if re.search(r'(16\s*[:：比]\s*9|横屏|宽屏)', prompt):
        fields['aspect_ratio'] = '16:9'
    elif re.search(r'(9\s*[:：比]\s*16|竖屏)', prompt):
        fields['aspect_ratio'] = '9:16'
    if re.search(r'节奏紧凑|快节奏|紧凑一点|紧凑些|节奏快|干脆利落', prompt):
        fields['pace'] = 'fast'
    elif re.search(r'节奏舒缓|慢节奏|舒缓一点|舒缓些|节奏慢|娓娓道来', prompt):
        fields['pace'] = 'slow'

    segment_layouts: dict[int, str] = {}
    for m in _SEG_PREFIX_RE.finditer(prompt):
        layout_name = next((k for k, _ in _LAYOUT_SYNONYMS if m.group(f'ly_{k}')), None)
        if not layout_name:
            continue
        if m.group('edge'):
            idx = 1 if m.group('edge') in ('开头', '开场', '首段', '第一幕') else -1
        else:
            idx = _parse_cn_index(m.group('num') or '')
        if idx is not None:
            segment_layouts[idx] = layout_name
    if segment_layouts:
        fields['segment_layouts'] = segment_layouts

    # Global preferred layouts when mentioned outside explicit segment directives
    stripped_seg = _SEG_PREFIX_RE.sub(' ', prompt)
    preferred: list[str] = []
    if re.search(r'(?:多用|整体用|主打|偏向|增加|加上|加上一些|全程用|换成|采用|展示|用)', stripped_seg):
        for layout_key, pat in _LAYOUT_SYNONYMS:
            if re.search(pat, stripped_seg) and layout_key not in preferred:
                preferred.append(layout_key)
    if preferred:
        fields['preferred_layouts'] = preferred[:4]

    return fields
