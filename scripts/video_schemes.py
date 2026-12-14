"""Video options shared by the API and the local renderers."""
import re

NARRATION_SPEED = 1.2

# Local adaptations of the two upstream skills. Stable variant names are API identifiers.
PIXEL_STYLES = {
    'arcade': ('街机闯关', '红金霓虹像素、横版闯关卷轴、升级光束、卡牌对比与成就徽章'),
    'console': ('科技终端', '暗黑青绿 CRT 扫描线、数据柱状图、命令行黑板推演与进度遥测'),
    'quest': ('冒险图鉴', '暖琥珀 RPG 地图、像素地标卷轴、角色对话气泡与金柱财宝'),
}
LANSHU_STYLES = {
    'editorial': ('留白', '暖白纸与朱红重点，支持数据条、账单小票、印章与公式拆解'),
    'signal': ('信号', '暗色科技仪表盘，动态信号连线、遥测数据条与指标大字'),
    'notebook': ('手帐', '方格纸钢笔手写、荧光笔重点、便签对比与分步笔记'),
    'paper': ('立体书', '纸艺折页、立体弹出卡片与多层次信息图'),
    'comic': ('波普漫画', '网点边框、拟声词冲击波、对话气泡与漫画数据条'),
    'cinematic': ('一镜到底', '深色 3D 空间、立体数据柱/对比模块与连续镜头推进'),
    'drafting': ('图纸与注脚', '工程蓝图网格、标注引线、公式拆解与印章批注'),
    'chalkboard': ('黑板报', '真实粉笔板书、粉笔柱状图/公式与多步骤推演'),
    'clay': ('黏土小城', '圆润 3D 黏土城镇、立体柱状/步骤台与生活化道具'),
    'reasoning': ('推演', '按讲稿逐步展开逻辑公式、推导箭头与高亮关键词'),
    'casefile': ('案卷', '软木板证据卡、图钉红线、打字机清单与红色结论印章'),
    'sitcom': ('小剧场', '双人角色舞台、对白气泡与现场黑板/小票证据道具'),
}
FRAMEVIDEO_STYLES = {
    'presenter': ('数字人口播', '用数字人形象和统一音频生成 9:16 口播'),
    'agent': ('数字人口播', '用数字人形象和统一音频生成 9:16 口播'),
}
STYLES = {'pixel': PIXEL_STYLES, 'lanshu': LANSHU_STYLES, 'framevideo': FRAMEVIDEO_STYLES}

VALID_ASPECT_RATIOS = {
    'pixel': ('9:16', '16:9'),
    'lanshu': ('16:9',),
    'framevideo': ('9:16',),
}
DEFAULT_ASPECT_RATIO = {
    'pixel': '9:16',
    'lanshu': '16:9',
    'framevideo': '9:16',
}
VALID_QUALITIES = ('ai', 'refined')


def normalize_aspect_ratio(scheme: str, aspect_ratio: str | None) -> str:
    allowed = VALID_ASPECT_RATIOS.get(scheme, ('9:16',))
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
        {'id': 'pixel', 'name': '像素风讲解', 'aspect': '16:9 / 9:16',
         'supported_aspects': ['16:9', '9:16'], 'default_aspect': '16:9',
         'variants': [
             {'id': key, 'name': name, 'description': description}
             for key, (name, description) in PIXEL_STYLES.items()
         ]},
        {'id': 'lanshu', 'name': '蓝书讲解', 'aspect': '16:9',
         'supported_aspects': ['16:9'], 'default_aspect': '16:9',
         'variants': [
             {'id': key, 'name': name, 'description': description}
             for key, (name, description) in LANSHU_STYLES.items()
         ]},
        {'id': 'framevideo', 'name': '数字人', 'aspect': '9:16',
         'supported_aspects': ['9:16'], 'default_aspect': '9:16',
         'variants': [
             {'id': 'presenter', 'name': FRAMEVIDEO_STYLES['presenter'][0],
              'description': framevideo_description, 'available': bool(framevideo_available or agent_available)},
         ]},
    ]


def render_options(prompt):
    """Interpret supported deterministic visual directives without treating user text as shell commands."""
    fields = {}
    prompt = (prompt or '').strip()
    if not prompt:
        return fields
    for key, label in [('cover', '封面(?:文案|标题)'), ('emphasis', '重点(?:词|突出)?')]:
        match = re.search(rf'{label}[^\S\r\n]*[：:][^\S\r\n]*([^\r\n；;]{{1,48}})', prompt)
        if match:
            fields[key] = match[1].strip().strip('「」“”')
    if re.search(r'(不要|去掉|关闭|无)[\s任何]*(配乐|背景音乐|音乐|BGM)', prompt, re.I):
        fields['music'] = False
    if '暖色' in prompt:
        fields['tone'] = 'warm'
    elif '冷色' in prompt:
        fields['tone'] = 'cool'
    if '大字幕' in prompt or '字幕加大' in prompt or '放大字幕' in prompt:
        fields['large_captions'] = True
    if re.search(r'(16\s*[:：比]\s*9|横屏|宽屏)', prompt):
        fields['aspect_ratio'] = '16:9'
    elif re.search(r'(9\s*[:：比]\s*16|竖屏)', prompt):
        fields['aspect_ratio'] = '9:16'
    return fields
