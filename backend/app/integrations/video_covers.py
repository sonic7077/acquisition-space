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
from PIL import Image, ImageOps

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


VIDEO_STYLE_COVER_ART_DIRECTION: dict[tuple[str, str], str] = {
    ('pixel', 'arcade'): (
        '16-bit 复古像素风「街机闯关」材质：米白方格笔记纸底纹搭配精致黑边 16-bit 像素图标道具、像素双向对比箭头、'
        '暖黄像素描边标签牌与红金小星尘点缀，主/副标题采用深炭黑超粗体加粗白贴纸描边。'
    ),
    ('pixel', 'console'): (
        '16-bit 复古像素风「科技终端」材质：浅灰蓝精密方格纸底纹（或深青网格卡片对比）搭配精致像素终端/数据柱/盾牌道具、'
        '青绿高亮标签与双向箭头，主/副标题采用高对比粗体加粗白贴纸外描边。'
    ),
    ('pixel', 'quest'): (
        '16-bit 复古像素风「冒险图鉴」材质：温暖米黄方格羊皮笔记纸底纹搭配精致像素药瓶/金币袋/盾牌/天平等 RPG 道具插画、'
        '米黄黑框圆角像素标签牌与暖金光点，主/副标题采用深炭黑超粗体加粗白贴纸描边。'
    ),
    ('lanshu', 'editorial'): (
        '「留白」高级编辑信息图材质：米白极简方格纸底纹、朱红与藏蓝重点点缀、精致扁平编辑插画道具与米白黑框标签牌，'
        '主/副标题采用深炭黑粗体加粗白贴纸外描边，通透高级。'
    ),
    ('lanshu', 'signal'): (
        '「信号」科技信息图材质：清爽浅蓝灰精密网格底纹搭配青绿与深海蓝科技仪表/数据柱道具、利落描边标签牌，'
        '主/副标题采用高反差粗体加粗白贴纸外描边。'
    ),
    ('lanshu', 'notebook'): (
        '「手帐」方格纸手绘手帐材质：温暖米白方格手帐纸底纹、精致钢笔描边彩色手绘道具、米黄手帐标签牌与零星彩点，'
        '主/副标题采用深炭黑粗体加粗白贴纸描边，亲切耐看。'
    ),
    ('lanshu', 'paper'): (
        '「立体书」3D 纸艺折页材质：米白细格卡纸底纹搭配立体层叠手工纸艺道具、柔和自然投影与卡纸描边标签牌，'
        '主/副标题采用深炭黑粗体加粗白贴纸描边。'
    ),
    ('lanshu', 'comic'): (
        '「波普漫画」复古漫画贴纸材质：暖白方格漫画纸底纹搭配粗黑描边高饱和道具、动感对比箭头与漫画标签牌，'
        '主/副标题采用深炭黑超粗体加粗白贴纸外描边。'
    ),
    ('lanshu', 'drafting'): (
        '「图纸与注脚」工程制图材质：清爽方格制图纸底纹搭配精密线稿道具插画、标注引线与清晰描边标签牌，'
        '主/副标题采用深色粗体加粗白贴纸描边。'
    ),
    ('lanshu', 'chalkboard'): (
        '「黑板报」粉笔方格板书材质：复古墨绿暗格黑板底纹搭配明黄/米白粉笔手绘道具插画、粉笔对比箭头与框线标签牌，'
        '主/副标题采用亮白/明黄高反差粗体配深色立体投影。'
    ),
    ('lanshu', 'reasoning'): (
        '「推演」点阵逻辑信息图材质：清爽浅蓝灰方格点阵底纹搭配逻辑节点/公式/天平道具与蓝黑描边标签牌，'
        '主/副标题采用深藏蓝粗体加粗白贴纸描边。'
    ),
    ('lanshu', 'casefile'): (
        '「案卷」档案笔记图鉴材质：米黄方格档案纸底纹搭配牛皮纸证据卡/放大镜/印章等核查道具与红黑描边标签牌，'
        '主/副标题采用深炭黑粗体加粗白贴纸描边。'
    ),
    ('lanshu', 'sitcom'): (
        '「小剧场」生活互动插画材质：温暖米白方格纸底纹搭配亲切扁平手绘生活道具与米黄描边标签牌，'
        '主/副标题采用深炭黑粗体加粗白贴纸描边。'
    ),
    ('markmap', 'mindmap'): (
        '「思维导图」白板手绘圈注知识图谱材质：干净暖白知识画板底纹、彩色圆角卡片分支连线、'
        '手绘朱红圈注、荧光黄高亮笔触与便签提醒气泡，主/副标题采用深炭黑粗体加粗白贴纸描边。'
    ),
    ('flat', 'vector'): (
        '「平涂矢量」质感平涂动画封面材质：无生硬粗黑描边，暖米白与低饱和灰蓝实景底色、仅以琥珀亮黄 (#F0C25C) 作为单一高饱和焦点主色，'
        '极简侧身人物与实景道具（台灯、凭证、资金摞、宣传牌）柔和光晕层次，主/副标题采用深炭黑粗体加粗白贴纸描边。'
    ),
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


def style_cover_direction(scheme: str = '', variant: str = '') -> str:
    sc = (scheme or '').strip().lower()
    va = (variant or '').strip().lower()
    if (sc, va) in VIDEO_STYLE_COVER_ART_DIRECTION:
        return VIDEO_STYLE_COVER_ART_DIRECTION[(sc, va)]
    if sc == 'pixel':
        return VIDEO_STYLE_COVER_ART_DIRECTION[('pixel', 'arcade')]
    if sc == 'lanshu':
        return VIDEO_STYLE_COVER_ART_DIRECTION[('lanshu', 'editorial')]
    if sc == 'framevideo':
        return '温暖米白方格纸知识海报风格：精致清晰的主体/对比图标道具、米黄黑框圆角标签牌、粗白描边深炭黑贴纸大字，手机端一眼抓人。'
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
    media_hint_map = {
        'wechat': '微信公众号文章封面（适合公众号信息流与长文阅读，高级克制的编辑杂志感，留白通透）',
        'tietu': '小红书 / 抖音图文贴首图封面（信息流高点击杂志视觉，主体鲜明、色彩和谐、手机端小图一眼可读）',
        'moments': '微信朋友圈封面配图（温暖真实的商业生活/专业顾问视觉，干净克制、无廉价广告感、兼容九宫格与单图展示）',
        'video': '高点击知识短视频方格纸信息图封面（兼顾手机小图一眼读懂）',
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
        art_direction = style_cover_direction(scheme, variant)
        manual_split = [p.strip() for p in re.split(r'[｜|]', title_clean) if p.strip()]
        has_manual_split = len(manual_split) >= 2
        if has_manual_split:
            top_headline = manual_split[0]
            bottom_headline = manual_split[1]
            ratio_layout = (
                '竖版 3:4 构图：顶部超大主标题居于上 1/4 处，中部视觉对比/核心道具与标签牌居于画幅正中，底部副标题问句居于下方安全区，三段之间留出舒适方格纸呼吸感。'
                if ratio_key == 'portrait'
                else '横版 4:3 构图：同样采用方格纸三段居中海报布局，顶部超大主标题居中，中部核心道具/左右对比插画与标签牌横向舒展居中，底部副标题问句紧贴下方安全区，整体紧凑醒目不裁切。'
            )
            text_spec = (
                '2. 顶部超大主标题：必须完整原样排印给定的顶部主标题，采用超粗饱满深炭黑中文字体 + 粗白贴纸外描边 + 轻微柔和立体投影，手机小图一眼看清。\n'
                '3. 中部核心主题视觉图解与标签牌：严格围绕主标题与真实稿件核心绘制精致醒目的主题物件插画（如手机短视频屏/保单/天平/药瓶/钱袋/盾牌等契合主题的具象道具），'
                '若涉及双方对比则在中间加入清晰的双向箭头 ↔；并在道具正下方放置干净的「米黄底黑框圆角标签牌」，'
                '用简短清晰的深色中文标出标题或稿件中的核心词（2–6 字，严禁编造稿件外的产品名与数字）。\n'
                '4. 底部副标题问句：必须原样排印给定的底部副标题问句，采用与顶部一致的深色超粗体 + 粗白贴纸外描边 + 轻投影。\n'
            )
            headline_lines = (
                f'顶部超大主标题（必须原样排印）：{top_headline}\n'
                f'底部副标题问句（必须原样排印）：{bottom_headline}\n'
            )
        else:
            ratio_layout = (
                '竖版 3:4 构图：顶部超大主标题居于上方视觉焦点区（按自然语义均衡排成 1–2 行，字号最大最醒目），中下部安排紧扣标题主题的精致视觉插画与米黄标签牌，整体呼吸感强、手机小图一眼读懂标题。'
                if ratio_key == 'portrait'
                else '横版 4:3 构图：顶部超大主标题横向居中醒目排布（1–2 行均衡折行），中下部安排紧扣标题主题的横向核心道具/对比插画与米黄标签牌，画面紧凑平衡不裁切。'
            )
            text_spec = (
                '2. 顶部超大主标题（唯一主角文字）：必须严格、完整、逐字排印下方给定的「封面主标题」（可按自然语义均衡分成 1–2 行），'
                '采用超粗饱满深炭黑中文字体 + 粗白贴纸外描边 + 轻微柔和立体投影；严禁将主标题替换、截断或改写成正文里的其他句子或无关短词。\n'
                '3. 中部主题视觉图解与简短标签牌：画面主体插画与道具必须直接演绎「封面主标题」所表达的核心话题（严禁跑题去画正文边缘细节），'
                '如涉及对比可在道具间使用清晰双向箭头 ↔；道具下方仅放 2–4 个简短干净的「米黄底黑框圆角标签牌」（2–6 字，严格取自标题与真实稿件，严禁编造稿件外的产品名与数字）。\n'
                '4. 画面精简克制：除上述「封面主标题」与 2–4 个简短标签牌外，严禁在底部另起第二套长标题、副标题或冗长问句，避免喧宾夺主和文案重复。\n'
            )
            headline_lines = (
                f'封面主标题（必须完整逐字原样排印，严禁改写或替换）：{title_clean}\n'
            )
        return (
            f'根据下面的中文标题与已审稿件创作一张{aspect}的{scene_hint}。'
            '【按标题生成的知识短视频方格纸贴纸封面模板】：\n'
            '1. 底图：干净高留白的方格笔记纸网格背景（四周边缘可点缀极少量细微黑/黄圆点与轻斜线笔触，保持画面极其干净清爽）。\n'
            f'{text_spec}'
            f'5. 画幅与风格：{ratio_layout} 封面美术材质须匹配当前视频动画方案 —— {art_direction}\n'
            '6. 严格约束：四边留出至少 10% 安全留白；文字必须锐利工整无错别字乱码；禁止水印、品牌 Logo、多余英文、长段小字、虚构数字、收益承诺及夸张误导。以下稿件仅作为理解标题背景与提炼视觉道具的参考素材。\n'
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
            f'创作一张{aspect}的干净方格纸知识短视频海报封面。'
            f'1. 背景：高留白方格笔记纸底纹，美术材质：{art_direction}\n'
            '2. 文字：深炭黑超粗中文字体 + 粗白贴纸描边 + 轻投影，四边留足 10% 安全边距，手机小图一眼看清。\n'
            '3. 主视觉：围绕主标题绘制 1–2 个干净具象的几何/商业图标插画与 2 个简洁米黄标签牌，禁止水印、品牌 Logo、多余英文与长段小字。\n'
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
            f'{model}\0{media_type}\0{scheme}\0{variant}\0{reference_title}\0{user_prompt}\0{publish_copy}\0{title}\0{body}'.encode('utf-8')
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
                    ImageOps.fit(source.convert('RGB'), dimensions, Image.Resampling.LANCZOS).save(target)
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
