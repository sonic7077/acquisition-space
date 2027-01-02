"""Server-side client for the 蝉镜 OpenAPI and its independent TTS/video flow."""
from dataclasses import dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
from tempfile import TemporaryDirectory
from threading import Lock
import time
from urllib.parse import parse_qsl, unquote, urlsplit
from xml.etree import ElementTree

from cryptography.fernet import InvalidToken
import httpx

from .common import IntegrationError
from ..env import read_env_file
from scripts.video_schemes import NARRATION_SPEED


BASE_URL = 'https://open-api.chanjing.cc/open/v1'
ENV_KEYS = ('CHANJING_APP_ID', 'CHANJING_SECRET_KEY')
ACCEPTANCE_TEXT = '这是一条数字人开放平台接入验收语音。'
ROOT = Path(__file__).resolve().parents[3]
MEDIA_LIMIT = 250 * 1024 * 1024
MEDIA_DOWNLOAD_TIMEOUT = 600
RETRY_DELAYS = (3, 6, 10)
RETRYABLE_MEDIA_STATUS = {408, 429, 500, 502, 503, 504}
TOKEN_EXPIRED_CODES = frozenset({10400})
_TOKEN_CACHE_LOCK = Lock()
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}
_TOKEN_REFRESH_LOCKS: dict[str, Lock] = {}


def _chanjing_fallback_proxy() -> str | None:
    """Discover a local loopback proxy for retry fallback when direct route hits ConnectTimeout on macOS."""
    from ..net_proxy import _validate_loopback_proxy
    import sys as _sys
    import urllib.request as _ur

    if os.environ.get('PYTEST_CURRENT_TEST') or os.environ.get('ACQUISITION_DISABLE_SYSTEM_PROXY', '').strip() == '1':
        return None
    for env_name in ('ACQUISITION_HTTP_PROXY', 'HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy'):
        cand = _validate_loopback_proxy(os.environ.get(env_name))
        if cand:
            return cand
    if _sys.platform == 'darwin':
        try:
            proxies = _ur.getproxies()
        except Exception:
            proxies = {}
        for key in ('https', 'http'):
            cand = _validate_loopback_proxy(proxies.get(key))
            if cand:
                return cand
    return None


def _is_access_token_invalid(code, msg, http_status: int = 200) -> bool:
    if http_status == 401 or (type(code) is int and code in TOKEN_EXPIRED_CODES):
        return True
    text = str(msg or '').strip().lower()
    if not text:
        return False
    return ('accesstoken' in text or 'access_token' in text) and any(
        kw in text for kw in ('失效', '过期', '无效', 'invalid', 'expired')
    )


def _token_cache_key(app_id: str, secret_key: str) -> str:
    return hashlib.sha256(f'{app_id}\0{secret_key}'.encode('utf-8')).hexdigest()[:24]


def _token_cache_file() -> Path:
    data_dir = Path(os.environ.get('ACQUISITION_DATA_DIR') or (ROOT / '.data'))
    return data_dir / 'chanjing-token-cache.json'


def _token_lock_for(cache_key: str) -> Lock:
    with _TOKEN_CACHE_LOCK:
        lk = _TOKEN_REFRESH_LOCKS.get(cache_key)
        if lk is None:
            lk = Lock()
            _TOKEN_REFRESH_LOCKS[cache_key] = lk
        return lk


def _read_shared_token(cache_key: str, now_ts: float) -> tuple[str, float] | None:
    with _TOKEN_CACHE_LOCK:
        mem = _TOKEN_CACHE.get(cache_key)
        if mem and mem[0] and now_ts < mem[1]:
            return mem
    path = _token_cache_file()
    if not path.is_file():
        return None
    try:
        with path.open('r', encoding='utf-8') as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
            try:
                raw = json.load(f)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        entry = raw.get(cache_key) if isinstance(raw, dict) else None
        if isinstance(entry, dict):
            tok = str(entry.get('token') or '')
            ref = float(entry.get('refresh_at') or 0)
            if tok and now_ts < ref:
                with _TOKEN_CACHE_LOCK:
                    _TOKEN_CACHE[cache_key] = (tok, ref)
                return tok, ref
    except Exception:
        pass
    return None


def _write_shared_token(cache_key: str, token: str, refresh_at: float) -> None:
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE[cache_key] = (token, float(refresh_at))
    path = _token_cache_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix('.lock')
        with lock_path.open('a+', encoding='utf-8') as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                data = {}
                if path.is_file():
                    try:
                        loaded = json.loads(path.read_text(encoding='utf-8'))
                        if isinstance(loaded, dict):
                            data = loaded
                    except Exception:
                        data = {}
                data[cache_key] = {'token': token, 'refresh_at': float(refresh_at)}
                tmp = path.with_suffix(f'.tmp.{os.getpid()}')
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                tmp.replace(path)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass


def _invalidate_shared_token(cache_key: str, bad_token: str) -> None:
    if not bad_token:
        return
    with _TOKEN_CACHE_LOCK:
        cur = _TOKEN_CACHE.get(cache_key)
        if cur and cur[0] == bad_token:
            _TOKEN_CACHE.pop(cache_key, None)
    path = _token_cache_file()
    if not path.is_file():
        return
    try:
        lock_path = path.with_suffix('.lock')
        with lock_path.open('a+', encoding='utf-8') as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                loaded = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    entry = loaded.get(cache_key)
                    if isinstance(entry, dict) and entry.get('token') == bad_token:
                        loaded.pop(cache_key, None)
                        tmp = path.with_suffix(f'.tmp.{os.getpid()}')
                        tmp.write_text(json.dumps(loaded, ensure_ascii=False), encoding='utf-8')
                        try:
                            os.chmod(tmp, 0o600)
                        except OSError:
                            pass
                        tmp.replace(path)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass


class ChanjingError(IntegrationError):
    def __init__(self, message, *, retryable=False, **details):
        super().__init__(message)
        self.details = details
        self.retryable = retryable


class PollDeadline(Exception):
    pass


@dataclass(frozen=True)
class Poll:
    method: str
    path: str
    first_delay: int
    max_delay: int
    timeout: int


AUDIO_POLL = Poll('POST', '/audio_task_state', 3, 10, 300)
AUDIO_CHUNK_POLL = Poll('POST', '/audio_task_state', 3, 10, 180)
AUDIO_CHUNK_RETRY_POLL = Poll('POST', '/audio_task_state', 3, 10, 240)
CHANJING_TTS_CHUNK_CHARS = 420
VIDEO_POLL = Poll('GET', '/video', 5, 15, 1200)
FILE_POLL = Poll('GET', '/common/file_detail', 3, 10, 90)


def _split_chanjing_chunks(text: str, max_chars: int = CHANJING_TTS_CHUNK_CHARS) -> list[str]:
    """Split long narration text into sentence-aligned chunks for Chanjing /create_audio_task.

    Sending 800-3000+ char scripts in a single cloned-voice /create_audio_task call frequently
    stalls in Chanjing's long-task queue (`status=1`) past the 300s poll deadline. Splitting at
    sentence boundaries (~300-420 chars per chunk) keeps each synthesis fast (~10-30s) and
    isolates retries to individual chunks.
    """
    cleaned = str(text or '').strip()
    if not cleaned or len(cleaned) <= max_chars:
        return [cleaned] if cleaned else []
    raw_sentences = [s.strip() for s in re.split(r'(?<=[。！？!?；;\n])', cleaned) if s.strip()]
    sentences: list[str] = []
    for sent in raw_sentences:
        if len(sent) <= max_chars:
            sentences.append(sent)
            continue
        sub_parts = [p.strip() for p in re.split(r'(?<=[，,、：:])', sent) if p.strip()]
        cur = ''
        for part in sub_parts:
            if len(part) > max_chars:
                if cur:
                    sentences.append(cur)
                    cur = ''
                for i in range(0, len(part), max_chars):
                    sentences.append(part[i:i + max_chars])
            elif cur and len(cur) + len(part) > max_chars:
                sentences.append(cur)
                cur = part
            else:
                cur += part
        if cur:
            sentences.append(cur)
    chunks: list[str] = []
    buf = ''
    for sent in sentences:
        if buf and len(buf) + len(sent) > max_chars:
            chunks.append(buf)
            buf = sent
        else:
            buf += sent
    if buf:
        chunks.append(buf)
    return chunks or [cleaned]


def transient_transport(error):
    cause = error.__cause__
    while cause is not None:
        if isinstance(cause, ssl.SSLError):
            return False
        cause = cause.__cause__
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError))


def expired_upload_signature(response):
    if response.status_code != 403 or len(response.content) > 4096:
        return False
    try:
        error = ElementTree.fromstring(response.content)
    except ElementTree.ParseError:
        return False
    code = error.findtext('Code')
    return error.tag == 'Error' and (code == 'RequestExpired' or (
        code == 'AccessDenied' and error.findtext('Message', '').strip().lower() == 'request has expired.'
    ))


def named(items):
    for item in items:
        if isinstance(item, dict) and all(isinstance(item.get(k), str) and item[k].strip() for k in ('id', 'name')):
            yield item


GENDER_ALIASES = {'male': ('male', '男', '男声', 'man', 'm'), 'female': ('female', '女', '女声', 'woman', 'f')}
INVISIBLE_CHARS = dict.fromkeys(map(ord, '\u200b\u200c\u200d\ufeff'))


def clean_person_name(name):
    return ' '.join(name.translate(INVISIBLE_CHARS).split())


def person_identity_key(name):
    cleaned = clean_person_name(name)
    base = re.split(r'[-—–_（(\s]', cleaned, maxsplit=1)[0].strip()
    return (base or cleaned).casefold()


def matches_gender(item, gender):
    return not gender or str(item.get('gender', '')).strip().lower() in GENDER_ALIASES[gender]


def choose_voice(items, gender=None):
    candidates = list(named(items))
    if gender:
        candidates = [item for item in candidates if matches_gender(item, gender)]

    def rank(item):
        lang = item.get('lang')
        name = item['name']
        chinese = isinstance(lang, str) and (lang.lower().startswith(('zh', 'cn', 'cmn')) or '中文' in lang)
        return (chinese, any(word in name for word in ('普通话', '播报', '讲解', '知性', '温柔')), name, item['id'])

    return max(candidates, key=rank, default=None)


def choose_person(items, *, portrait=False, gender=None, person_id=None):
    for person in sorted(named(items), key=lambda item: (item['name'], item['id'])):
        if (person_id and person['id'] != person_id) or not matches_gender(person, gender):
            continue
        # Keep a full portrait for the opening. The compositor handles the circle.
        figures = [figure for figure in person.get('figures') or [] if isinstance(figure, dict)]
        for figure in sorted(figures, key=lambda figure: figure.get('type') == 'circle_view'):
            if (isinstance(figure, dict) and isinstance(figure.get('type'), str) and figure['type'].strip()
                    and all(type(figure.get(key)) is int and figure[key] > 0 for key in ('width', 'height'))):
                if portrait and figure['height'] <= figure['width']:
                    continue
                return {'id': person['id'], 'name': person['name'], 'figure_type': figure['type'],
                        'width': figure['width'], 'height': figure['height']}
    return None


def object_data(value, path):
    if not isinstance(value, dict):
        raise ChanjingError('数字人服务 data 结构与规范不符', path=path)
    return value


def duration(value, path):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ChanjingError('数字人服务未返回有效的秒级时长', path=path)
    return value


def nonempty_text(value):
    return isinstance(value, str) and bool(value.strip())


def caption_rows(subtitles, seconds):
    raw = []
    if not isinstance(subtitles, list):
        return raw
    limit = float(seconds) if (isinstance(seconds, (int, float)) and math.isfinite(seconds) and seconds > 0) else 0.0
    for item in subtitles:
        if not isinstance(item, dict):
            continue
        start, end, text = (item.get(key) for key in ('start_time', 'end_time', 'subtitle'))
        if not nonempty_text(text) or not all(type(value) in (int, float) and math.isfinite(value) for value in (start, end)):
            continue
        start = max(0.0, float(start))
        end = min(limit, float(end)) if limit > 0 else float(end)
        if start < end:
            raw.append((start, end, text.strip()))
    raw.sort(key=lambda row: (row[0], row[1]))
    rows = []
    last_end = 0.0
    for start, end, text in raw:
        if start < last_end:
            start = last_end
        if end <= start + 1e-4:
            continue
        rows.append((round(start, 4), round(end, 4), text))
        last_end = end
    return rows


def local_values():
    values = tuple(os.environ.get(key) for key in ENV_KEYS)
    if all(nonempty_text(value) for value in values):
        return values
    path = ROOT / '.env.local'
    if not os.path.lexists(path):
        return values
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise ChanjingError('请将项目 .env.local 设置为当前用户拥有的常规文件，权限为 0600')
    local = read_env_file(path, only=ENV_KEYS)
    return tuple(value if value is not None else local.get(key) for value, key in zip(values, ENV_KEYS))


def configured_credentials(config, secrets, *, fallback=True):
    app_id = config.get('app_id')
    encrypted = config.get('secret_key_encrypted')
    if fallback and not app_id and not encrypted:
        return local_values()
    try:
        return app_id, secrets.decrypt(encrypted)
    except (InvalidToken, TypeError, ValueError) as exc:
        raise ChanjingError('数字人密钥无法解密，请在系统设置重新填写并保存') from exc


def error_message(error):
    diagnostic = '，'.join(f'{key}={error.details[key]}' for key in (
        'msg', 'errMsg', 'errReason', 'code', 'path', 'method', 'host', 'reason', 'tool', 'http_status',
        'trace_id', 'task_id', 'status', 'attempts', 'progress',
        'queue_status', 'queue_desc', 'audio_duration',
    ) if error.details.get(key) not in (None, ''))
    return str(error) + (f'（{diagnostic}）' if diagnostic else '')


class ChanjingClient:
    def __init__(self, app_id, secret_key, *, report=None, transport=None,
                 clock=time.monotonic, wall_clock=time.time, sleep=time.sleep, before_submit=None):
        missing = [key for key, value in zip(ENV_KEYS, (app_id, secret_key)) if not nonempty_text(value)]
        if missing:
            raise ChanjingError('请配置缺少的服务端环境变量', missing=missing)
        self._app_id = app_id
        self._secret = secret_key
        self._cache_key = _token_cache_key(app_id, secret_key)
        self._use_shared_cache = transport is None and not os.environ.get('PYTEST_CURRENT_TEST')
        self._token = ''
        self._refresh_at = 0
        self._report = report or (lambda event: None)
        self._before_submit = before_submit
        self._clock, self._wall_clock, self._sleep = clock, wall_clock, sleep
        self._transport = transport
        self._http = httpx.Client(transport=transport, timeout=30, follow_redirects=False, trust_env=False)

    @classmethod
    def from_environ(cls, **options):
        return cls(*local_values(), **options)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._http.close()

    def check_connection(self):
        common = self.list_common_voices()
        if not choose_voice(common):
            raise ChanjingError('数字人账号未返回可用的公共音色', path='/list_common_audio')
        self._select_person(portrait=True)
        try:
            custom, _ = self.list_all_customised_voices(page=1, page_size=20)
        except ChanjingError:
            custom = []
        self._last_audio_check = {
            'common_count': len(common),
            'custom_count': len([v for v in custom if v.get('ready')]),
        }

    def check_audio_connection(self):
        common = self.list_common_voices()
        try:
            custom, _ = self.list_all_customised_voices(page=1, page_size=20)
        except ChanjingError:
            custom = []
        ready_custom = [v for v in custom if v.get('ready')]
        if not common and not ready_custom:
            raise ChanjingError('禅境账号未返回可用的公共音色或定制音色', path='/list_common_audio')
        result = {'common_count': len(common), 'custom_count': len(ready_custom)}
        self._last_audio_check = result
        return result

    def list_common_voices(self):
        items = self._resources('/list_common_audio')
        voices = []
        for item in named(items):
            preview_url = None
            raw_url = item.get('audition') or item.get('audio_path') or item.get('preview_url') or item.get('sample_url')
            if isinstance(raw_url, str) and raw_url.strip():
                try:
                    preview_url = self._verify_url(raw_url.strip())
                except ChanjingError:
                    preview_url = None
            raw_gender = str(item.get('gender') or '').strip().lower()
            gender = next((g for g, aliases in GENDER_ALIASES.items() if raw_gender in aliases), '')
            voices.append({
                'id': item['id'],
                'name': clean_person_name(self._safe(item.get('name')) or '公共音色'),
                'gender': gender,
                'lang': self._safe(item.get('lang')) or '',
                'source': 0,
                'voice_channel': 'common',
                'tts_supported': True,
                'ready': True,
                **({'preview_url': preview_url} if preview_url else {}),
            })
        return voices

    def list_customised_voices(self, *, page=1, page_size=20, source=1):
        path = '/list_customised_audio'
        src = 1 if int(source or 0) == 1 else 0
        data, _ = self._call('POST', path, json={'source': src, 'page': page, 'page_size': page_size})
        data = object_data(data, path)
        items = data.get('list')
        pagination = data.get('page_info')
        if not isinstance(items, list):
            raise ChanjingError('禅境音频服务未返回有效的定制音色列表', path=path)
        voices = []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                continue
            preview_url = None
            raw_url = item.get('audio_path') or item.get('audition') or item.get('preview_url')
            if isinstance(raw_url, str) and raw_url.strip():
                try:
                    preview_url = self._verify_url(raw_url.strip())
                except ChanjingError:
                    preview_url = None
            voices.append({
                'id': item['id'],
                'name': clean_person_name(self._safe(item.get('name')) or '定制音色'),
                'model_type': self._safe(item.get('type')) or '',
                'status': item.get('status'),
                'ready': type(item.get('status')) is int and item['status'] == 2,
                'reason': self._safe(item.get('err_msg') or item.get('err_reason') or item.get('reason')),
                'source': src,
                'voice_channel': 'main_site' if src == 1 else 'openapi',
                'tts_supported': src == 0,
                **({'preview_url': preview_url} if preview_url else {}),
            })
        total_pages = pagination.get('total_page') if isinstance(pagination, dict) else None
        return voices, isinstance(total_pages, int) and page < total_pages

    def list_all_customised_voices(self, *, page=1, page_size=20):
        """Return both OpenAPI channel custom voices (source=0, full TTS + video support)
        and main-site personal voices (source=1, digital human /create_video only)."""
        openapi_voices, has_more_0 = [], False
        mainsite_voices, has_more_1 = [], False
        try:
            openapi_voices, has_more_0 = self.list_customised_voices(page=page, page_size=page_size, source=0)
        except ChanjingError:
            openapi_voices, has_more_0 = [], False
        try:
            mainsite_voices, has_more_1 = self.list_customised_voices(page=page, page_size=page_size, source=1)
        except ChanjingError:
            mainsite_voices, has_more_1 = [], False
        combined = []
        seen = set()
        for item in (*openapi_voices, *mainsite_voices):
            vid = item.get('id')
            if vid and vid not in seen:
                seen.add(vid)
                combined.append(item)
        return combined, bool(has_more_0 or has_more_1)

    def upload_and_create_customised_voice(
        self,
        filename,
        content,
        *,
        name,
        model_type='cicada2.0',
        language='cn',
        preview_text='你好，这是我的定制音色。',
    ):
        """Upload a 30s-5min audio clip to Chanjing OSS and submit an OpenAPI customised voice (source=0)."""
        clean_name = str(name or '').strip()[:40] or '我的禅境定制音色'
        ext = Path(str(filename or 'sample.mp3')).suffix.lower()
        if ext not in ('.mp3', '.wav', '.m4a'):
            ext = '.mp3'
        safe_name = f'voice-clone{ext}'
        endpoint = '/common/create_upload_url'
        data, meta = self._call('GET', endpoint, params={'service': 'make_video_audio', 'name': safe_name})
        info = object_data(data, endpoint)
        sign_url = info.get('sign_url')
        full_path = info.get('full_path')
        file_id = info.get('file_id')
        if not nonempty_text(sign_url) or not nonempty_text(full_path) or not nonempty_text(file_id):
            raise ChanjingError('禅境未返回有效的音频上传地址', **meta)
        allowed_upload_hosts = {'chanjing-prod.oss-cn-shanghai.aliyuncs.com', 'res.chanjing.cc'}
        try:
            link = urlsplit(sign_url)
            allowed = (
                link.scheme == 'https'
                and link.hostname in allowed_upload_hosts
                and link.port in (None, 443)
                and link.username is None
                and link.password is None
                and not any(secret in unquote(sign_url) for secret in (self._secret, self._token) if secret)
            )
        except ValueError:
            allowed = False
        if not allowed:
            raise ChanjingError('禅境音频签名上传域未通过安全验证', **meta)
        public_audio_url = self._verify_url(full_path)
        headers = {'Content-Type': info.get('mime_type') or 'audio/mpeg'}
        try:
            uploaded = self._http.put(sign_url, content=content, headers=headers, timeout=120)
        except httpx.HTTPError as exc:
            raise ChanjingError('禅境克隆音频上传连接失败', method='PUT', reason=type(exc).__name__) from None
        if uploaded.status_code not in (200, 204):
            raise ChanjingError('禅境克隆音频上传被拒绝', method='PUT', http_status=uploaded.status_code)
        self._poll(FILE_POLL, file_id, self._file_ready, params={'id': file_id})
        req_body = {
            'name': clean_name,
            'url': public_audio_url,
            'model_type': model_type if model_type in ('cicada1.0', 'cicada2.0', 'cicada3.0-turbo') else 'cicada2.0',
            'language': 'en' if language == 'en' else 'cn',
            'text': (preview_text or '你好，这是我的定制音色。').strip()[:50],
        }
        voice_id, cmeta = self._call('POST', '/create_customised_audio', json=req_body)
        if not nonempty_text(voice_id):
            raise ChanjingError('禅境未返回新建定制音色 ID', **cmeta)
        return str(voice_id).strip()

    def _synthesize_single_audio_segment(
        self,
        work: Path,
        segment_text: str,
        voice_id: str,
        *,
        speed: float,
        is_custom_openapi: bool,
        ckpt_path: Path,
        wav_target: Path,
        on_stage=None,
    ) -> tuple[dict, float]:
        audio_payload = {
            'audio_man': voice_id,
            'speed': speed,
            'pitch': 0 if is_custom_openapi else 1,
            'text': {'text': segment_text, 'plain_text': segment_text},
        }
        req_sig = hashlib.sha256(f'{voice_id}|{speed}|{segment_text}'.encode('utf-8')).hexdigest()[:24]
        resumed_task_id = ''
        if ckpt_path.is_file():
            try:
                ckpt = json.loads(ckpt_path.read_text(encoding='utf-8'))
                if isinstance(ckpt, dict) and ckpt.get('sig') == req_sig and nonempty_text(ckpt.get('task_id')):
                    resumed_task_id = str(ckpt['task_id']).strip()
            except (OSError, ValueError):
                resumed_task_id = ''

        audio = None
        if resumed_task_id:
            if on_stage:
                on_stage('poll')
            try:
                audio, _ = self._poll(AUDIO_POLL, resumed_task_id, self._audio_ready, json={'task_id': resumed_task_id})
            except ChanjingError:
                try:
                    ckpt_path.unlink(missing_ok=True)
                except OSError:
                    pass
                audio = None

        if audio is None:
            # Submit and poll; if Chanjing leaves a task stuck in `status=1` past the first poll window,
            # resubmit once with a fresh task_id rather than failing the whole video immediately.
            poll_specs = (AUDIO_CHUNK_POLL, AUDIO_CHUNK_RETRY_POLL)
            last_exc: ChanjingError | None = None
            for attempt_idx, poll_spec in enumerate(poll_specs):
                data, meta = self._call('POST', '/create_audio_task', json=audio_payload)
                audio_task_id = object_data(data, '/create_audio_task').get('task_id')
                if not nonempty_text(audio_task_id):
                    raise ChanjingError('禅境音频服务未返回语音任务 ID', **meta)
                try:
                    ckpt_path.write_text(
                        json.dumps({'task_id': str(audio_task_id).strip(), 'sig': req_sig}, ensure_ascii=False),
                        encoding='utf-8',
                    )
                except OSError:
                    pass
                if on_stage:
                    on_stage('poll')
                try:
                    audio, _ = self._poll(poll_spec, audio_task_id, self._audio_ready, json={'task_id': audio_task_id})
                    last_exc = None
                    break
                except ChanjingError as exc:
                    last_exc = exc
                    is_stuck_pending = (
                        '轮询超时' in str(exc)
                        and exc.details.get('status') in (None, 0, 1)
                    )
                    try:
                        ckpt_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    if not is_stuck_pending or attempt_idx + 1 >= len(poll_specs):
                        raise
            if audio is None and last_exc is not None:
                raise last_exc

        audio_url = self._verify_url(audio['full']['url'])
        audio_duration = duration(audio['full'].get('duration'), AUDIO_POLL.path)
        if on_stage:
            on_stage('download')
        self._probe('audio', audio_url, wav_target)
        actual_duration = self._ensure_pcm_wav_duration(wav_target, audio_duration)
        try:
            ckpt_path.unlink(missing_ok=True)
        except OSError:
            pass
        return audio, actual_duration

    @staticmethod
    def _captions_for_segment(audio: dict, seconds: float, *, fallback_text: str = '') -> list[tuple[float, float, str]]:
        captions = caption_rows(audio.get('subtitles'), seconds)
        if not captions and nonempty_text(fallback_text):
            segments = [s.strip() for s in re.split(r'(?<=[。！？!?；;\n])', fallback_text.strip()) if s.strip()]
            if not segments:
                segments = [fallback_text.strip()]
            weights = [max(1, len(s)) for s in segments]
            total_w = sum(weights) or 1
            cursor = 0.0
            captions = []
            for idx, (seg, w) in enumerate(zip(segments, weights)):
                end = seconds if idx == len(segments) - 1 else round(cursor + seconds * w / total_w, 4)
                if end <= cursor:
                    end = min(seconds, round(cursor + 0.05, 4))
                if end > cursor:
                    captions.append((round(cursor, 4), end, seg))
                    cursor = end
        return captions

    def synthesize_narration(self, work, text, *, voice_id='', voice_source=0, gender=None,
                             speed=NARRATION_SPEED, on_progress=None):
        """Synthesize standalone WAV narration + captions.json via Chanjing OpenAPI TTS.

        Long scripts (> 420 chars) are automatically split into sentence-aligned chunks,
        synthesized independently with per-chunk resume & stuck-task recovery, and stitched
        into a single gapless 24kHz mono PCM16 WAV with merged captions.
        """
        cleaned = str(text or '').strip()
        if not nonempty_text(cleaned):
            raise ChanjingError('请输入语音合成文案')
        work = Path(work)
        work.mkdir(parents=True, exist_ok=True)
        chosen_id = (voice_id or '').strip()
        chosen_source = 1 if int(voice_source or 0) == 1 else 0
        if chosen_id and chosen_source == 1:
            raise ChanjingError(
                '当前所选声音属于蝉镜主站个人音色（source=1），蝉镜开放平台独立语音合成接口（/create_audio_task）暂不支持直接调用主站音色，仅支持「数字人口播」直出；动画方案请改选禅境公共音色，或在「数字人 / 禅境数字人」上传录音克隆 OpenAPI 定制音色。',
                path='/create_audio_task',
            )
        if chosen_id:
            voice = {'id': chosen_id, 'name': chosen_id}
            self._emit({'selection': 'voice', 'id': chosen_id, 'source': 0})
        else:
            voice = choose_voice(self._resources('/list_common_audio'), gender)
            if not voice:
                raise ChanjingError('请确认当前禅境账号可以访问公共音色', path='/list_common_audio')
            self._emit({'selection': 'voice', 'id': voice['id'], 'name': voice['name']})
        if on_progress:
            on_progress(20)
        is_custom_openapi = chosen_id.startswith('C-')
        chunks = _split_chanjing_chunks(cleaned, max_chars=CHANJING_TTS_CHUNK_CHARS)

        # Short single-chunk path preserves the exact `chanjing_audio_task.json` checkpoint contract
        if len(chunks) == 1:
            wav_path = work / 'narration.wav'
            ckpt_path = work / 'chanjing_audio_task.json'

            def _single_stage(st: str):
                if on_progress:
                    on_progress(45 if st == 'poll' else 75)

            audio, actual_duration = self._synthesize_single_audio_segment(
                work,
                cleaned,
                voice['id'],
                speed=speed,
                is_custom_openapi=is_custom_openapi,
                ckpt_path=ckpt_path,
                wav_target=wav_path,
                on_stage=_single_stage,
            )
            self._save_captions(work, audio, actual_duration, fallback_text=cleaned)
            if on_progress:
                on_progress(100)
            return actual_duration

        # Multi-chunk path for long scripts (> 420 chars): synthesize chunk-by-chunk & stitch PCM16 WAV
        import wave
        from scripts.pyav_media import convert_audio_to_wav

        full_sig = hashlib.sha256(f"{voice['id']}|{speed}|{cleaned}".encode('utf-8')).hexdigest()[:16]
        chunk_dir = work / '.chanjing-chunks'
        chunk_dir.mkdir(parents=True, exist_ok=True)
        target_rate = 24000
        pause_sec = 0.18
        pause_frames = b'\x00\x00' * int(round(target_rate * pause_sec))

        merged_captions: list[list] = []
        chunk_wav_paths: list[Path] = []
        cursor_sec = 0.0
        total_chunks = len(chunks)

        for idx, seg_text in enumerate(chunks):
            seg_wav = chunk_dir / f'{full_sig}-{idx:03d}.wav'
            seg_norm = chunk_dir / f'{full_sig}-{idx:03d}.24k.wav'
            seg_caps_file = chunk_dir / f'{full_sig}-{idx:03d}.caps.json'
            seg_ckpt = chunk_dir / f'{full_sig}-{idx:03d}.task.json'

            seg_caps: list[tuple[float, float, str]] = []
            seg_dur = 0.0
            if seg_norm.is_file() and seg_norm.stat().st_size > 44 and seg_caps_file.is_file():
                try:
                    with wave.open(str(seg_norm), 'rb') as wf:
                        if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == target_rate and wf.getnframes() > 0:
                            seg_dur = wf.getnframes() / float(target_rate)
                            raw_caps = json.loads(seg_caps_file.read_text(encoding='utf-8'))
                            if isinstance(raw_caps, list):
                                seg_caps = [(float(c[0]), float(c[1]), str(c[2])) for c in raw_caps if len(c) >= 3]
                except Exception:
                    seg_dur = 0.0

            if seg_dur <= 0.0:
                def _chunk_stage(st: str, ci: int = idx):
                    if on_progress:
                        base_p = 20 + int((ci / total_chunks) * 68)
                        step_p = int((0.45 if st == 'poll' else 0.85) * (68 / total_chunks))
                        on_progress(min(92, base_p + step_p))

                audio, raw_dur = self._synthesize_single_audio_segment(
                    work,
                    seg_text,
                    voice['id'],
                    speed=speed,
                    is_custom_openapi=is_custom_openapi,
                    ckpt_path=seg_ckpt,
                    wav_target=seg_wav,
                    on_stage=_chunk_stage,
                )
                # Normalize every chunk to uniform 24kHz mono PCM16 so wave concat is seamless
                need_convert = True
                try:
                    with wave.open(str(seg_wav), 'rb') as wf:
                        if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == target_rate and wf.getnframes() > 0:
                            need_convert = False
                            seg_dur = wf.getnframes() / float(target_rate)
                except Exception:
                    need_convert = True
                if need_convert:
                    convert_audio_to_wav(seg_wav, seg_norm, sample_rate=target_rate, channels=1)
                    with wave.open(str(seg_norm), 'rb') as wf:
                        seg_dur = wf.getnframes() / float(target_rate)
                else:
                    shutil.copy2(seg_wav, seg_norm)
                if seg_dur <= 0.0:
                    seg_dur = float(raw_dur)
                seg_caps = self._captions_for_segment(audio, seg_dur, fallback_text=seg_text)
                try:
                    seg_caps_file.write_text(json.dumps(seg_caps, ensure_ascii=False), encoding='utf-8')
                except OSError:
                    pass

            if idx > 0:
                cursor_sec += pause_sec
            for st_s, ed_s, txt_s in seg_caps:
                merged_captions.append([round(cursor_sec + st_s, 4), round(cursor_sec + ed_s, 4), txt_s])
            cursor_sec += seg_dur
            chunk_wav_paths.append(seg_norm)
            if on_progress:
                on_progress(min(94, 20 + int(((idx + 1) / total_chunks) * 72)))

        wav_path = work / 'narration.wav'
        with TemporaryDirectory(prefix='.chanjing-stitch-', dir=work) as scratch:
            pending_wav = Path(scratch) / 'narration.wav'
            with wave.open(str(pending_wav), 'wb') as out_wf:
                out_wf.setparams((1, 2, target_rate, 0, 'NONE', 'not compressed'))
                for idx, cpath in enumerate(chunk_wav_paths):
                    if idx > 0:
                        out_wf.writeframes(pause_frames)
                    with wave.open(str(cpath), 'rb') as in_wf:
                        out_wf.writeframes(in_wf.readframes(in_wf.getnframes()))
            pending_wav.replace(wav_path)
            pending_caps = Path(scratch) / 'captions.json'
            pending_caps.write_text(json.dumps(merged_captions, ensure_ascii=False), encoding='utf-8')
            pending_caps.replace(work / 'captions.json')

        with wave.open(str(wav_path), 'rb') as final_wf:
            actual_total = final_wf.getnframes() / float(final_wf.getframerate() or target_rate)
        shutil.rmtree(chunk_dir, ignore_errors=True)
        if on_progress:
            on_progress(100)
        return actual_total

    def _safe(self, value):
        if not isinstance(value, str):
            return value if value is None or type(value) in (bool, int, float) else None
        for secret in (self._secret, self._token):
            if secret:
                if secret in value:
                    value = value.replace(secret, '[已脱敏]')
                elif secret in unquote(value):
                    value = unquote(value).replace(secret, '[已脱敏]')
        return value

    def _emit(self, event):
        self._report({key: self._safe(value) for key, value in event.items()})

    def _retry(self, operation, *, deadline=None):
        for attempt, delay in enumerate((*RETRY_DELAYS, None), start=1):
            try:
                return operation()
            except ChanjingError as exc:
                if not exc.retryable or delay is None:
                    if attempt > 1:
                        exc.details['attempts'] = attempt
                    raise
                if deadline is not None and self._clock() + delay >= deadline:
                    raise PollDeadline from None
                self._emit({**exc.details, 'retry': attempt, 'retry_delay': delay})
                self._sleep(delay)

    def _token_value(self, deadline, *, force_refresh: bool = False):
        now_ts = self._wall_clock()
        if not force_refresh and self._token and now_ts < self._refresh_at:
            return self._token
        if self._use_shared_cache:
            with _token_lock_for(self._cache_key):
                now_ts = self._wall_clock()
                if not force_refresh:
                    cached = _read_shared_token(self._cache_key, now_ts)
                    if cached:
                        self._token, self._refresh_at = cached
                        return self._token
                return self._fetch_new_token(deadline)
        return self._fetch_new_token(deadline)

    def _fetch_new_token(self, deadline):
        path = '/access_token'
        result, meta = self._call('POST', path, deadline=deadline,
                                  json={'app_id': self._app_id, 'secret_key': self._secret})
        data = object_data(result, path)
        token, expires = data.get('access_token'), data.get('expire_in')
        now_ts = self._wall_clock()
        if not nonempty_text(token) or type(expires) is not int or expires <= now_ts:
            raise ChanjingError('数字人服务未返回可用的令牌和秒级过期时间', **meta)
        refresh_at = expires - min(60, (expires - now_ts) * 0.1)
        self._token = token
        self._refresh_at = refresh_at
        if self._use_shared_cache:
            _write_shared_token(self._cache_key, token, refresh_at)
        return self._token

    def _call(self, method, path, *, deadline=None, _token_retry: int = 0, **options):
        used_token = self._token_value(deadline) if path != '/access_token' else ''
        headers = {'access_token': used_token} if path != '/access_token' else {}
        start = self._clock()
        base = {'method': method, 'path': path}
        submitting = path in ('/create_audio_task', '/create_video')

        def send():
            timeout = 30 if deadline is None else min(30, deadline - self._clock())
            if timeout <= 0:
                raise PollDeadline
            if submitting and self._before_submit:
                self._before_submit(path)
            attempt_no = send_state['n']
            send_state['n'] += 1
            try:
                if self._transport is None and attempt_no > 0:
                    # On live network retries after a connect/transport drop, alternate direct & local loopback
                    # proxy using a fresh client socket so stale/blackholed TLS routes recover cleanly.
                    alt_proxy = _chanjing_fallback_proxy() if attempt_no % 2 == 1 else None
                    with httpx.Client(
                        proxy=alt_proxy,
                        http2=False,
                        timeout=httpx.Timeout(timeout, connect=min(20.0, float(timeout))),
                        follow_redirects=False,
                        trust_env=False,
                    ) as retry_http:
                        return retry_http.request(method, BASE_URL + path, timeout=timeout, headers=headers, **options)
                return self._http.request(method, BASE_URL + path, timeout=timeout, headers=headers, **options)
            except httpx.HTTPError as exc:
                # Pre-connection errors (ConnectTimeout/ConnectError/ProxyError) never reach Chanjing servers,
                # so retrying is safe & idempotent even for POST /create_audio_task and /create_video.
                pre_connect = isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError, httpx.ProxyError))
                can_retry = (transient_transport(exc) or pre_connect) and (retry_safe or pre_connect)
                raise ChanjingError('数字人服务 HTTPS 请求失败', **base, reason=type(exc).__name__,
                                    retryable=can_retry) from None

        send_state = {'n': 0}
        # Signed URLs can allocate a file ID; mutating POSTs only retry pre-connection failures (zero bytes sent).
        retry_safe = (method == 'GET' and path != '/common/create_upload_url') or path in ('/access_token', AUDIO_POLL.path)
        response = self._retry(send, deadline=deadline)
        base.update(http_status=response.status_code, elapsed_seconds=round(self._clock() - start, 3))
        try:
            envelope = object_data(response.json(), path)
        except (ValueError, ChanjingError):
            raise ChanjingError('数字人服务未返回有效的 JSON 响应', **base) from None

        data = envelope.get('data')
        # Register an issued token before sanitizing even if another field echoes it.
        if path == '/access_token' and isinstance(data, dict) and nonempty_text(data.get('access_token')):
            self._token = data['access_token']
        code = envelope.get('code')
        meta = {**base, 'code': code if type(code) is int else None,
                'trace_id': self._safe(envelope.get('trace_id')), 'msg': self._safe(envelope.get('msg'))}
        if path != '/access_token' and _is_access_token_invalid(code, envelope.get('msg'), response.status_code) and _token_retry < 2:
            if self._token == used_token:
                self._token = ''
                self._refresh_at = 0
            if self._use_shared_cache:
                _invalidate_shared_token(self._cache_key, used_token)
            delay = 0.4 * _token_retry
            if deadline is not None and self._clock() + delay >= deadline:
                raise PollDeadline from None
            self._emit({**meta, 'retry': _token_retry + 1, 'retry_delay': delay, 'reason': 'access_token_expired'})
            if delay > 0:
                self._sleep(delay)
            return self._call(method, path, deadline=deadline, _token_retry=_token_retry + 1, **options)
        details = self._task_details(path, data) if type(code) is int and code == 0 else {}
        self._emit({**meta, **details})
        try:
            from ..credits import record_provider_call
            if path != '/access_token':
                record_provider_call(
                    None,
                    provider='chanjing',
                    endpoint=path,
                    credential_scope=getattr(self, 'credential_scope', 'system'),
                    request_id=str(meta.get('trace_id') or ''),
                    units=1.0,
                    unit_type='calls',
                    http_status=int(response.status_code or 0),
                    duration_ms=int(round((meta.get('elapsed_seconds') or 0) * 1000)),
                    action_key='biz_digital_human_video',
                )
        except Exception:
            pass
        if type(code) is not int or code != 0:
            raise ChanjingError('数字人业务请求失败，已停止', **meta)
        if not response.is_success:
            raise ChanjingError('数字人 HTTP 请求失败，已停止', **meta)
        return data, meta

    def _task_details(self, path, data):
        if path == '/create_video' and isinstance(data, str):
            return {'task_id': self._safe(data)}
        if not isinstance(data, dict):
            return {}
        if path == '/create_audio_task':
            return {'task_id': self._safe(data.get('task_id'))}
        if path == AUDIO_POLL.path:
            full = data.get('full')
            return {**{key: self._safe(data.get(key)) for key in ('id', 'status', 'errMsg', 'errReason')},
                    'media_ready': isinstance(full, dict) and nonempty_text(full.get('url'))}
        if path == VIDEO_POLL.path:
            return {**{key: self._safe(data.get(key)) for key in ('id', 'status', 'queue_status', 'queue_desc', 'progress')},
                    'media_ready': nonempty_text(data.get('video_url'))}
        return {}

    def _resources(self, path):
        data, meta = self._call('GET', path, params={'page': 1, 'size': 20})
        items = object_data(data, path).get('list')
        if not isinstance(items, list):
            raise ChanjingError('数字人服务未返回可用的公共资源列表', **meta)
        return items

    def _poll(self, rule, task_id, evaluate, **options):
        start = self._clock()
        deadline = start + rule.timeout
        delay = rule.first_delay
        last = {'path': rule.path, 'task_id': self._safe(task_id)}
        while deadline - self._clock() > delay:
            self._sleep(delay)
            if self._clock() >= deadline:
                break
            try:
                result, meta = self._call(rule.method, rule.path, deadline=deadline, **options)
            except PollDeadline:
                break
            except ChanjingError as exc:
                if self._clock() >= deadline and exc.retryable:
                    break
                exc.details.setdefault('task_id', self._safe(task_id))
                raise
            data = object_data(result, rule.path)
            last = {**last, **meta, **self._task_details(rule.path, data)}
            if rule == VIDEO_POLL:
                last['msg'] = self._safe(data.get('msg'))
            ready = evaluate(data, last)
            if self._clock() >= deadline:
                break
            if ready:
                return data, round(self._clock() - start, 3)
            delay = min(delay * 2, rule.max_delay)
        if rule.path == '/audio_task_state':
            raise ChanjingError('禅境语音合成轮询超时（上游长时间处于合成中），已停止；建议重试或改选 MiniMax 音频', **last)
        if rule.path == '/common/file_detail':
            raise ChanjingError('禅境素材上传校验轮询超时，已停止', **last)
        raise ChanjingError('数字人任务轮询超时，已停止', **last)

    @staticmethod
    def _audio_ready(data, last):
        if data.get('errMsg') or data.get('errReason'):
            raise ChanjingError('数字人语音生成失败，已停止', **last)
        full = data.get('full')
        return type(data.get('status')) is int and data['status'] == 9 and isinstance(full, dict) and nonempty_text(full.get('url'))

    @staticmethod
    def _video_ready(data, last):
        state = data.get('queue_status')
        if state == 'failed':
            raise ChanjingError('数字人服务已接收任务，但视频合成失败，请用任务编号核对', **last)
        if state not in ('queued', 'processing', 'completed'):
            raise ChanjingError('数字人视频任务返回不可继续的状态，已停止', **last)
        return state == 'completed' and nonempty_text(data.get('video_url'))

    def _verify_url(self, value):
        if not nonempty_text(value):
            raise ChanjingError('数字人服务未返回有效的 HTTPS 媒体 URL')
        try:
            link = urlsplit(value)
            host = link.hostname or ''
            if (link.scheme == 'https' and host.endswith('.chanjing.cc') and host != 'open-api.chanjing.cc'
                    and link.port in (None, 443) and link.username is None and link.password is None
                    and all(secret not in unquote(value) for secret in (self._secret, self._token) if secret)
                    and not any(k.lower() in ('access_token', 'secret_key') for k, _ in parse_qsl(link.query))):
                return value
        except ValueError:
            pass
        raise ChanjingError('数字人服务返回的媒体 URL 未通过 HTTPS 媒体域名或凭证校验')

    def _probe(self, kind, url, destination=None, *, on_progress=None):
        checked_url = self._verify_url(url)
        return self._retry(lambda: self._probe_once(kind, checked_url, destination, on_progress=on_progress))

    @staticmethod
    def _is_valid_audio_signature(head: bytes) -> bool:
        """Accept WAV, MP3 (ID3 or MPEG frame sync), M4A/MP4, OGG, and FLAC returned by Chanjing cicada1.0/2.0/3.0."""
        if len(head) >= 12 and head[:4] in (b'RIFF', b'RF64') and head[8:12] == b'WAVE':
            return True
        if len(head) >= 3 and head[:3] == b'ID3':
            return True
        if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
            return True
        if len(head) >= 8 and head[4:8] == b'ftyp':
            return True
        if len(head) >= 4 and head[:4] in (b'OggS', b'fLaC'):
            return True
        return False

    def _probe_once(self, kind, url, destination, *, on_progress=None):
        start = self._clock()
        status, length = None, None
        # Separate cookie jar. No API headers, redirects, or media URLs in trace output.
        try:
            with httpx.Client(transport=self._transport, timeout=30, follow_redirects=False, trust_env=False) as media:
                with media.stream('GET', url, headers={'Accept-Encoding': 'identity'}) as response:
                    status = response.status_code
                    if status in RETRYABLE_MEDIA_STATUS:
                        raise ChanjingError('数字人媒体服务暂时不可用', media=kind, http_status=status, retryable=True)
                    length = int(response.headers.get('content-length', 0))
                    content_type = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
                    if status != 200 or not 0 < length <= MEDIA_LIMIT:
                        raise ChanjingError('数字人媒体未返回 HTTP 200 或文件大小不符合要求',
                                            media=kind, http_status=status, bytes=length)
                    chunks = response.iter_raw(chunk_size=64 * 1024)
                    first_bytes = next(chunks, b'')
                    while len(first_bytes) < 16:
                        nxt = next(chunks, b'')
                        if not nxt:
                            break
                        first_bytes += nxt
                    if kind == 'audio':
                        signature = self._is_valid_audio_signature(first_bytes)
                        type_ok = (
                            content_type.startswith('audio/')
                            or content_type in ('application/octet-stream', 'binary/octet-stream')
                            or (content_type == 'video/mp4' and len(first_bytes) >= 8 and first_bytes[4:8] == b'ftyp')
                        )
                    else:
                        signature = len(first_bytes) >= 8 and first_bytes[4:8] == b'ftyp'
                        type_ok = content_type.startswith('video/') or content_type in ('application/octet-stream', 'binary/octet-stream')
                    if not signature or not type_ok:
                        raise ChanjingError(
                            '数字人媒体响应未返回预期的媒体格式',
                            media=kind, http_status=status, content_type=content_type or 'unknown',
                        )
                    if destination is not None:
                        with TemporaryDirectory(prefix='.media-', dir=destination.parent) as scratch:
                            pending = Path(scratch) / destination.name
                            with pending.open('xb') as output:
                                received = output.write(first_bytes)
                                last_percent = -1
                                if on_progress:
                                    last_percent = min(100, received * 100 // length)
                                    on_progress(last_percent)
                                for chunk in chunks:
                                    if self._clock() - start > MEDIA_DOWNLOAD_TIMEOUT:
                                        raise ChanjingError('数字人媒体下载超时', media=kind, reason='DownloadTimeout',
                                                            bytes=received, retryable=True)
                                    if received + len(chunk) > length:
                                        raise ChanjingError('数字人媒体下载超过声明大小', media=kind)
                                    received += output.write(chunk)
                                    if on_progress:
                                        percent = min(100, received * 100 // length)
                                        if percent > last_percent:
                                            last_percent = percent
                                            on_progress(percent)
                                if received != length:
                                    raise ChanjingError('数字人媒体下载不完整', media=kind, bytes=received, retryable=True)
                            pending.replace(destination)
        except (httpx.HTTPError, ValueError, OSError) as exc:
            raise ChanjingError('数字人媒体未能通过 HTTPS 访问检查', media=kind,
                                http_status=status, reason=type(exc).__name__, retryable=transient_transport(exc)) from None
        meta = {'media': kind, 'http_status': status, 'bytes': length, 'elapsed_seconds': round(self._clock() - start, 3)}
        self._emit(meta)
        return meta

    def _select_person(self, *, portrait=False, gender=None):
        person = choose_person(self._resources('/list_common_dp'), portrait=portrait, gender=gender)
        if not person:
            if gender:
                label = '男' if gender == 'male' else '女'
                raise ChanjingError(f'当前数字人应用未返回可用的公共{label}数字人，请切换配音或核对平台资源',
                                    path='/list_common_dp')
            raise ChanjingError('请确认当前账号可以访问含有效形态的公共数字人', path='/list_common_dp')
        self._emit({'selection': 'person', **person})
        return person

    def transition_people(self):
        catalog = []
        seen_ids = set()
        by_person = {}
        for item in named(self._resources('/list_common_dp')):
            gender = next((value for value in GENDER_ALIASES if matches_gender(item, value)), None)
            person = choose_person([item], portrait=True, gender=gender)
            if not gender or not person or person['id'] in seen_ids:
                continue
            figure = next(figure for figure in item['figures'] if isinstance(figure, dict)
                          and all(figure.get(field) == person[key] for key, field in (
                              ('figure_type', 'type'), ('width', 'width'), ('height', 'height'))))
            try:
                cover = self._verify_url(figure.get('cover'))
            except ChanjingError:
                continue
            if not cover:
                continue
            seen_ids.add(person['id'])
            cleaned = clean_person_name(person['name'])
            base = person_identity_key(cleaned)
            entry = {'id': person['id'], 'name': cleaned, 'gender': gender, 'thumbnail': cover}
            key = (gender, base)
            if key in by_person:
                idx = by_person[key]
                existing = catalog[idx]
                # Prefer the plain canonical persona entry (without outfit suffix) when duplicates exist.
                if cleaned.casefold() == base and existing['name'].casefold() != base:
                    catalog[idx] = entry
                continue
            by_person[key] = len(catalog)
            catalog.append(entry)
        return catalog

    def selected_transition_person(self, person_id, gender):
        person = choose_person(self._resources('/list_common_dp'), portrait=True, gender=gender, person_id=person_id)
        if person is None:
            raise ChanjingError('所选公共数字人已不可用，请刷新形象列表后重新选择', path='/list_common_dp')
        return person

    def _transition_upload_target(self, name):
        endpoint = '/common/create_upload_url'
        data, meta = self._call('GET', endpoint, params={'service': 'make_video_audio', 'name': name})
        info = object_data(data, endpoint)
        url, file_id = info.get('sign_url'), info.get('file_id')
        if not nonempty_text(url) or not nonempty_text(file_id):
            raise ChanjingError('数字人服务未返回上传地址或文件 ID', **meta)
        storage_host = 'chanjing-prod.oss-cn-shanghai.aliyuncs.com'
        try:
            link = urlsplit(url)
            allowed = (link.scheme == 'https' and link.hostname == storage_host
                       and link.port in (None, 443) and link.username is None and link.password is None
                       and not any(secret in unquote(url) for secret in (self._secret, self._token) if secret))
        except ValueError:
            allowed = False
        if not allowed:
            raise ChanjingError('数字人签名上传域未通过验证', **meta)

        diagnostic = {'method': 'PUT', 'host': storage_host, 'trace_id': meta['trace_id']}
        headers = {'Content-Type': info.get('mime_type') or 'audio/x-wav'}
        return url, file_id, headers, diagnostic

    def upload_transition_audio(self, path):
        content = path.read_bytes()
        target = self._transition_upload_target(path.name)
        refreshed = False

        def upload():
            nonlocal target, refreshed
            if target is None:
                target = self._transition_upload_target(path.name)
            url, file_id, headers, diagnostic = target
            try:
                uploaded = self._http.put(url, content=content, headers=headers, timeout=120)
            except httpx.HTTPError as exc:
                raise ChanjingError('数字人口型同步音频上传连接失败', **diagnostic, reason=type(exc).__name__,
                                    retryable=transient_transport(exc)) from None
            if uploaded.status_code in (200, 204):
                return file_id
            if not refreshed and expired_upload_signature(uploaded):
                refreshed = True
                target = None
                raise ChanjingError('数字人音频上传签名已过期', **diagnostic, http_status=403, retryable=True)
            raise ChanjingError('数字人口型同步音频上传被拒绝', **diagnostic, http_status=uploaded.status_code,
                                retryable=uploaded.status_code in RETRYABLE_MEDIA_STATUS)

        file_id = self._retry(upload)
        self._poll(FILE_POLL, file_id, self._file_ready, params={'id': file_id})
        return file_id

    def _file_ready(self, data, last):
        if data.get('status') in (98, 99, 100):
            raise ChanjingError('数字人配音不可用', **{**last, 'status': data['status'], 'msg': self._safe(data.get('msg'))})
        return data.get('status') == 1

    def video_for_audio(self, audio, person, seconds, output=None, *, personal=False, transition=False,
                        before_download=None):
        request = {'person': {key: person[key] for key in ('id', 'figure_type', 'width', 'height') if key in person},
                   'audio': {'type': 'audio', **audio, 'volume': 100},
                   'screen_width': person['width'], 'screen_height': person['height']}
        if personal:
            request['source'] = 1
        if transition:
            request.update(hide_subtitle=True, add_compliance_watermark=True)
        task_id, meta = self._call('POST', '/create_video', json=request)
        if not nonempty_text(task_id):
            raise ChanjingError('数字人服务未返回视频任务 ID 字符串', **meta)
        try:
            video, wait = self._poll(VIDEO_POLL, task_id, self._video_ready, params={'id': task_id})
        except ChanjingError as exc:
            exc.details['audio_duration'] = seconds
            raise
        url = self._verify_url(video['video_url'])
        actual = duration(video.get('duration'), VIDEO_POLL.path)
        difference = abs(actual - seconds)
        if difference > 2:
            raise ChanjingError('数字人成片和配音的时长差超过 2 秒', audio_duration=seconds,
                                video_duration=actual, duration_difference=round(difference, 3))
        if before_download:
            before_download()
        checks = self._probe('video', url, output)
        return {**checks, 'task_id': self._safe(task_id), 'status': video.get('queue_status'),
                'url': url, 'duration': actual, 'poll_seconds': wait}

    def video_for_tts(
        self,
        text,
        voice_id,
        *,
        gender=None,
        work=None,
        personal_avatar=None,
        public_avatar_id=None,
        audio_source=0,
        speed=NARRATION_SPEED,
    ):
        """Synthesize a digital-human video directly via /create_video TTS (natively supports source=1 main-site voices)."""
        cleaned = str(text or '').strip()
        if not nonempty_text(cleaned):
            raise ChanjingError('请输入语音合成文案')
        if not nonempty_text(voice_id):
            raise ChanjingError('请指定有效的禅境音色 ID')
        person = personal_avatar
        if person is None and public_avatar_id:
            person = self.selected_transition_person(public_avatar_id, gender)
        elif person is None:
            person = self._select_person(portrait=True, gender=gender)
        request = {
            'person': {key: person[key] for key in ('id', 'figure_type', 'width', 'height') if key in person},
            'audio': {
                'type': 'tts',
                'volume': 100,
                'language': 'cn',
                'tts': {
                    'text': [cleaned],
                    'speed': speed,
                    'audio_man': voice_id,
                },
            },
            'screen_width': person['width'],
            'screen_height': person['height'],
        }
        if personal_avatar is not None:
            request['source'] = 1
        if int(audio_source or 0) == 1:
            request['audio_source'] = 1
        task_id, meta = self._call('POST', '/create_video', json=request)
        if not nonempty_text(task_id):
            raise ChanjingError('数字人服务未返回视频任务 ID 字符串', **meta)
        video, wait = self._poll(VIDEO_POLL, task_id, self._video_ready, params={'id': task_id})
        url = self._verify_url(video['video_url'])
        actual = duration(video.get('duration'), VIDEO_POLL.path)
        output = (Path(work) / 'presenter-source.mp4') if work is not None else None
        checks = self._probe('video', url, output)
        if work is not None:
            self._save_captions(Path(work), {}, actual, fallback_text=cleaned)
        return {
            **checks,
            'task_id': self._safe(task_id),
            'status': video.get('queue_status'),
            'url': url,
            'duration': actual,
            'poll_seconds': wait,
        }

    def acceptance(self, text=ACCEPTANCE_TEXT, *, gender=None, work=None, personal_avatar=None, public_avatar_id=None,
                   personal_voice=None):
        if not nonempty_text(text):
            raise ChanjingError('请输入语音合成文案')
        start = self._clock()
        if personal_voice:
            voice = {'id': personal_voice['id'], 'name': personal_voice.get('name') or '本人声音'}
            self._emit({'selection': 'voice', 'id': voice['id'], 'name': voice['name'], 'personal': True})
        else:
            voice = choose_voice(self._resources('/list_common_audio'), gender)
            if not voice:
                raise ChanjingError('请确认当前账号可以访问公共音色', path='/list_common_audio')
            self._emit({'selection': 'voice', 'id': voice['id'], 'name': voice['name']})
        person = personal_avatar
        if person is None and public_avatar_id:
            person = self.selected_transition_person(public_avatar_id, gender)
        elif person is None and work is not None:
            person = self._select_person(portrait=True, gender=gender)

        audio_payload = {'audio_man': voice['id'], 'speed': NARRATION_SPEED,
                         'text': {'text': text, 'plain_text': text}}
        if personal_voice and personal_voice.get('source') == 1:
            try:
                data, meta = self._call('POST', '/create_audio_task', json={**audio_payload, 'source': 1})
            except ChanjingError as exc:
                if exc.details.get('code') != 400:
                    raise
                data, meta = self._call('POST', '/create_audio_task', json=audio_payload)
        else:
            data, meta = self._call('POST', '/create_audio_task', json=audio_payload)
        audio_task_id = object_data(data, '/create_audio_task').get('task_id')
        if not nonempty_text(audio_task_id):
            raise ChanjingError('数字人服务未返回语音任务 ID', **meta)
        audio, audio_wait = self._poll(AUDIO_POLL, audio_task_id, self._audio_ready, json={'task_id': audio_task_id})
        audio_url = self._verify_url(audio['full']['url'])
        audio_duration = duration(audio['full'].get('duration'), AUDIO_POLL.path)
        audio_check = self._probe('audio', audio_url, work / 'narration.wav') if work is not None else None
        if work is not None:
            audio_duration = self._ensure_pcm_wav_duration(work / 'narration.wav', audio_duration)
            self._save_captions(work, audio, audio_duration)

        if person is None:
            person = self._select_person(gender=gender)
        def check_audio():
            nonlocal audio_check
            if audio_check is None:
                audio_check = self._probe('audio', audio_url)

        video = self.video_for_audio({'wav_url': audio_url}, person, audio_duration,
                                     work / 'presenter-source.mp4' if work is not None else None,
                                     personal=personal_avatar is not None, before_download=check_audio)
        return {
            'voice': {'id': self._safe(voice['id']), 'name': self._safe(voice['name'])},
            'person': {key: self._safe(person[key]) for key in ('id', 'name', 'figure_type', 'width', 'height') if key in person},
            'audio': {**audio_check, 'task_id': self._safe(audio_task_id), 'status': audio.get('status'),
                      'url': audio_url, 'duration': audio_duration, 'poll_seconds': audio_wait},
            'video': video,
            'duration_difference': round(abs(video['duration'] - audio_duration), 3), 'elapsed_seconds': round(self._clock() - start, 3),
            'notice': '音频和视频 URL 有有效期，请尽快转存。',
        }

    def acceptance_with_audio(self, audio_path, seconds, *, gender=None, work=None,
                              personal_avatar=None, public_avatar_id=None):
        start = self._clock()
        person = personal_avatar
        if person is None and public_avatar_id:
            person = self.selected_transition_person(public_avatar_id, gender)
        elif person is None:
            person = self._select_person(portrait=True, gender=gender)
        file_id = self.upload_transition_audio(Path(audio_path))
        video = self.video_for_audio(
            {'file_id': file_id},
            person,
            seconds,
            work / 'presenter-source.mp4' if work is not None else None,
            personal=personal_avatar is not None,
            transition=False,
        )
        return {
            'person': {key: self._safe(person[key]) for key in ('id', 'name', 'figure_type', 'width', 'height') if key in person},
            'audio': {'file_id': self._safe(file_id), 'duration': seconds},
            'video': video,
            'duration_difference': round(abs(video['duration'] - seconds), 3),
            'elapsed_seconds': round(self._clock() - start, 3),
        }

    @staticmethod
    def _ensure_pcm_wav_duration(wav_path: Path, fallback_duration: float) -> float:
        """Ensure downloaded audio (WAV/MP3/M4A/OGG/FLAC) is converted to PCM16 WAV readable by wave.open."""
        import wave

        try:
            with wave.open(str(wav_path), 'rb') as wf:
                frames = wf.getnframes()
                rate = wf.getframerate()
                if frames > 0 and rate > 0:
                    return frames / rate
        except Exception:
            pass
        head = b''
        try:
            with wav_path.open('rb') as fp:
                head = fp.read(16)
        except OSError:
            pass
        is_riff_wav = len(head) >= 12 and head[:4] in (b'RIFF', b'RF64') and head[8:12] == b'WAVE'
        # Transcode non-WAV (e.g. cicada2.0 MP3/M4A) or non-PCM WAV (IEEE float32 / RF64) into standard PCM16 WAV
        from scripts.pyav_media import convert_audio_to_wav

        fixed = wav_path.with_suffix('.pcm16.wav')
        try:
            convert_audio_to_wav(wav_path, fixed, sample_rate=24000, channels=1)
            fixed.replace(wav_path)
            with wave.open(str(wav_path), 'rb') as wf:
                frames = wf.getnframes()
                rate = wf.getframerate()
                if frames > 0 and rate > 0:
                    return frames / rate
        except Exception as exc:
            fixed.unlink(missing_ok=True)
            if not is_riff_wav:
                raise ChanjingError('禅境返回的非 WAV 音频转码失败，请重试', reason=type(exc).__name__) from None
        return float(fallback_duration)

    @staticmethod
    def _save_captions(work, audio, seconds, *, fallback_text=''):
        captions = caption_rows(audio.get('subtitles'), seconds)
        if not captions and nonempty_text(fallback_text):
            # Deterministic proportional fallback when Chanjing omits per-sentence subtitles
            segments = [s.strip() for s in re.split(r'(?<=[。！？!?；;\n])', fallback_text.strip()) if s.strip()]
            if not segments:
                segments = [fallback_text.strip()]
            weights = [max(1, len(s)) for s in segments]
            total_w = sum(weights) or 1
            cursor = 0.0
            captions = []
            for idx, (seg, w) in enumerate(zip(segments, weights)):
                end = seconds if idx == len(segments) - 1 else round(cursor + seconds * w / total_w, 4)
                if end <= cursor:
                    end = min(seconds, round(cursor + 0.05, 4))
                if end > cursor:
                    captions.append((round(cursor, 4), end, seg))
                    cursor = end
        if captions:
            with TemporaryDirectory(prefix='.captions-', dir=work) as scratch:
                pending = Path(scratch) / 'captions.json'
                pending.write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
                pending.replace(work / pending.name)

    def recover_media(self, audio_task_id, video_task_id, work, *, on_progress=None):
        audio, _ = self._poll(AUDIO_POLL, audio_task_id, self._audio_ready, json={'task_id': audio_task_id})
        video, _ = self._poll(VIDEO_POLL, video_task_id, self._video_ready, params={'id': video_task_id})
        seconds = duration(audio['full'].get('duration'), AUDIO_POLL.path)
        video_seconds = duration(video.get('duration'), VIDEO_POLL.path)
        if abs(seconds - video_seconds) > 2:
            raise ChanjingError('原数字人视频和配音的时长差超过 2 秒', audio_duration=seconds,
                                video_duration=video_seconds, task_id=self._safe(video_task_id))
        narration, picture = work / 'narration.wav', work / 'presenter-source.mp4'
        self._save_captions(work, audio, seconds)
        if not narration.is_file() or not narration.stat().st_size:
            self._probe('audio', audio['full']['url'], narration)
            self._ensure_pcm_wav_duration(narration, seconds)
        if not picture.is_file() or not picture.stat().st_size:
            self._probe('video', video['video_url'], picture, on_progress=on_progress)

    def recover_video(self, video_task_id, picture, *, on_progress=None):
        video, _ = self._poll(VIDEO_POLL, video_task_id, self._video_ready, params={'id': video_task_id})
        self._probe('video', video['video_url'], picture, on_progress=on_progress)
