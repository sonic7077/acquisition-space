"""Video options shared by the API and the local renderers."""
import re

NARRATION_SPEED = 1.2

# Local adaptations of the two upstream skills. Stable variant names are API identifiers.
PIXEL_STYLES = {
    'arcade': ('街机闯关', '红金霓虹像素、升级光束、金币得分 HUD 与成就徽章'),
    'console': ('科技终端', '暗黑青绿 CRT 扫描线、命令行状态栏、进度遥测与指针图解'),
    'quest': ('冒险图鉴', '暖琥珀 RPG 地图、像素地标与小镇群像、金柱财宝与对话气泡'),
}
LANSHU_STYLES = {
    'editorial': ('留白', '暖白纸与朱红重点，适合商业和条款讲解'),
    'signal': ('信号', '暗色科技仪表盘，适合系统与流程'),
    'notebook': ('手帐', '方格纸、分步笔记和便签'),
    'paper': ('立体书', '纸艺折页与分层画面'),
    'comic': ('波普漫画', '网点、漫画边框和对白框'),
    'cinematic': ('一镜到底', '深色空间与连续镜头式推进'),
    'drafting': ('图纸与注脚', '制图网格、标注线与补充说明'),
    'chalkboard': ('黑板报', '粉笔板书与分步讲解'),
    'clay': ('黏土小城', '圆润场景与生活化图形'),
    'reasoning': ('推演', '按讲稿逐步展开图解'),
    'casefile': ('案卷', '用证据卡与线索串起叙述'),
    'sitcom': ('小剧场', '场景台与对话气泡'),
}
FRAMEVIDEO_STYLES = {
    'presenter': ('数字人口播', '用数字人形象和统一音频生成 9:16 口播'),
    'agent': ('数字人口播', '用数字人形象和统一音频生成 9:16 口播'),
}
STYLES = {'pixel': PIXEL_STYLES, 'lanshu': LANSHU_STYLES, 'framevideo': FRAMEVIDEO_STYLES}


def catalog(*, framevideo_available=False, framevideo_description='需管理员启用数字人并配置运行环境',
            agent_available=False, agent_description='需管理员启用数字人并配置凭证'):
    return [
        {'id': 'pixel', 'name': '像素风讲解', 'aspect': '9:16', 'variants': [
            {'id': key, 'name': name, 'description': description}
            for key, (name, description) in PIXEL_STYLES.items()
        ]},
        {'id': 'lanshu', 'name': '蓝书讲解', 'aspect': '16:9', 'variants': [
            {'id': key, 'name': name, 'description': description}
            for key, (name, description) in LANSHU_STYLES.items()
        ]},
        {'id': 'framevideo', 'name': '数字人', 'aspect': '9:16', 'variants': [
            {'id': 'presenter', 'name': FRAMEVIDEO_STYLES['presenter'][0],
             'description': framevideo_description, 'available': bool(framevideo_available or agent_available)},
        ]},
    ]


def render_options(prompt):
    """Interpret supported visual notes without treating user text as commands."""
    fields = {}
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
    return fields
