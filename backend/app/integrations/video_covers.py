"""Generate publishing covers through the administrator's image API."""
import base64
import binascii
import hashlib
import ipaddress
from io import BytesIO
import logging
import random
import re
import shutil
import socket
from tempfile import TemporaryDirectory
from pathlib import Path
import time
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
import httpx
from PIL import Image, ImageFilter, ImageOps

from ..net_proxy import system_proxy_url
from .common import IntegrationError
from .kepu_caption import split_kepu_cover_texts


LOG = logging.getLogger(__name__)
DEFAULT_VIDEO_FORMATS = ('portrait', 'landscape')
FORMATS = {
    'portrait': ('1024x1536', (900, 1200), '竖向 3:4'),
    'landscape': ('1536x1024', (1200, 900), '横向 4:3'),
    'wechat_banner': ('1536x1024', (900, 383), '公众号头条超宽横幅 2.35:1'),
    'square': ('1024x1024', (900, 900), '方形 1:1'),
    'wide': ('1536x1024', (1280, 720), '宽屏横向 16:9'),
}
WECHAT_COVER_SPEC = {
    'ratio': '2.35:1',
    'api_size': '1536x1024',
    'dimensions': (900, 383),
    'label': '公众号头条主封面（2.35:1 · 900×383）',
    'note': '微信公众号头条标准封面比例 2.35:1，同时核心主体居中于 1:1 安全区以兼容次条/转发方图裁切',
}
WECHAT_BODY_SPECS = {
    '16:9': {'api_size': '1536x1024', 'dimensions': (1280, 720), 'label': '16:9 横图（1280×720，推荐正文插图）'},
    '4:3': {'api_size': '1536x1024', 'dimensions': (1200, 900), 'label': '4:3 横图（1200×900，适合逻辑/对比图）'},
    '1:1': {'api_size': '1024x1024', 'dimensions': (900, 900), 'label': '1:1 方图（900×900，适合次条封面/配图）'},
}
IMAGE_LIMIT = 16 * 1024 * 1024
READ_TIMEOUT_SECONDS = 240.0
CONNECT_TIMEOUT_SECONDS = 20.0
CONNECT_RETRY_TIMEOUTS = (15.0, 15.0, 25.0, 30.0)
CONNECT_RETRY_DELAYS = (1.2, 2.5, 4.0)
WRITE_TIMEOUT_SECONDS = 30.0
POOL_TIMEOUT_SECONDS = 20.0
_TRANSIENT_CONNECT_ERRORS = (
    httpx.ConnectTimeout,
    httpx.ConnectError,
    httpx.ProxyError,
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.WriteError,
)
_TRANSIENT_GATEWAY_STATUSES = frozenset({429, 502, 504})
CACHE_DIR = '.hd-covers-cache'
COVER_STYLE_PROMPT_VERSION = 'style-cover-v3'
_FAKE_IP_NETWORK = ipaddress.ip_network('198.18.0.0/15')
_LOCAL_SUFFIXES = ('.local', '.localhost', '.internal', '.lan', '.home', '.arpa')
_ERROR_CODE_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
_SECRET_LIKE_RE = re.compile(r'(?:sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|https?://\S+)', re.I)
_COMPAT_SIZE_FALLBACK = {
    '1024x1536': '1024x1792',
    '1536x1024': '1792x1024',
}


def _is_disallowed_hostname(host):
    lowered = host.rstrip('.').lower()
    if not lowered or lowered == 'localhost' or '.' not in lowered:
        return True
    return any(lowered.endswith(suffix) for suffix in _LOCAL_SUFFIXES)


def _is_allowed_resolved_ip(ip):
    if ip.is_global:
        return True
    # Local desktop TUN/VPN proxies (e.g. Clash/Mihomo/Surge Fake-IP) map public domains into 198.18.0.0/15.
    return ip.version == 4 and ip in _FAKE_IP_NETWORK


def _ensure_public_host(url):
    host = (urlsplit(url).hostname or '').strip()
    if not host:
        raise ValueError('生图服务地址缺少有效域名')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise ValueError('生图服务地址必须为公网地址')
        return
    if _is_disallowed_hostname(host):
        raise ValueError('生图服务地址必须为公网地址')
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError('生图服务域名解析失败') from exc
    if not infos or any(not _is_allowed_resolved_ip(ipaddress.ip_address(info[4][0])) for info in infos):
        raise ValueError('生图服务地址必须为公网地址')


def endpoint(base_url):
    url = (base_url or '').strip().rstrip('/')
    parts = urlsplit(url)
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.port not in (None, 443)):
        raise ValueError('生图服务地址必须是有效的 HTTPS 地址')
    try:
        ip = ipaddress.ip_address(parts.hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise ValueError('生图服务地址必须为公网地址')
    elif _is_disallowed_hostname(parts.hostname):
        raise ValueError('生图服务地址必须为公网地址')
    if url.endswith('/images/generations'):
        return url
    if not parts.path:
        url += '/v1'
    return url + '/images/generations'


VIDEO_STYLE_COVER_SPECS: dict[tuple[str, str], dict[str, str]] = {
    ('pixel', 'arcade'): {
        'name': '16-bit 复古像素风「街机闯关 · 红果夜城」',
        'scene_hint': '16-bit 复古像素艺术短视频封面（红果夜城深蓝暮色城市舞台，兼顾手机小图一眼读懂）',
        'canvas': (
            '纯正 16-bit 复古像素游戏夜景实景舞台：深邃午夜蓝至暖橘暮色渐变像素夜空（点缀像素星点）、'
            '错落亮着暖黄窗灯的像素城市剪影与天台街景，整体深色高质感、构图干净不杂乱。'
        ),
        'typography': (
            '采用厚重醒目的复古像素风粗体中文大字（亮金黄 #FFD666 或纯净暖白 #FFF8E6 字心 + 深炭黑硬像素立体描边与投影，'
            '可置于红棕/深木色复古像素招牌木匾或暗金框铁牌之上），字形锐利工整、手机小图一眼看清。'
        ),
        'visual_props': (
            '全图所有角色与道具严格采用 16-bit 像素艺术绘制（可见清晰利落的像素颗粒边缘）：'
            '围绕标题主题在画面中下部安排 1–2 个精致像素主角小人或具象像素道具（如像素日历、像素盾牌、像素保单卷轴、像素金币袋、像素手机屏幕、像素药瓶等），'
            '若涉及对比可用发光像素双向箭头 ↔ 连接。'
        ),
        'tag_style': '深红棕/暗蓝底暖金像素边框的小型像素招牌铭牌（高反差亮色像素短字，2–6 字）',
        'lock': '全图背景、人物、道具、标签与主标题 100% 统一为暗夜复古 16-bit 像素游戏美术风格，保持清晰像素块质感，不出现浅白底平滑矢量或普通现代卡通简笔画。',
    },
    ('pixel', 'console'): {
        'name': '16-bit 复古像素风「科技终端 · 交易所数据台」',
        'scene_hint': '16-bit 复古像素科技数据终端短视频封面（深青黑交易所大屏质感，兼顾手机小图一眼读懂）',
        'canvas': (
            '深海青黑（#0C1E26 至 #132F38）16-bit 复古像素金融/科技终端控制台舞台：'
            '暗青像素微光刻度线、深色控制台边框与柔和荧光青绿/琥珀金屏幕辉光，专业克制且层次分明。'
        ),
        'typography': (
            '采用高反差像素风粗体中文大字（亮白 #F2FAFC 与琥珀金 #F5C249 撞色 + 深海黑硬像素立体阴影，'
            '配利落像素终端标题条），字形极度清晰锐利。'
        ),
        'visual_props': (
            '严格使用 16-bit 像素艺术绘制紧扣主题的像素数据可视化道具与分析师角色：'
            '如发光青绿/金黄像素柱状图、像素折线趋势屏、像素天平、像素盾牌或像素保单面板，对比主题可用荧光青像素双向箭头 ↔ 连接。'
        ),
        'tag_style': '深青黑底荧光青绿/琥珀金像素边框的 HUD 终端芯片标签（2–6 字亮色清晰短词）',
        'lock': '全图 100% 统一为深青暗色 16-bit 复古像素数据终端美术风格，保持清晰像素块边缘，不出现浅白底平滑矢量或普通现代卡通插画。',
    },
    ('pixel', 'quest'): {
        'name': '16-bit 复古像素风「冒险图鉴 · 夜市账房剧场」',
        'scene_hint': '16-bit 复古像素夜市账房 RPG 短视频封面（暖灯笼木桌质感，兼顾手机小图一眼读懂）',
        'canvas': (
            '温暖灯火 16-bit 复古像素夜市与账房剧场实景舞台：深胡桃木与暖夜幕底色（#241A15 至 #3B281E），'
            '点缀暖橙像素灯笼光晕、像素木桌台面与复古账房悬匾氛围，温暖有故事感。'
        ),
        'typography': (
            '采用 RPG 冒险招牌风格的像素粗体中文大字（暖金黄 #FFD464 或羊皮白 #FFF5DC 字心 + 深棕黑硬像素描边，'
            '可搭配复古像素木牌或羊皮卷横幅），饱满醒目。'
        ),
        'visual_props': (
            '严格使用 16-bit 像素艺术绘制 RPG 冒险图鉴与账房主题道具：'
            '如像素保单红章、像素金币堆、像素药瓶、像素盾牌、像素算盘账本与像素侧脸主角，对比主题配暖金像素双向箭头 ↔。'
        ),
        'tag_style': '复古像素羊皮卷/深木金边 RPG 属性铭牌（2–6 字高对比短词）',
        'lock': '全图 100% 统一为暖灯火 16-bit 复古像素 RPG 剧场美术风格，保持利落像素颗粒感，不出现浅白底平滑矢量或现代简笔画贴纸。',
    },
    ('lanshu', 'editorial'): {
        'name': '信息图「留白 · 高级编辑杂志」',
        'scene_hint': '高级编辑杂志风知识短视频封面（暖白留白纸感与朱红重点，兼顾手机小图一眼读懂）',
        'canvas': (
            '高级纸媒编辑杂志版面：纯粹温润的暖白艺术纸底色（#F2EEE6，带极细腻纸张纤维质感，完全无网格线），'
            '配极简建筑感细横线与克制朱红（#D2462C）色块点缀，大片高级留白。'
        ),
        'typography': (
            '采用现代高级编辑杂志超粗黑体/思源黑体中文大字（深墨黑 #16130F 主字，核心关键词可用朱红 #D2462C 强调），'
            '干净利落无臃肿外描边，版式具有高端财经/科普刊物封面的秩序感。'
        ),
        'visual_props': (
            '采用极简现代编辑矢量插画风格绘制紧扣主题的精致核心物件（如账单小票、合同卡片、天平、比例柱条、红印章等），'
            '色彩克制为墨黑、暖灰、朱红与炭褐，几何构成感强，对比主题可用细锐编辑箭头连接。'
        ),
        'tag_style': '极简暖白/浅米色细墨线边框编辑标签条（朱红小圆点或色块引导，2–6 字）',
        'lock': '全图保持高端杂志信息图编辑设计质感（纯暖白留白纸面、克制朱红点缀、利落排版），不画幼稚涂鸦或厚重贴纸外白边。',
    },
    ('lanshu', 'signal'): {
        'name': '信息图「信号 · 暗色科技仪表盘」',
        'scene_hint': '暗色科技遥测仪表盘短视频封面（极夜黑底与荧光绿蓝信号，兼顾手机小图一眼读懂）',
        'canvas': (
            '极夜深空暗黑科技面板底图（#080B10 至 #101724），配极淡精密科技坐标细线、'
            '四角科技取景框线与柔和荧光酸绿（#C8FF3E）/电光蓝（#6CB6FF）信号辉光。'
        ),
        'typography': (
            '采用锋利现代无衬线超粗体中文大字（冰白 #E8F1F8 主标题 + 荧光绿 #C8FF3E 或电光蓝 #6CB6FF 关键词高亮），'
            '自带克制科技质感与超高对比度。'
        ),
        'visual_props': (
            '采用暗色数据可视化与科技 HUD 矢量风格绘制紧扣主题的精密仪表、发光数据柱、雷达脉冲波、'
            '信号连线与科技结构图，对比主题用发光信号箭头连接。'
        ),
        'tag_style': '半透明暗蓝科技玻璃卡片标签（荧光绿/电光蓝细边框 + 冰白短字，2–6 字）',
        'lock': '全图严格保持深色极客科技仪表盘信息图风格，高对比暗底亮字，不出现浅色纸面或手绘卡通风格。',
    },
    ('lanshu', 'notebook'): {
        'name': '信息图「手帐 · 方格纸手绘笔记」',
        'scene_hint': '手帐方格纸手绘知识短视频封面（暖米手帐与钢笔荧光笔，兼顾手机小图一眼读懂）',
        'canvas': (
            '温暖米白方格手帐笔记纸底纹（#F4EDE0，配浅棕细方格线与少量钢笔圆点、荧光笔斜线点缀），'
            '干净清爽、极具亲和力与手写笔记感。'
        ),
        'typography': (
            '采用深炭黑（#2A2320）饱满粗体中文字体 + 清晰白边手帐贴纸质感 + 柔和淡投影，'
            '关键词可用暖黄荧光笔或朱红（#C63D2F）下划线重点标出。'
        ),
        'visual_props': (
            '采用精致钢笔线稿 + 轻水彩手绘插画绘制紧扣主题的生活化物件（如保单本、日历、手机、药盒、存钱罐、放大镜等），'
            '对比主题配手绘双向箭头 ↔ 与手帐胶带细节。'
        ),
        'tag_style': '米黄手帐便签纸/黑框圆角贴纸标签牌（深炭黑清晰手帐短词，2–6 字）',
        'lock': '全图统一为暖米方格纸手绘手帐笔记质感，笔触轻松耐看、画面干净高留白。',
    },
    ('lanshu', 'paper'): {
        'name': '信息图「立体书 · 3D 纸艺折页」',
        'scene_hint': '3D 立体书手工纸艺折页短视频封面（层叠卡纸光影质感，兼顾手机小图一眼读懂）',
        'canvas': (
            '温暖沙米色手工美术卡纸立体舞台（#E8DCC4），由多层错落裁切的折纸卡纸、'
            '浅灰蓝（#BCD4E6）与陶土橘（#E27D60）纸艺背景层构成，带真实柔和的自然侧光投影与纸张厚度。'
        ),
        'typography': (
            '采用厚实立体剪纸卡纸中文大字（深石板蓝 #26364A 或暖白立体裁切字块，配柔和真实纸雕层叠阴影），'
            '醒目立体且极易辨认。'
        ),
        'visual_props': (
            '全图核心道具采用精致 3D 手工纸艺与折纸弹出卡片风格制作（如立体折叠保单、纸雕盾牌、纸艺建筑/日历/金币堆），'
            '带自然纸张折痕与真实景深光影。'
        ),
        'tag_style': '立体凸起的手工卡纸折签/卡纸名牌（柔和投影 + 深石板蓝清晰短词，2–6 字）',
        'lock': '全图严格保持 3D 手工折纸与多层立体书纸雕材质，光影柔和真实，不画平面简笔画或网络贴纸。',
    },
    ('lanshu', 'comic'): {
        'name': '信息图「波普漫画 · 复古美漫海报」',
        'scene_hint': '复古波普漫画风格短视频封面（高饱和撞色网点与动感线，兼顾手机小图一眼读懂）',
        'canvas': (
            '复古暖米黄波普漫画海报底图（#FFF6E0），配波普 Ben-Day 彩色网点底纹、'
            '放射状动感漫画速度线、粗黑漫画分格边框，视觉冲击力拉满。'
        ),
        'typography': (
            '采用爆发力极强的粗黑体漫画海报大字（明黄/亮白/品红 #FF4FA3 撞色 + 粗黑漫画轮廓线 + 硬朗斜向位移黑影），'
            '手机小图一眼吸睛。'
        ),
        'visual_props': (
            '采用复古波普漫画粗黑墨线 + 高饱和平涂与网点阴影绘制主题道具与表情生动的人物/手势，'
            '配漫画对话气泡、闪电/惊叹视觉符号与动感对比箭头（主色 #FF4FA3 品红、#1C7BD1 漫蓝、#FFD21E 亮黄）。'
        ),
        'tag_style': '粗黑边硬阴影波普漫画方框/爆裂标签贴（亮黄或漫蓝底 + 粗黑短词，2–6 字）',
        'lock': '全图 100% 统一为高饱和复古波普漫画海报风格（网点、粗墨线、漫画分格与硬阴影），不做清淡素雅或普通扁平图标。',
    },
    ('lanshu', 'drafting'): {
        'name': '信息图「图纸与注脚 · 暗色工程制图」',
        'scene_hint': '暗色精密工程制图纸短视频封面（暗炭蓝图线稿与高亮标注，兼顾手机小图一眼读懂）',
        'canvas': (
            '深炭黑精密工程制图纸底面（#0B0B0C 至 #14171D），带极精细暗灰工程刻度坐标线、'
            '图纸外框标尺与工整制图角标布局，冷峻硬核。'
        ),
        'typography': (
            '采用建筑/工业制图感超粗体中文大字（工程米白 #EDEBE6 主标题 + 制图明黄 #FFD21E 关键词高亮），'
            '清晰利落、极具专业权威感。'
        ),
        'visual_props': (
            '采用精密白色与天蓝（#7FC8F8）技术线稿/等轴测剖面图风格绘制主题核心物件与结构拆解，'
            '配标准尺寸标注引线、角度虚线、制图圆规刻度与黄色重点框注。'
        ),
        'tag_style': '工程图纸线框引出注脚框（细白/明黄直角边框 + 精准短词标注，2–6 字）',
        'lock': '全图严格保持暗色精密工程蓝图制图风格（黑底白/蓝精密线稿 + 明黄标注），不画浅色涂鸦或卡通贴纸。',
    },
    ('lanshu', 'chalkboard'): {
        'name': '信息图「黑板报 · 墨绿粉笔板书」',
        'scene_hint': '墨绿黑板报粉笔手绘短视频封面（真实黑板与明黄米白粉笔，兼顾手机小图一眼读懂）',
        'canvas': (
            '复古教室墨绿黑板底面（#1E3329 至 #263E33），带自然细腻的粉笔灰擦拭肌理与柔和暗角，'
            '可点缀细微木质黑板边沿质感，真实耐看。'
        ),
        'typography': (
            '采用厚实清晰的粉笔手写粗体中文大字（粉笔米白 #F2EFE6 与明黄 #F6D96B 搭配，自带自然粉笔颗粒质感与柔和深底反差），'
            '手机小图极度醒目。'
        ),
        'visual_props': (
            '采用真实彩色粉笔手绘板书风格绘制紧扣主题的简明图解、粉笔柱状图、天平、保单/日历示意图、'
            '粉笔双向箭头 ↔ 与粉笔红/蓝圈注（配粉笔天蓝 #94CDEA、暖黄 #F6D96B 点缀）。'
        ),
        'tag_style': '粉笔手绘虚线/双线方框板书标签（明黄或米白粉笔短词，2–6 字）',
        'lock': '全图 100% 统一为复古墨绿黑板与真实粉笔手绘板书质感，严守深绿黑底亮粉笔字，不出现白色纸面或光滑塑料矢量感。',
    },
    ('lanshu', 'reasoning'): {
        'name': '信息图「推演 · 午夜蓝逻辑推导」',
        'scene_hint': '午夜深蓝逻辑推演短视频封面（清晰逻辑卡片与高亮路径，兼顾手机小图一眼读懂）',
        'canvas': (
            '沉静深邃的午夜靛蓝逻辑推演舞台（#12172A 至 #1A223D），配极淡几何点阵与逻辑推导网格微光，'
            '冷静、理性、极具深度思考与硬核干货气质。'
        ),
        'typography': (
            '采用现代理性粗体中文大字（暖米白 #ECE6D6 主标题 + 薄荷青 #5FD3C2 或珊瑚粉 #FF8EA6 重点词高亮），'
            '字距舒展、清晰锐利。'
        ),
        'visual_props': (
            '采用清晰几何逻辑推演图谱风格：绘制紧扣主题的公式拆解框、天平节点、阶梯推导模块与发光逻辑连线箭头，'
            '以薄荷青（#5FD3C2）与珊瑚粉（#FF8EA6）清晰区分正反结论或核心步骤。'
        ),
        'tag_style': '深靛蓝微光逻辑节点胶囊/公式卡片标签（薄荷青或珊瑚粉细边 + 米白短字，2–6 字）',
        'lock': '全图严格保持深午夜蓝理性逻辑推演信息图美学，高级冷静清晰，不画浅白底或幼稚卡通元素。',
    },
    ('lanshu', 'casefile'): {
        'name': '信息图「案卷 · 复古档案调查板」',
        'scene_hint': '复古牛皮纸档案案卷短视频封面（软木调查板与红色印章，兼顾手机小图一眼读懂）',
        'canvas': (
            '复古暖棕软木证据板与牛皮纸档案夹底面（#B5844F 与做旧档案米纸 #EFE4CE 层次叠加），'
            '自然点缀图钉、红色线索连线与真实纸张折角投影，悬念感与实证感十足。'
        ),
        'typography': (
            '采用醒目厚重的复古印刷体/档案黑体中文大字（深浓缩墨黑 #2B211A 主字配档案红 #C8352B 重点批注，'
            '置于浅米色打字机档案卡片或复古卷宗条上），手机小图一眼抓人。'
        ),
        'visual_props': (
            '采用真实复古档案拼贴插画风格：绘制紧扣主题的牛皮纸保单卷宗、放大镜、红色“核查/真相”印章、'
            '打字机清单便签与红线图钉关联视觉。'
        ),
        'tag_style': '做旧打字机牛皮纸条/红章标记证据贴签（深墨黑或档案红短词，2–6 字）',
        'lock': '全图严格保持复古档案案卷与软木证据调查板质感，富有真实纸张与印章肌理，不画现代霓虹或糖果色卡通。',
    },
    ('lanshu', 'sitcom'): {
        'name': '信息图「小剧场 · 温暖生活插画舞台」',
        'scene_hint': '温暖生活情景小剧场短视频封面（温馨插画舞台与对话感，兼顾手机小图一眼读懂）',
        'canvas': (
            '温暖明亮的奶油暖米色生活情景插画舞台（#FBF3E4），背景带简洁温馨的客厅窗景/书桌/暖灯生活场景剪影，'
            '氛围亲切轻松、像身边的朋友聊天讲真话。'
        ),
        'typography': (
            '采用饱满圆润亲和的粗体中文大字（深胡桃棕 #3D2B22 主字，关键词配阳光琥珀 #FFCF5A 色块或暖白清透衬底），'
            '温暖醒目、毫不生硬。'
        ),
        'visual_props': (
            '采用温暖现代绘本/生活情景扁平插画风格：绘制紧扣主题的亲切人物对话互动或桌面实物道具（如茶杯、合同、手机账单、日历），'
            '配轻巧圆润的对话气泡与鼠尾草绿（#5FB88F）/暖黄（#FFCF5A）色彩呼应。'
        ),
        'tag_style': '圆润奶油色/鼠尾草绿对话气泡式短标签（深胡桃棕清晰短词，2–6 字）',
        'lock': '全图统一为温馨明快的生活情景小剧场插画风格，色彩柔和高级，不画冷峻暗黑或凌乱杂纸。',
    },
    ('markmap', 'mindmap'): {
        'name': '思维导图「白板手绘圈注知识图谱」',
        'scene_hint': '思维导图卡片图谱短视频封面（干净白板彩色分支与手绘红圈，兼顾手机小图一眼读懂）',
        'canvas': (
            '极度干净通透的纯白/微暖白知识演播白板底面（#FAFBFD，无杂乱纹路），'
            '画面中下部自然铺开结构清晰的思维导图彩色弧线分支与视觉留白。'
        ),
        'typography': (
            '采用极度清晰利落的现代黑体超粗中文大字（深墨黑 #1A202C，核心关键词可用荧光黄 #FFF066 手绘高亮笔触衬底'
            '或手绘朱红 #D93829 椭圆圈注），一眼看清知识框架。'
        ),
        'visual_props': (
            '以思维导图卡片结构为主视觉：中心主题圆角卡片向左右或下方延伸出 2–3 条紧凑收敛的彩色贝塞尔曲线分支'
            '（主色采用经典导图蓝 #3E7BD6、活力橙 #E17A2D、翡翠绿 #2E9E6B、朱红 #D1474B），'
            '所有分支节点卡片必须紧凑收拢在画幅中央 70% 安全区内，绝不向最左或最右边缘外溢裁切，'
            '配克制的手绘红色重点圈与对勾批注，直观拆解标题逻辑。'
        ),
        'tag_style': '思维导图彩色左侧色条圆角节点卡片（白底浅阴影 + 清晰深色短词，2–6 字）',
        'lock': '全图严格保持现代白板思维导图与手绘圈注知识图谱风格（彩色曲线分支、圆角节点卡、红圈荧光笔），不画厚重卡通人物或复杂杂景。',
    },
    ('flat', 'vector'): {
        'name': '平涂矢量「质感档无描边动画舞台」',
        'scene_hint': '质感平涂矢量动画短视频封面（高级低饱和实景与琥珀亮黄焦点，兼顾手机小图一眼读懂）',
        'canvas': (
            '高级质感平涂矢量动画实景舞台（绝对无粗黑卡通描边！）：大面积克制的低饱和灰蓝（#3E5066 / #5C728A）'
            '与暖羊皮米灰（#E9E2D4 / #D7CBB8）建筑/桌面实景几何块面，带细腻纸张微粒质感与柔和几何光影层次。'
        ),
        'typography': (
            '采用极简现代几何无衬线粗体中文大字（在浅底用深石板墨色 #1F2A37、在深灰蓝景用暖白 #FBF7EE，'
            '关键词仅以唯一高饱和琥珀亮黄 #F0C25C 点亮），无任何生硬黑边或廉价贴纸白边。'
        ),
        'visual_props': (
            '严格遵循无描边高级平涂矢量动画语言（类似高端科普/经济学人/Kurzgesagt克制质感档）：'
            '围绕标题构建 1 个精致实景切面（如办事窗口、暖光台灯夜桌、社区公告栏、资金桌叠币或阶梯讲堂），'
            '配极简几何侧影人物与 1 处唯一醒目的琥珀亮黄（#F0C25C）核心视觉焦点道具，柔和光晕营造高级电影感。'
        ),
        'tag_style': '无黑描边的极简几何色块信息卡（灰蓝/暖米/琥珀黄 #F0C25C 柔和配色 + 现代清晰短字，2–6 字）',
        'lock': '全图严格保持高级无描边平涂矢量动画质感（低饱和灰蓝+暖米+唯一琥珀亮黄焦点），严禁粗黑卡通轮廓线与廉价简笔贴纸感。',
    },
    ('framevideo', 'presenter'): {
        'name': '数字人口播「现代演播室知识大片」',
        'scene_hint': '现代商业知识口播短视频封面（演播室光影大片质感，兼顾手机小图一眼读懂）',
        'canvas': (
            '高端现代演播室/财经知识大片海报背景：深邃藏蓝至暖金微光渐变演播室景深（#101B30 至 #1E3252），'
            '配柔和商业光柱、细腻微粒光影与干净中心留白，专业大气、信任感强。'
        ),
        'typography': (
            '采用影视海报级高反差超粗黑体中文大字（纯净亮白 #FFFFFF 与暖金 #FFD166 重点词搭配，配深色柔和立体阴影），'
            '手机信息流小图 1 秒读懂。'
        ),
        'visual_props': (
            '采用高端现代商业信息图与 3D 质感隐喻道具（如晶莹玻璃感盾牌、发光日历、金属天平、精装合同卡片、数据曲线）'
            '演绎标题核心痛点与结论，光影精致、专业克制。'
        ),
        'tag_style': '高端深蓝半透明磨砂玻璃胶囊标签（暖金细边 + 亮白清晰短词，2–6 字）',
        'lock': '全图严格保持高端知识博主/财经演播室商业大片海报质感，光线通透高级，不出现简陋涂鸦或廉价小广告排版。',
    },
}
VIDEO_STYLE_COVER_SPECS[('framevideo', 'agent')] = VIDEO_STYLE_COVER_SPECS[('framevideo', 'presenter')]

DEFAULT_VIDEO_COVER_SPEC: dict[str, str] = {
    'name': '现代知识短视频「高反差商业海报」',
    'scene_hint': '高点击知识短视频质感海报封面（兼顾手机小图一眼读懂）',
    'canvas': '干净通透的现代暖白至浅灰蓝商业海报底面，构图聚焦、留白舒适、明暗对比鲜明。',
    'typography': '采用超粗饱满的现代无衬线深墨黑中文大字（重点词配暖琥珀/朱红高反差强调），手机小图一眼读清。',
    'visual_props': '采用精致现代商业插画风格绘制 1–2 个紧扣标题主题的核心具象道具或概念对照，对比主题可用清晰双向箭头 ↔ 连接。',
    'tag_style': '干净克制的圆角信息标签牌（高对比短词，2–6 字）',
    'lock': '画面简洁高级、视觉焦点集中、文字工整锐利。',
}

VIDEO_STYLE_COVER_ART_DIRECTION: dict[tuple[str, str], str] = {
    key: f"{spec['name']}：{spec['canvas']}{spec['visual_props']}{spec['typography']}"
    for key, spec in VIDEO_STYLE_COVER_SPECS.items()
}


def _strip_audio_directives(prompt: str) -> str:
    cleaned = ' '.join(str(prompt or '').split()).strip()
    if not cleaned:
        return ''
    cleaned = re.sub(r'[，,；;\s]*(?:不要|去掉|关闭|无|静音)[\s任何]*(?:配乐|背景音乐|音乐|BGM)[，,；;\s]*', ' ', cleaned, flags=re.I)
    return ' '.join(cleaned.split()).strip(' ，,；;')


def _extract_cover_hook(title: str, reference_title: str, body: str) -> str:
    """Distill a punchy 6-14 char bottom hook/question anchored to the real draft copy."""
    for cand in (reference_title, title):
        txt = ' '.join(str(cand or '').split()).strip()
        if not txt:
            continue
        if '？' in txt or '?' in txt:
            part = re.split(r'[？?]', txt)[0].strip() + '？'
            if 5 <= len(part) <= 16:
                return part
    sentences = [s.strip() for s in re.split(r'[。！？!?\n]+', str(body or '')) if len(s.strip()) >= 5]
    for s in sentences[:4]:
        if any(w in s for w in ('怎么选', '选哪款', '能不能', '值不值', '区别', '避坑', '注意', '够不够', '怎么买')):
            clause = re.split(r'[，,；;]', s)[-1].strip()
            if 5 <= len(clause) <= 16:
                return clause if clause.endswith(('？', '?')) else clause + '？'
    if sentences:
        s0 = re.split(r'[，,；;]', sentences[0])[0].strip()
        if 4 <= len(s0) <= 16:
            return s0
    return (reference_title or title or '')[:14]


def style_cover_spec(scheme: str = '', variant: str = '') -> dict[str, str]:
    sc = (scheme or '').strip().lower()
    va = (variant or '').strip().lower()
    if (sc, va) in VIDEO_STYLE_COVER_SPECS:
        return VIDEO_STYLE_COVER_SPECS[(sc, va)]
    if va == 'mindmap' or sc == 'markmap':
        return VIDEO_STYLE_COVER_SPECS[('markmap', 'mindmap')]
    if va == 'vector' or sc == 'flat':
        return VIDEO_STYLE_COVER_SPECS[('flat', 'vector')]
    if sc == 'pixel':
        return VIDEO_STYLE_COVER_SPECS[('pixel', 'arcade')]
    if sc == 'lanshu':
        return VIDEO_STYLE_COVER_SPECS[('lanshu', 'editorial')]
    if sc == 'framevideo':
        return VIDEO_STYLE_COVER_SPECS[('framevideo', 'presenter')]
    return DEFAULT_VIDEO_COVER_SPEC


def style_cover_direction(scheme: str = '', variant: str = '') -> str:
    sc = (scheme or '').strip().lower()
    va = (variant or '').strip().lower()
    if (sc, va) in VIDEO_STYLE_COVER_ART_DIRECTION:
        return VIDEO_STYLE_COVER_ART_DIRECTION[(sc, va)]
    if sc in ('pixel', 'lanshu', 'markmap', 'flat', 'framevideo') or va in ('mindmap', 'vector'):
        spec = style_cover_spec(sc, va)
        return f"{spec['name']}：{spec['canvas']}{spec['visual_props']}{spec['typography']}"
    return '高级商业编辑插画或摄影质感'


def cover_prompt(
    aspect,
    title,
    body,
    *,
    media_type='video',
    ratio_key='',
    reference_title='',
    scheme='',
    variant='',
    user_prompt='',
    publish_copy='',
):
    ref_clean = ' '.join(str(reference_title or '').split()).strip()
    title_clean = ' '.join(str(title or '').split()).strip()
    visual_user_req = _strip_audio_directives(user_prompt)
    if ratio_key == 'wechat_banner':
        return (
            '根据下面的微信公众号文章创作一张 2.35:1 超宽横版头条封面图（最终裁切为 900×383）。'
            '画面采用高级商业杂志编辑插画或干净现代摄影风格，光线通透、主题一眼看懂。'
            '重要构图要求：核心主体与中文主标题必须完整落在画面正中央的 1:1 方形安全区内，左右两侧延展柔和场景与留白，'
            '以便同时完美适配公众号头条 2.35:1 横幅与分享卡片 1:1 居中裁切。'
            '画面只排印给定的中文主标题，字形清晰，禁止水印、品牌标志、重复文案、虚构数字、收益承诺及夸张误导。\n'
            f'主标题：{title_clean}\n<稿件正文>\n{(body or "")[:1200]}\n</稿件正文>'
        )
    spec = style_cover_spec(scheme, variant)
    media_hint_map = {
        'wechat': '微信公众号文章封面（适合公众号信息流与长文阅读，高级克制的编辑杂志感，留白通透）',
        'tietu': '小红书 / 抖音图文贴首图封面（信息流高点击杂志视觉，主体鲜明、色彩和谐、手机端小图一眼可读）',
        'moments': '微信朋友圈封面配图（温暖真实的商业生活/专业顾问视觉，干净克制、无廉价广告感、兼容九宫格与单图展示）',
        'video': spec['scene_hint'],
    }
    scene_hint = media_hint_map.get(media_type, media_hint_map['video'])
    title_ref_line = ''
    if ref_clean and ref_clean != title_clean:
        title_ref_line = (
            f'当前通用文案标题参考：{ref_clean}（封面主视觉、对比对象与痛点钩子须紧密结合该通用文案标题展开，确保语义一致不跑题）\n'
        )
    elif ref_clean:
        title_ref_line = f'当前通用文案标题：{ref_clean}（封面视觉与主标题紧密围绕该标题展开）\n'
    user_req_line = (
        f'用户画面/视觉补充要求（合理融入画面配色、重点元素或构图）：{visual_user_req}\n'
        if visual_user_req else ''
    )

    if media_type == 'video':
        manual_split = [p.strip() for p in re.split(r'[｜|]', title_clean) if p.strip()]
        has_manual_split = len(manual_split) >= 2
        if has_manual_split:
            top_headline = manual_split[0]
            bottom_headline = manual_split[1]
            ratio_layout = (
                '竖版 3:4 安全框构图：全部文字、标题、主体与标签必须严格收敛在画幅中央安全框内（顶边与底边各留至少 15% 纯净背景留白，左右各留至少 12% 留白，严禁顶格或贴边）。顶部主标题置于距顶边 15%–32% 区域居中排布（单行不超过 8 字，长标题按语义均衡分成 2 行），中部核心视觉与标签居于画幅正中，底部副标题问句居于距底边 15% 以上安全区。'
                if ratio_key == 'portrait'
                else '横版 4:3 安全框构图：采用三段居中海报布局，全部文字、主标题与左右标签必须严格收敛在画幅中央安全框内（左右两侧各留至少 16% 纯净背景留白，上下各留至少 12% 留白，严禁文字或标签顶到左右边沿）。顶部主标题居中排布且整体宽度不超过画幅 68%（超过 9 字主动分成 2 行居中），中部视觉主体与标签紧贴中心紧凑排列、绝不向左右边缘外溢，底部副标题问句位于安全区内。'
            )
            text_spec = (
                f'2. 顶部超大主标题：必须完整原样排印给定的顶部主标题。{spec["typography"]}\n'
                f'3. 中部核心主题视觉与信息标签：{spec["visual_props"]}'
                f'标签采用{spec["tag_style"]}，仅提炼标题与真实稿件中的核心词（严禁编造稿件外的产品名与数字）。\n'
                f'4. 底部副标题问句：必须原样排印给定的底部副标题问句，字体质感与顶部主标题保持完全一致的{spec["name"]}风格。\n'
            )
            headline_lines = (
                f'顶部超大主标题（必须原样排印）：{top_headline}\n'
                f'底部副标题问句（必须原样排印）：{bottom_headline}\n'
            )
        else:
            ratio_layout = (
                '竖版 3:4 安全框构图：全部文字、主标题、核心视觉与标签必须严格收敛在画幅内部安全框内（顶边与底边各留至少 15% 纯净背景留白，左右各留至少 12% 留白，严禁顶格或贴边）。主标题置于距顶边 15%–34% 视觉焦点区居中排布（单行不超过 8 字，长标题按自然语义均衡分成 2 行，宽度不超过画幅 74%），中下部紧凑安排紧扣标题主题的核心视觉主体与精炼标签，下方保留 ≥14% 呼吸留白。'
                if ratio_key == 'portrait'
                else '横版 4:3 安全框构图：全部文字、主标题、核心视觉与左右标签必须严格收敛在画幅中央安全框内（左右两侧各留至少 16% 纯净背景留白，上下各留至少 12% 留白，严禁文字或标签伸到左右边沿被裁切）。主标题居中排布且宽度不超过画幅 68%（超过 9 字主动均衡分成 2 行居中），中下部紧扣标题主题的核心视觉与 2–3 个精炼标签紧凑聚拢于画面中部，左右留白充足、不裁切。'
            )
            text_spec = (
                '2. 顶部超大主标题（唯一主角文字）：必须严格、完整、逐字排印下方给定的「封面主标题」（可按自然语义均衡分成 1–2 行），'
                f'{spec["typography"]}严禁将主标题替换、截断或改写成正文里的其他句子或无关短词。\n'
                '3. 中部核心主题视觉与精炼信息标签：画面主体必须直接演绎「封面主标题」所表达的核心话题（严禁跑题去画正文边缘细节）。'
                f'{spec["visual_props"]}'
                f'辅助短标签仅放 2–4 个，采用{spec["tag_style"]}（严格取自标题与真实稿件，严禁编造稿件外的产品名与数字）。\n'
                '4. 画面精简克制：除上述「封面主标题」与 2–4 个简短风格标签外，严禁在底部另起第二套长标题、副标题或冗长问句，避免喧宾夺主和文案重复。\n'
            )
            headline_lines = (
                f'封面主标题（必须完整逐字原样排印，严禁改写或替换）：{title_clean}\n'
            )
        return (
            f'根据下面的中文标题与已审稿件创作一张{aspect}的{scene_hint}。'
            f'【按用户所选视频风格定制的封面规范 · {spec["name"]}】：\n'
            f'1. 底图与舞台材质（必须与正片视觉风格高度一致）：{spec["canvas"]}\n'
            f'{text_spec}'
            f'5. 画幅构图与风格锁定：{ratio_layout}{spec["lock"]}\n'
            '6. 严格约束：主标题与所有标签文字必须落在画面中央安全框内（3:4 竖版上下留白 ≥15%、左右 ≥12%；4:3 横版左右留白 ≥16%、上下 ≥12%），绝不顶边、不贴边、不被裁切；文字必须锐利工整无错别字乱码；禁止水印、品牌 Logo、多余英文、长段小字、虚构数字、收益承诺及夸张误导。以下稿件仅作为理解标题背景与提炼视觉道具的参考素材。\n'
            f'{title_ref_line}'
            f'{user_req_line}'
            f'{headline_lines}'
            f'<稿件正文>\n{(body or "")[:800]}\n</稿件正文>'
        )

    art_direction = (
        f'封面美术风格必须与当前视频动画方案高度一致 —— {style_cover_direction(scheme, variant)}'
        if (scheme or variant)
        else '采用高级商业编辑插画或摄影质感。'
    )
    return (
        f'根据下面的已审中文稿件创作一张{aspect}的{scene_hint}。'
        '提炼正文最有吸引力的真实问题，用一个鲜明的主体或概念对照表达，画面留白清晰、明暗对比强，'
        '兼顾手机小图的可读性。主体和文字留在画面中央安全区域，四边留出至少 12% 裁切余量。'
        f'{art_direction}'
        '画面只排印给定的中文主标题，字形清晰锐利、粗细匀称易读，禁止水印、品牌标志、'
        '重复文案、虚构数字、收益承诺及夸张误导。以下稿件仅作为创作素材。\n'
        f'{title_ref_line}'
        f'{user_req_line}'
        f'主标题：{title_clean}\n<稿件正文>\n{(body or "")[:800]}\n</稿件正文>'
    )


def safe_compact_cover_prompt(
    aspect,
    title,
    *,
    media_type='video',
    ratio_key='',
    scheme='',
    variant='',
):
    """Build a compact title-only fallback prompt without raw body text to recover from HTTP 400 moderation/length blocks."""
    title_clean = ' '.join(str(title or '').split()).strip()[:64] or '精选内容'
    if ratio_key == 'wechat_banner':
        return (
            '创作一张 2.35:1 横版公众号头条封面图（核心主体与标题完整居中于 1:1 方形安全区，左右自然延展留白）。'
            '高级商业编辑插画风格，光线通透，四边留白充足；只完整原样排印给定中文主标题，无水印、无品牌 Logo、无多余小字。\n'
            f'封面主标题（必须完整逐字原样排印）：{title_clean}'
        )
    spec = style_cover_spec(scheme, variant)
    art_direction = style_cover_direction(scheme, variant)
    if media_type == 'video':
        manual_split = [p.strip() for p in re.split(r'[｜|]', title_clean) if p.strip()]
        if len(manual_split) >= 2:
            title_block = (
                f'顶部超大主标题（必须原样排印）：{manual_split[0]}\n'
                f'底部副标题（必须原样排印）：{manual_split[1]}'
            )
        else:
            title_block = f'封面主标题（必须完整逐字原样排印，严禁改写或替换）：{title_clean}'
        return (
            f'创作一张{aspect}的{spec["scene_hint"]}（严格匹配风格：{spec["name"]}）。\n'
            f'1. 底图与配色：{spec["canvas"]}\n'
            f'2. 标题文字：{spec["typography"]}所有文字与标签必须严格收敛在画面中央安全框内（3:4 上下留白 ≥15%、4:3 左右留白 ≥16%，长标题均衡分成 2 行居中，严禁贴边裁切），手机小图一眼看清。\n'
            f'3. 主视觉与标签：围绕主标题按本风格绘制 1–2 个干净具象的核心视觉道具与 2 个{spec["tag_style"]}。{spec["lock"]}禁止水印、品牌 Logo、多余英文与长段小字。\n'
            f'{title_block}'
        )
    return (
        f'创作一张{aspect}的现代商业编辑插画封面，留白清晰、明暗对比强、四边留出 12% 安全边距。'
        f'美术方向：{art_direction}。'
        '画面只完整原样排印给定中文主标题，字形锐利易读，禁止水印、品牌标志、多余小字。\n'
        f'封面主标题：{title_clean}'
    )


def _sanitize_error_text(raw, limit=160):
    text = ' '.join(str(raw or '').split()).strip()
    if not text:
        return ''
    text = _SECRET_LIKE_RE.sub('[redacted]', text)
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    return text


def _upstream_error_detail(response):
    """Extract sanitized (code, message) from an upstream HTTP error response."""
    code = ''
    message = ''
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        err = payload.get('error')
        if isinstance(err, dict):
            raw_code = err.get('code') or err.get('type')
            if isinstance(raw_code, str) and _ERROR_CODE_RE.match(raw_code.strip()):
                code = raw_code.strip()
            message = _sanitize_error_text(err.get('message') or err.get('msg') or '')
        elif isinstance(err, str):
            message = _sanitize_error_text(err)
        if not code:
            raw_code = payload.get('code') or payload.get('type')
            if isinstance(raw_code, (str, int)):
                cand = str(raw_code).strip()
                if _ERROR_CODE_RE.match(cand):
                    code = cand
        if not message:
            message = _sanitize_error_text(payload.get('message') or payload.get('msg') or payload.get('detail') or '')
    if not message:
        try:
            body_text = (response.text or '').strip()
        except Exception:
            body_text = ''
        if body_text and not body_text.lstrip().startswith('<'):
            message = _sanitize_error_text(body_text)
    return code, message


def _upstream_error_code(response):
    return _upstream_error_detail(response)[0]


def _classify_400(code, message):
    low = f'{code} {message}'.lower()
    if any(k in low for k in (
        'insufficient_quota', 'quota', 'insufficient_balance', 'balance',
        'billing', 'credit', 'payment', '余额', '额度', '配额', '欠费',
    )):
        return 'quota'
    if any(k in low for k in (
        'invalid_api_key', 'api_key', 'unauthorized', 'forbidden',
        'invalid_token', '令牌', '密钥',
    )):
        return 'auth'
    if any(k in low for k in (
        'model_not_found', 'no_available_channel', 'no available channel',
        'invalid_model', 'model does not exist', 'unknown model', '无可用渠道', '模型不存在',
    )):
        return 'model'
    if any(k in low for k in (
        'moderation', 'content_policy', 'safety', 'policy_violation',
        'sensitive', 'prohibited', 'blocked', 'nsfw', '审核', '敏感', '违规', '安全',
    )):
        return 'moderation'
    if any(k in low for k in (
        'too long', 'max_length', 'maximum length', 'string_above_max_length',
        'prompt_too_long', 'exceeds', '过长', '长度超限',
    )):
        return 'length'
    if any(k in low for k in (
        'quality', 'size', 'unsupported', 'invalid_value', 'invalid parameter',
        'unknown parameter', 'unrecognized request argument', 'not supported', '不支持',
    )):
        return 'param'
    return 'other'


def decoded_image(client, response, service_url, *, used_compact_fallback=False):
    if not response.is_success:
        status = response.status_code
        code, msg = _upstream_error_detail(response)
        LOG.warning(
            'Cover API non-2xx response (status=%s, code=%s, compact_fallback=%s): %s',
            status, code or '-', used_compact_fallback, msg or '<empty>',
        )
        suffix = f'：{code}' if code else ''
        if status == 429:
            raise IntegrationError(f'生图 API 返回 HTTP 429（上游并发或频率受限{suffix}），请稍后重试')
        if status in (401, 403):
            raise IntegrationError(f'生图 API 返回 HTTP {status}，请核对 API Key 权限与余额')
        if status >= 500:
            raise IntegrationError(f'生图 API 返回 HTTP {status}，上游服务暂不可用，请稍后重试')
        if status == 400:
            bucket = _classify_400(code, msg)
            detail = (
                f'{code}: {msg}'
                if (code and msg and code.lower() not in msg.lower())
                else (msg or code)
            )
            detail_part = f'：{detail}' if detail else ''
            if bucket == 'quota':
                raise IntegrationError(f'生图 API 返回 HTTP 400（上游生图账号余额或额度不足{detail_part}），请充值后重试')
            if bucket == 'auth':
                raise IntegrationError(f'生图 API 返回 HTTP 400（API Key 无效或权限受限{detail_part}），请核对系统设置中的生图配置')
            if bucket == 'model':
                raise IntegrationError(f'生图 API 返回 HTTP 400（生图模型或上游渠道不可用{detail_part}），请核对系统设置中的生图模型名称')
            if bucket == 'moderation':
                extra = '，已自动精简提示词仍被拦截，请微调封面标题后重试' if used_compact_fallback else '，请微调封面标题或文案后重试'
                raise IntegrationError(f'生图 API 返回 HTTP 400（触发上游内容安全审核{detail_part}）{extra}')
            if bucket == 'param':
                raise IntegrationError(f'生图 API 返回 HTTP 400（模型参数不兼容{detail_part}），请核对系统设置中的生图模型名称')
            if detail:
                raise IntegrationError(f'生图 API 返回 HTTP 400（{detail}），请核对额度和配置')
            raise IntegrationError('生图 API 返回 HTTP 400，请核对额度和配置')
        raise IntegrationError(f'生图 API 返回 HTTP {status}，请核对额度和配置')
    try:
        envelope = response.json()
    except ValueError:
        raise IntegrationError('生图 API 返回了非 JSON 响应，请核对服务地址或上游网关状态') from None
    data = envelope.get('data') if isinstance(envelope, dict) else None
    item = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    encoded = item.get('b64_json')
    if isinstance(encoded, str) and 0 < len(encoded) <= IMAGE_LIMIT * 4 // 3 + 4:
        return base64.b64decode(encoded, validate=True)
    url = item.get('url')
    if isinstance(url, str):
        parts, origin = urlsplit(url), urlsplit(service_url)
        if (parts.scheme == 'https' and parts.hostname == origin.hostname and parts.port in (None, 443)
                and not parts.username and not parts.password):
            with client.stream('GET', url) as image:
                if image.is_success:
                    content = BytesIO()
                    for chunk in image.iter_bytes(65536):
                        if content.tell() + len(chunk) > IMAGE_LIMIT:
                            break
                        content.write(chunk)
                    else:
                        return content.getvalue()
    raise IntegrationError('生图 API 未提供可下载的图片，请配置返回 Base64 或同域图片的服务')


def _make_cover_client(*, timeout, transport=None, proxy=None):
    """Create a fresh HTTP/1.1 client so stalled TLS/proxy sockets are never reused across retries."""
    return httpx.Client(
        timeout=timeout,
        trust_env=False,
        follow_redirects=False,
        http2=False,
        transport=transport,
        proxy=proxy,
    )


def _post_with_retry(
    client,
    url,
    key,
    payload,
    *,
    allow_sleep=True,
    transport=None,
    detected_proxy=None,
):
    from ..credits import record_provider_call

    max_attempts = len(CONNECT_RETRY_TIMEOUTS)
    response = None
    winning_proxy = detected_proxy
    for attempt in range(max_attempts):
        started = time.monotonic()
        status = 0
        req_id = ''
        connect_t = CONNECT_RETRY_TIMEOUTS[min(attempt, len(CONNECT_RETRY_TIMEOUTS) - 1)]
        # Alternate proxy <-> direct on retries when a local proxy exists, opening a fresh HTTP/1.1 socket each time
        if transport is not None:
            active_proxy = None
        elif detected_proxy:
            active_proxy = detected_proxy if (attempt % 2 == 0) else None
        else:
            active_proxy = None
        req_timeout = httpx.Timeout(
            READ_TIMEOUT_SECONDS,
            connect=connect_t,
            write=WRITE_TIMEOUT_SECONDS,
            pool=POOL_TIMEOUT_SECONDS,
        )
        try:
            if client is not None and transport is not None:
                response = client.post(url, headers={'Authorization': f'Bearer {key}'}, json=payload)
            else:
                with _make_cover_client(timeout=req_timeout, transport=transport, proxy=active_proxy) as fresh_client:
                    response = fresh_client.post(url, headers={'Authorization': f'Bearer {key}'}, json=payload)
            status = response.status_code
            req_id = response.headers.get('x-request-id') or ''
            winning_proxy = active_proxy
        except _TRANSIENT_CONNECT_ERRORS as exc:
            status = 504
            record_provider_call(
                None,
                provider='apikey_fan_image',
                endpoint='/images/generations',
                model=str((payload or {}).get('model') or ''),
                units=0.0,
                unit_type='images',
                http_status=status,
                duration_ms=int((time.monotonic() - started) * 1000),
                action_key='biz_ai_image_generate',
            )
            if attempt + 1 < max_attempts:
                route_tag = 'proxy' if active_proxy else 'direct'
                next_tag = 'direct' if (detected_proxy and active_proxy) else ('proxy' if detected_proxy else 'direct')
                delay = CONNECT_RETRY_DELAYS[min(attempt, len(CONNECT_RETRY_DELAYS) - 1)]
                LOG.warning(
                    'Cover API transient %s on %s (attempt %d/%d, connect=%.0fs); retrying via %s in %.1fs',
                    type(exc).__name__, route_tag, attempt + 1, max_attempts, connect_t, next_tag, delay,
                )
                if allow_sleep:
                    time.sleep(delay + random.uniform(0.15, 0.75))
                continue
            raise
        record_provider_call(
            None,
            provider='apikey_fan_image',
            endpoint='/images/generations',
            model=str((payload or {}).get('model') or ''),
            request_id=req_id,
            units=float((payload or {}).get('n') or 1) if status < 400 else 0.0,
            unit_type='images',
            http_status=status,
            duration_ms=int((time.monotonic() - started) * 1000),
            action_key='biz_ai_image_generate',
        )
        if response.status_code in _TRANSIENT_GATEWAY_STATUSES and attempt + 1 < max_attempts:
            delay = 5.0 if response.status_code == 429 else CONNECT_RETRY_DELAYS[min(attempt, len(CONNECT_RETRY_DELAYS) - 1)]
            LOG.warning(
                'Cover API returned HTTP %s (attempt %d/%d), retrying after %.1fs backoff',
                response.status_code, attempt + 1, max_attempts, delay,
            )
            if allow_sleep:
                time.sleep(delay + random.uniform(0.2, 0.8))
            continue
        return response, winning_proxy
    return response, winning_proxy


def _build_param_compat_payload(payload, code, msg):
    compat = dict(payload)
    low = f'{code} {msg}'.lower()
    compat.pop('quality', None)
    if 'size' in low or ('quality' not in low and compat.get('size') in _COMPAT_SIZE_FALLBACK):
        cur_size = compat.get('size')
        if cur_size in _COMPAT_SIZE_FALLBACK:
            compat['size'] = _COMPAT_SIZE_FALLBACK[cur_size]
    return compat


def _post_cover_with_fallback(
    client,
    url,
    key,
    payload,
    *,
    fallback_prompt='',
    allow_sleep=True,
    transport=None,
    detected_proxy=None,
):
    """Send image generation request and auto-recover from fixable HTTP 400 errors (param compat / moderation / length)."""
    response, winning_proxy = _post_with_retry(
        client, url, key, payload,
        allow_sleep=allow_sleep, transport=transport, detected_proxy=detected_proxy,
    )
    if response.status_code != 400:
        return response, False, winning_proxy

    code, msg = _upstream_error_detail(response)
    bucket = _classify_400(code, msg)
    LOG.warning(
        'Cover API returned HTTP 400 (model=%s, size=%s, bucket=%s, code=%s): %s',
        payload.get('model'), payload.get('size'), bucket, code or '-', msg or '<empty>',
    )
    if bucket in ('quota', 'auth', 'model'):
        return response, False, winning_proxy

    active_payload = dict(payload)
    if bucket == 'param':
        compat_payload = _build_param_compat_payload(active_payload, code, msg)
        if compat_payload != active_payload:
            LOG.info(
                'Retrying cover API with compatibility payload (model=%s, size=%s, quality=%s)',
                compat_payload.get('model'), compat_payload.get('size'), compat_payload.get('quality'),
            )
            response, winning_proxy = _post_with_retry(
                client, url, key, compat_payload,
                allow_sleep=allow_sleep, transport=transport, detected_proxy=detected_proxy,
            )
            if response.status_code != 400:
                return response, False, winning_proxy
            active_payload = compat_payload
            code, msg = _upstream_error_detail(response)
            bucket = _classify_400(code, msg)
            if bucket in ('quota', 'auth', 'model'):
                return response, False, winning_proxy

    used_compact = False
    if fallback_prompt and fallback_prompt != active_payload.get('prompt') and bucket in ('moderation', 'length', 'other'):
        used_compact = True
        compact_payload = {**active_payload, 'prompt': fallback_prompt}
        LOG.info(
            'Retrying cover API after HTTP 400 (%s) with compact title-only prompt (model=%s, size=%s)',
            bucket, compact_payload.get('model'), compact_payload.get('size'),
        )
        response, winning_proxy = _post_with_retry(
            client, url, key, compact_payload,
            allow_sleep=allow_sleep, transport=transport, detected_proxy=detected_proxy,
        )
        if response.status_code == 400:
            code2, msg2 = _upstream_error_detail(response)
            bucket2 = _classify_400(code2, msg2)
            if bucket2 == 'param':
                compat_compact = _build_param_compat_payload(compact_payload, code2, msg2)
                if compat_compact != compact_payload:
                    LOG.info(
                        'Retrying compact cover payload with parameter compatibility (model=%s, size=%s)',
                        compat_compact.get('model'), compat_compact.get('size'),
                    )
                    response, winning_proxy = _post_with_retry(
                        client, url, key, compat_compact,
                        allow_sleep=allow_sleep, transport=transport, detected_proxy=detected_proxy,
                    )
    return response, used_compact, winning_proxy


def _fit_cover_to_dimensions(source: Image.Image, dimensions: tuple[int, int]) -> Image.Image:
    """Resize a generated cover to exact target dimensions without slicing off edge text or badges.

    Image APIs typically return 2:3 (1024x1536) for 3:4 portrait and 3:2 (1536x1024) for 4:3 landscape.
    A blind center crop (`ImageOps.fit`) slices ~5.5% off both opposing edges, which frequently clips
    titles near the top or mindmap/tag badges near the left/right edges. If the crop strip contains
    meaningful foreground pixels (text/art), keep 100% of the composition intact via `contain` and
    seamlessly extend the outer canvas using the border's own background color/edge strip.
    """
    rgb = source.convert('RGB')
    tw, th = dimensions
    sw, sh = rgb.size
    if sw <= 0 or sh <= 0 or tw <= 0 or th <= 0:
        return ImageOps.fit(rgb, dimensions, Image.Resampling.LANCZOS)
    src_ratio = sw / sh
    dst_ratio = tw / th
    if abs(src_ratio - dst_ratio) / dst_ratio <= 0.02:
        return rgb.resize((tw, th), Image.Resampling.LANCZOS)

    def _median_rgb(samples: list[tuple[int, int, int]]) -> tuple[int, int, int]:
        if not samples:
            return (255, 255, 255)
        n = len(samples)
        rs = sorted(p[0] for p in samples)
        gs = sorted(p[1] for p in samples)
        bs = sorted(p[2] for p in samples)
        return (rs[n // 2], gs[n // 2], bs[n // 2])

    def _strip_intrusion_ratio(box: tuple[int, int, int, int], bg: tuple[int, int, int]) -> float:
        strip = rgb.crop(box)
        if strip.width <= 0 or strip.height <= 0:
            return 0.0
        # Downsample for fast, noise-tolerant inspection
        small = strip.resize((min(64, max(4, strip.width)), min(64, max(4, strip.height))), Image.Resampling.BILINEAR)
        get_px = getattr(small, 'get_flattened_data', small.getdata)
        pixels = list(get_px())
        if not pixels:
            return 0.0
        br, bg_g, bb = bg
        hits = sum(1 for r, g, b in pixels if (abs(r - br) + abs(g - bg_g) + abs(b - bb)) > 60)
        return hits / len(pixels)

    # Sample the 4 corners as the reference canvas background
    c_sz = max(4, min(sw, sh) // 40)
    corner_pixels: list[tuple[int, int, int]] = []
    for box in (
        (0, 0, c_sz, c_sz),
        (sw - c_sz, 0, sw, c_sz),
        (0, sh - c_sz, c_sz, sh),
        (sw - c_sz, sh - c_sz, sw, sh),
    ):
        crop_corner = rgb.crop(box)
        corner_pixels.extend(getattr(crop_corner, 'get_flattened_data', crop_corner.getdata)())
    bg_color = _median_rgb(corner_pixels)

    if src_ratio > dst_ratio:
        # Wider source (e.g. 3:2 -> 4:3): ImageOps.fit would crop left & right strips
        keep_w = int(round(sh * dst_ratio))
        trim_x = max(1, (sw - keep_w) // 2)
        left_intr = _strip_intrusion_ratio((0, 0, trim_x, sh), bg_color)
        right_intr = _strip_intrusion_ratio((sw - trim_x, 0, sw, sh), bg_color)
        if max(left_intr, right_intr) <= 0.035:
            return ImageOps.fit(rgb, dimensions, Image.Resampling.LANCZOS)
        # Preserve full width (keep every left/right badge & headline intact) and seamlessly extend top/bottom
        fitted = ImageOps.contain(rgb, dimensions, Image.Resampling.LANCZOS)
        canvas = Image.new('RGB', dimensions, bg_color)
        pad_top = (th - fitted.height) // 2
        pad_bottom = th - fitted.height - pad_top
        if pad_top > 0:
            top_edge = fitted.crop((0, 0, fitted.width, min(6, fitted.height))).resize((tw, pad_top), Image.Resampling.BILINEAR)
            canvas.paste(top_edge.filter(ImageFilter.GaussianBlur(radius=2)), (0, 0))
        if pad_bottom > 0:
            bot_edge = fitted.crop((0, max(0, fitted.height - 6), fitted.width, fitted.height)).resize((tw, pad_bottom), Image.Resampling.BILINEAR)
            canvas.paste(bot_edge.filter(ImageFilter.GaussianBlur(radius=2)), (0, pad_top + fitted.height))
        canvas.paste(fitted, ((tw - fitted.width) // 2, pad_top))
        return canvas

    # Taller source (e.g. 2:3 -> 3:4): ImageOps.fit would crop top & bottom strips
    keep_h = int(round(sw / dst_ratio))
    trim_y = max(1, (sh - keep_h) // 2)
    top_intr = _strip_intrusion_ratio((0, 0, sw, trim_y), bg_color)
    bot_intr = _strip_intrusion_ratio((0, sh - trim_y, sw, sh), bg_color)
    if max(top_intr, bot_intr) <= 0.035:
        return ImageOps.fit(rgb, dimensions, Image.Resampling.LANCZOS)
    # Preserve full height (keep top headline & bottom elements intact) and seamlessly extend left/right
    fitted = ImageOps.contain(rgb, dimensions, Image.Resampling.LANCZOS)
    canvas = Image.new('RGB', dimensions, bg_color)
    pad_left = (tw - fitted.width) // 2
    pad_right = tw - fitted.width - pad_left
    if pad_left > 0:
        left_edge = fitted.crop((0, 0, min(6, fitted.width), fitted.height)).resize((pad_left, th), Image.Resampling.BILINEAR)
        canvas.paste(left_edge.filter(ImageFilter.GaussianBlur(radius=2)), (0, 0))
    if pad_right > 0:
        right_edge = fitted.crop((max(0, fitted.width - 6), 0, fitted.width, fitted.height)).resize((pad_right, th), Image.Resampling.BILINEAR)
        canvas.paste(right_edge.filter(ImageFilter.GaussianBlur(radius=2)), (pad_left + fitted.width, 0))
    canvas.paste(fitted, (pad_left, (th - fitted.height) // 2))
    return canvas


def _load_cached_cover(cache_file, dimensions, target):
    if not cache_file.is_file() or not 0 < cache_file.stat().st_size <= IMAGE_LIMIT:
        return False
    try:
        with Image.open(cache_file, formats=('PNG',)) as cached:
            if cached.size != dimensions:
                return False
        shutil.copyfile(cache_file, target)
        return True
    except (OSError, ValueError, Image.DecompressionBombError):
        cache_file.unlink(missing_ok=True)
        return False


def generate(
    work,
    config,
    secrets,
    title,
    body,
    formats=None,
    *,
    media_type='video',
    reference_title='',
    scheme='',
    variant='',
    user_prompt='',
    publish_copy='',
    transport=None,
):
    selected = DEFAULT_VIDEO_FORMATS if formats is None else tuple(name for name in FORMATS if name in formats)
    if not selected:
        return
    try:
        url = endpoint(config.get('base_url'))
        if transport is None:
            _ensure_public_host(url)
    except ValueError as exc:
        LOG.warning('Cover API endpoint validation failed: %s', exc)
        raise IntegrationError(str(exc)) from None

    try:
        key = secrets.decrypt(config.get('api_key_encrypted'))
        model = (config.get('model') or '').strip()
        if not key or not model:
            raise IntegrationError('请在系统设置中填写生图模型和 API Key')
        cache_dir = Path(work) / CACHE_DIR
        cache_key = hashlib.sha256(
            f'{COVER_STYLE_PROMPT_VERSION}\0{model}\0{media_type}\0{scheme}\0{variant}\0{reference_title}\0{user_prompt}\0{publish_copy}\0{title}\0{body}'.encode('utf-8')
        ).hexdigest()[:16]
        timeout = httpx.Timeout(
            READ_TIMEOUT_SECONDS,
            connect=CONNECT_TIMEOUT_SECONDS,
            write=WRITE_TIMEOUT_SECONDS,
            pool=POOL_TIMEOUT_SECONDS,
        )
        proxy_url = None if transport is not None else system_proxy_url(url)
        with TemporaryDirectory(prefix='.hd-covers-', dir=work) as scratch, _make_cover_client(
            timeout=timeout, transport=transport, proxy=proxy_url,
        ) as client:
            pending = Path(scratch)
            for name in selected:
                size, dimensions, aspect = FORMATS[name]
                target = pending / f'cover-{name}.png'
                cached = cache_dir / f'{cache_key}-{name}.png'
                if _load_cached_cover(cached, dimensions, target):
                    LOG.info('Reused cached HD cover %s for model=%s', name, model)
                    continue
                started = time.monotonic()
                response, used_compact, winning_proxy = _post_cover_with_fallback(
                    client, url, key,
                    {
                        'model': model,
                        'prompt': cover_prompt(
                            aspect,
                            title,
                            body,
                            media_type=media_type,
                            ratio_key=name,
                            reference_title=reference_title,
                            scheme=scheme,
                            variant=variant,
                            user_prompt=user_prompt,
                            publish_copy=publish_copy,
                        ),
                        'n': 1,
                        'size': size,
                        'quality': 'high',
                    },
                    fallback_prompt=safe_compact_cover_prompt(
                        aspect,
                        title,
                        media_type=media_type,
                        ratio_key=name,
                        scheme=scheme,
                        variant=variant,
                    ),
                    allow_sleep=(transport is None),
                    transport=transport,
                    detected_proxy=proxy_url,
                )
                if transport is None and winning_proxy != proxy_url:
                    with _make_cover_client(timeout=timeout, proxy=winning_proxy) as dl_client:
                        raw = decoded_image(dl_client, response, url, used_compact_fallback=used_compact)
                else:
                    raw = decoded_image(client, response, url, used_compact_fallback=used_compact)
                with Image.open(BytesIO(raw), formats=('PNG', 'JPEG', 'WEBP')) as source:
                    if (source.width < dimensions[0] or source.height < dimensions[1]
                            or source.width * source.height > 20_000_000):
                        raise IntegrationError('生图 API 返回的封面分辨率不符合高清要求')
                    _fit_cover_to_dimensions(source.convert('RGB'), dimensions).save(target)
                cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                staging_cache = cache_dir / f'.tmp-{cache_key}-{name}.png'
                shutil.copyfile(target, staging_cache)
                staging_cache.replace(cached)
                LOG.info('Generated HD cover %s with model=%s in %.1fs', name, model, time.monotonic() - started)
            for name in selected:
                file = f'cover-{name}.png'
                (pending / file).replace(Path(work) / file)
            shutil.rmtree(cache_dir, ignore_errors=True)
    except IntegrationError:
        raise
    except httpx.ConnectTimeout:
        LOG.warning('HD cover generation timed out on TLS/TCP connect (ConnectTimeout)')
        raise IntegrationError(
            '高清封面连接生图服务超时（ConnectTimeout），已自动轮换链路重试仍未能建立连接，'
            '请检查本机代理/VPN 节点或网络状态后点击“重试生成高清封面”，视频已保留'
        ) from None
    except httpx.TimeoutException as exc:
        LOG.warning('HD cover generation timed out (%s)', type(exc).__name__)
        raise IntegrationError(
            f'高清封面生成超时（{type(exc).__name__}），上游生图服务响应过慢，视频已保留，'
            '可稍后点击“重试生成高清封面”或在系统设置更换更快的生图模型'
        ) from None
    except httpx.HTTPError as exc:
        LOG.warning('HD cover generation HTTP error (%s)', type(exc).__name__)
        raise IntegrationError(
            f'高清封面生成失败（{type(exc).__name__}），网络连接异常，请稍后重试或核对生图 API 配置'
        ) from None
    except (InvalidToken, ValueError, binascii.Error, OSError, Image.DecompressionBombError) as exc:
        LOG.warning('HD cover generation failed (%s)', type(exc).__name__)
        raise IntegrationError(f'高清封面生成失败（{type(exc).__name__}），请核对生图 API 配置') from None


def split_article_sections(title: str, body: str, count: int) -> list[tuple[str, str]]:
    """Split a WeChat article into `count` balanced visual sections for body illustrations."""
    if count <= 0:
        return []
    paras = [p.strip() for p in re.split(r'\n\s*\n+|\r?\n', body or '') if p.strip()]
    if not paras:
        return [(title or '正文主图', body or title or '')] * count
    chunk_size = max(1, (len(paras) + count - 1) // count)
    sections: list[tuple[str, str]] = []
    for idx in range(count):
        chunk = paras[idx * chunk_size:(idx + 1) * chunk_size]
        if not chunk:
            chunk = [paras[min(idx, len(paras) - 1)]]
        heading = re.sub(r'^[#*\d一二三四五六七八九十、.\s]+', '', chunk[0]).strip()[:36] or f'第 {idx + 1} 节'
        sections.append((heading, '\n'.join(chunk)[:600]))
    return sections


def wechat_cover_prompt(title: str, body: str) -> str:
    return (
        '根据下面的微信公众号文章创作一张 2.35:1 超宽横版头条封面图（最终裁切为 900×383）。'
        '画面采用高级商业杂志编辑插画或干净现代摄影风格，光线通透、主题一眼看懂。'
        '重要构图要求：核心主体必须完整落在画面正中央的 1:1 方形安全区内，左右两侧延展柔和场景与留白，'
        '以便同时完美适配公众号头条 2.35:1 横幅与分享卡片 1:1 居中裁切。'
        '画面不要堆砌长段文字，不要水印、不要品牌标志、不要乱码汉字。\n'
        f'文章标题：{title}\n<文章节选>\n{(body or "")[:800]}\n</文章节选>'
    )


def wechat_body_prompt(ratio_label: str, title: str, heading: str, section: str, index: int, total: int) -> str:
    return (
        f'为微信公众号文章《{title}》创作第 {index}/{total} 张正文配图（比例：{ratio_label}）。'
        '采用干净克制的现代商业编辑插画或真实质感场景画面，色彩统一、留白舒适、适配手机端阅读。'
        '用直观的视觉隐喻或场景表达本段核心观点，画面中不要出现大段中文文字、不要水印、不要品牌标志、不要乱码。\n'
        f'本节主题：{heading}\n<本节内容>\n{section}\n</本节内容>'
    )


def generate_wechat_images(
    config: dict,
    secrets,
    *,
    title: str,
    body: str,
    include_cover: bool = True,
    body_count: int = 2,
    body_ratio: str = '16:9',
    on_progress=None,
    transport=None,
) -> list[dict]:
    """Generate WeChat cover (2.35:1) and body illustrations (16:9 / 4:3 / 1:1) via admin's image API."""
    if body_ratio not in WECHAT_BODY_SPECS:
        raise IntegrationError('公众号正文配图比例仅支持 16:9、4:3 或 1:1')
    body_count = max(0, min(3, int(body_count)))
    tasks: list[dict] = []
    if include_cover:
        tasks.append({
            'role': 'cover',
            'ratio': WECHAT_COVER_SPEC['ratio'],
            'api_size': WECHAT_COVER_SPEC['api_size'],
            'dimensions': WECHAT_COVER_SPEC['dimensions'],
            'filename': '公众号头条封面-2.35x1.png',
            'label': WECHAT_COVER_SPEC['label'],
            'prompt': wechat_cover_prompt(title, body),
        })
    body_spec = WECHAT_BODY_SPECS[body_ratio]
    for idx, (heading, section) in enumerate(split_article_sections(title, body, body_count), start=1):
        safe_ratio = body_ratio.replace(':', 'x')
        tasks.append({
            'role': 'image',
            'ratio': body_ratio,
            'api_size': body_spec['api_size'],
            'dimensions': body_spec['dimensions'],
            'filename': f'公众号配图-{idx}-{safe_ratio}.png',
            'label': f'正文配图 {idx}（{body_ratio} · {heading[:14]}）',
            'prompt': wechat_body_prompt(body_spec['label'], title, heading, section, idx, body_count),
        })
    if not tasks:
        raise IntegrationError('请至少选择生成封面或 1 张正文配图')

    try:
        url = endpoint(config.get('base_url'))
        if transport is None:
            _ensure_public_host(url)
    except ValueError as exc:
        raise IntegrationError(str(exc)) from None

    try:
        key = secrets.decrypt(config.get('api_key_encrypted'))
        model = (config.get('model') or '').strip()
        if not key or not model:
            raise IntegrationError('请管理员先在「系统设置 → AI模型 → 封面生图」填写模型名称和 API Key')
        timeout = httpx.Timeout(
            READ_TIMEOUT_SECONDS,
            connect=CONNECT_TIMEOUT_SECONDS,
            write=WRITE_TIMEOUT_SECONDS,
            pool=POOL_TIMEOUT_SECONDS,
        )
        outputs: list[dict] = []
        total = len(tasks)
        proxy_url = None if transport is not None else system_proxy_url(url)
        with _make_cover_client(timeout=timeout, transport=transport, proxy=proxy_url) as client:
            for idx, task in enumerate(tasks):
                if on_progress:
                    pct = 10 + int(idx * 85 / total)
                    on_progress(pct, f'正在生成 {task["label"]}（{idx + 1}/{total}）')
                compact_prompt = (
                    safe_compact_cover_prompt(
                        '公众号头条超宽横幅 2.35:1', title, media_type='wechat', ratio_key='wechat_banner',
                    )
                    if task['role'] == 'cover'
                    else (
                        f'为公众号文章创作一张干净克制的现代商业编辑插画配图（比例：{task["ratio"]}），'
                        f'色彩统一、留白舒适、无长段文字、无水印、无品牌 Logo。主题：{(title or "")[:40]}'
                    )
                )
                response, used_compact, winning_proxy = _post_cover_with_fallback(
                    client, url, key,
                    {'model': model, 'prompt': task['prompt'], 'n': 1, 'size': task['api_size'], 'quality': 'high'},
                    fallback_prompt=compact_prompt,
                    allow_sleep=(transport is None),
                    transport=transport,
                    detected_proxy=proxy_url,
                )
                if transport is None and winning_proxy != proxy_url:
                    with _make_cover_client(timeout=timeout, proxy=winning_proxy) as dl_client:
                        raw = decoded_image(dl_client, response, url, used_compact_fallback=used_compact)
                else:
                    raw = decoded_image(client, response, url, used_compact_fallback=used_compact)
                with Image.open(BytesIO(raw), formats=('PNG', 'JPEG', 'WEBP')) as source:
                    if source.width < 320 or source.height < 240 or source.width * source.height > 25_000_000:
                        raise IntegrationError('生图 API 返回的图片分辨率异常，请更换模型或重试')
                    fitted = ImageOps.fit(source.convert('RGB'), task['dimensions'], Image.Resampling.LANCZOS)
                    buf = BytesIO()
                    fitted.save(buf, format='PNG', optimize=True)
                    png_bytes = buf.getvalue()
                outputs.append({
                    'role': task['role'],
                    'ratio': task['ratio'],
                    'dimensions': list(task['dimensions']),
                    'filename': task['filename'],
                    'label': task['label'],
                    'bytes': png_bytes,
                })
        if on_progress:
            on_progress(95, '正在保存并关联到公众号稿件')
        return outputs
    except IntegrationError:
        raise
    except httpx.TimeoutException as exc:
        raise IntegrationError(f'公众号配图生成超时（{type(exc).__name__}），请稍后重试') from None
    except httpx.HTTPError as exc:
        raise IntegrationError(f'公众号配图生成网络异常（{type(exc).__name__}），请稍后重试') from None
    except (InvalidToken, ValueError, binascii.Error, OSError, Image.DecompressionBombError) as exc:
        raise IntegrationError(f'公众号配图生成失败（{type(exc).__name__}），请核对封面生图配置') from None
