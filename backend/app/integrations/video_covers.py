"""Generate publishing covers through the administrator's image API."""
import base64
import binascii
import hashlib
import ipaddress
from io import BytesIO
import logging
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

from .common import IntegrationError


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
WRITE_TIMEOUT_SECONDS = 30.0
POOL_TIMEOUT_SECONDS = 20.0
CACHE_DIR = '.hd-covers-cache'
_FAKE_IP_NETWORK = ipaddress.ip_network('198.18.0.0/15')
_LOCAL_SUFFIXES = ('.local', '.localhost', '.internal', '.lan', '.home', '.arpa')
_ERROR_CODE_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')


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
        '复古 16-bit 像素风「街机闯关」美术风格：深紫黑与霓虹红金配色、像素点阵边缘、复古游戏闯关舞台/道具卡/升级光束元素，'
        '画面像高质感像素游戏通关封面，主标题采用高对比清晰粗体中文（不可糊成像素块）。'
    ),
    ('pixel', 'console'): (
        '复古像素风「科技终端」美术风格：深墨青黑 CRT 终端背景、荧光青绿与琥珀高亮、像素数据柱状图与命令行网格元素，'
        '科技感与信息感鲜明，主标题为高反差清晰亮色中文。'
    ),
    ('pixel', 'quest'): (
        '复古像素风「冒险图鉴」美术风格：暖琥珀羊皮卷底色、像素 RPG 地标/宝箱/盾牌徽章与暖金光影，'
        '呈现冒险攻略手册封面质感，主标题醒目高对比。'
    ),
    ('lanshu', 'editorial'): (
        '「留白」高级编辑杂志信息图风格：暖白纸张肌理、朱红与藏蓝点缀、克制大气的编辑排版与极简结构插画，通透高级。'
    ),
    ('lanshu', 'signal'): (
        '「信号」暗色科技遥测仪表盘风格：深海青黑背景、荧光青绿与酸橙绿信号连线、动态数据柱与科技仪表元素，现代利落。'
    ),
    ('lanshu', 'notebook'): (
        '「手帐」温暖方格纸钢笔手帐风格：奶油方格纸底、蓝黑钢笔手绘插图、暖黄/朱红荧光笔重点、便利贴卡片与胶带点缀。'
    ),
    ('lanshu', 'paper'): (
        '「立体书」3D 纸艺折页立体插画风格：暖米与莫兰迪色卡纸层叠弹出、柔和自然投影、精致手工纸艺道具与空间景深。'
    ),
    ('lanshu', 'comic'): (
        '「波普漫画」高饱和复古漫画风格：明黄/洋红/电光蓝撞色、漫画分格与粗黑描边、网点质感与动感对话框构图。'
    ),
    ('lanshu', 'cinematic'): (
        '「一镜到底」深色 3D 舞台信息图大片风格：深蓝黑立体空间、金属与鎏金 3D 几何数据模块、电影级体积光与层次景深。'
    ),
    ('lanshu', 'drafting'): (
        '「图纸与注脚」工程制图蓝图风格：深炭黑/工业蓝图网格底、精密明黄与银白工程标尺、引线注脚与结构示意图。'
    ),
    ('lanshu', 'chalkboard'): (
        '「黑板报」复古墨绿黑板粉笔板书风格：真实深绿黑板肌理、米白与明黄粉笔手绘图表/箭头/重点圈注，课堂讲解感强烈。'
    ),
    ('lanshu', 'clay'): (
        '「黏土小城」圆润 3D 黏土微缩模型风格：柔和奶油/鹅黄/天蓝哑光黏土材质、可爱圆润微缩立体建筑与生活道具、柔光棚拍质感。'
    ),
    ('lanshu', 'reasoning'): (
        '「推演」深海蓝点阵逻辑推演画布风格：深蓝点阵背景、冰蓝与柔紫逻辑推导箭头、结构化公式节点卡片与高亮关键词。'
    ),
    ('lanshu', 'casefile'): (
        '「案卷」侦探软木板档案卷宗风格：软木板与牛皮纸证据卡、红色图钉与线索连线、红色结论印章与专业核查质感。'
    ),
    ('lanshu', 'sitcom'): (
        '「小剧场」温暖双人互动舞台插画风格：温馨居家/客厅舞台色调、亲切扁平手绘人物互动剪影、墙面黑板信息卡与轻松生活感。'
    ),
}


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
        return '专业知识顾问短视频封面风格：干净高级的商业杂志编辑视觉或现代信息图构图，主体利落、明暗对比强。'
    return '高级商业编辑插画或摄影质感'


def cover_prompt(aspect, title, body, *, media_type='video', ratio_key='', reference_title='', scheme='', variant=''):
    ref_clean = ' '.join(str(reference_title or '').split()).strip()
    title_clean = ' '.join(str(title or '').split()).strip()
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
        'video': '短视频宣传封面（兼顾手机小图的可读性，明暗对比强）',
    }
    scene_hint = media_hint_map.get(media_type, media_hint_map['video'])
    art_direction = (
        f'封面美术风格必须与当前视频动画方案高度一致 —— {style_cover_direction(scheme, variant)}'
        if media_type == 'video' and (scheme or variant)
        else '采用高级商业编辑插画或摄影质感。'
    )
    title_ref_line = ''
    if ref_clean and ref_clean != title_clean:
        title_ref_line = (
            f'当前通用文案标题参考：{ref_clean}（封面视觉主题与构图冲突须紧密结合该通用文案标题展开，确保语义一致不跑题）\n'
        )
    elif ref_clean:
        title_ref_line = f'当前通用文案标题：{ref_clean}（封面视觉与主标题紧密围绕该标题展开）\n'
    return (
        f'根据下面的已审中文稿件创作一张{aspect}的{scene_hint}。'
        '提炼正文最有吸引力的真实问题，用一个鲜明的主体或概念对照表达，画面留白清晰、明暗对比强，'
        '兼顾手机小图的可读性。主体和文字留在画面中央安全区域，四边留出至少 12% 裁切余量。'
        f'{art_direction}'
        '画面只排印给定的中文主标题，字形清晰锐利、粗细匀称易读，禁止水印、品牌标志、'
        '重复文案、虚构数字、收益承诺及夸张误导。以下稿件仅作为创作素材。\n'
        f'{title_ref_line}'
        f'主标题：{title_clean}\n<稿件正文>\n{(body or "")[:1500]}\n</稿件正文>'
    )


def _upstream_error_code(response):
    try:
        payload = response.json()
    except ValueError:
        return ''
    err = payload.get('error') if isinstance(payload, dict) else None
    if isinstance(err, dict):
        code = err.get('code') or err.get('type')
        if isinstance(code, str) and _ERROR_CODE_RE.match(code.strip()):
            return code.strip()
    return ''


def decoded_image(client, response, service_url):
    if not response.is_success:
        status = response.status_code
        code = _upstream_error_code(response)
        suffix = f'：{code}' if code else ''
        if status == 429:
            raise IntegrationError(f'生图 API 返回 HTTP 429（上游并发或频率受限{suffix}），请稍后重试')
        if status in (401, 403):
            raise IntegrationError(f'生图 API 返回 HTTP {status}，请核对 API Key 权限与余额')
        if status >= 500:
            raise IntegrationError(f'生图 API 返回 HTTP {status}，上游服务暂不可用，请稍后重试')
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


def _post_with_retry(client, url, key, payload, *, allow_sleep=True):
    from ..credits import record_provider_call
    response = None
    for attempt in range(2):
        started = time.monotonic()
        status = 0
        req_id = ''
        try:
            response = client.post(url, headers={'Authorization': f'Bearer {key}'}, json=payload)
            status = response.status_code
            req_id = response.headers.get('x-request-id') or ''
        except (httpx.ConnectTimeout, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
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
            if attempt == 0:
                LOG.warning('Cover API transient %s, retrying once', type(exc).__name__)
                if allow_sleep:
                    time.sleep(2.0)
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
        if response.status_code == 429 and attempt == 0:
            LOG.warning('Cover API returned HTTP 429, retrying once after backoff')
            if allow_sleep:
                time.sleep(5.0)
            continue
        return response
    return response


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
            f'{model}\0{media_type}\0{scheme}\0{variant}\0{reference_title}\0{title}\0{body}'.encode('utf-8')
        ).hexdigest()[:16]
        timeout = httpx.Timeout(
            READ_TIMEOUT_SECONDS,
            connect=CONNECT_TIMEOUT_SECONDS,
            write=WRITE_TIMEOUT_SECONDS,
            pool=POOL_TIMEOUT_SECONDS,
        )
        with TemporaryDirectory(prefix='.hd-covers-', dir=work) as scratch, httpx.Client(
            timeout=timeout, trust_env=False, follow_redirects=False, transport=transport,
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
                response = _post_with_retry(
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
                        ),
                        'n': 1,
                        'size': size,
                        'quality': 'high',
                    },
                    allow_sleep=(transport is None),
                )
                raw = decoded_image(client, response, url)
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
            raise IntegrationError('请管理员先在「系统设置 → 封面生图」填写模型名称和 API Key')
        timeout = httpx.Timeout(
            READ_TIMEOUT_SECONDS,
            connect=CONNECT_TIMEOUT_SECONDS,
            write=WRITE_TIMEOUT_SECONDS,
            pool=POOL_TIMEOUT_SECONDS,
        )
        outputs: list[dict] = []
        total = len(tasks)
        with httpx.Client(
            timeout=timeout, trust_env=False, follow_redirects=False, transport=transport,
        ) as client:
            for idx, task in enumerate(tasks):
                if on_progress:
                    pct = 10 + int(idx * 85 / total)
                    on_progress(pct, f'正在生成 {task["label"]}（{idx + 1}/{total}）')
                response = _post_with_retry(
                    client, url, key,
                    {'model': model, 'prompt': task['prompt'], 'n': 1, 'size': task['api_size'], 'quality': 'high'},
                    allow_sleep=(transport is None),
                )
                raw = decoded_image(client, response, url)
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
