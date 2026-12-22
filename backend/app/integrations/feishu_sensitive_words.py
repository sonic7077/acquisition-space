"""Read the review dictionary from the configured Base and keep a local snapshot."""
import hashlib
import json
import threading
from threading import Lock
import time
import unicodedata

from ..db import Record
from .common import IntegrationError, config
from .feishu import Feishu
from .feishu_target import default_url

SNAPSHOT_ID = 'feishu-sensitive-words'
REFRESH_INTERVAL = 1800
_refresh_lock = Lock()
_bg_lock = Lock()
_bg_running: set[int] = set()
FIELDS = {'title': '标题', 'cover': '封面字', 'body': '正文', 'publish_copy': '简述'}
# Legitimate everyday domain terms explicitly excluded from Feishu sensitive-word blocking.
IGNORED_SENSITIVE_WORDS: frozenset[str] = frozenset({'孩子'})


def binding(settings):
    if not settings.get('enabled'):
        return ''
    keys = ('auth_mode', 'app_id', 'app_secret_encrypted')
    target = (settings.get('url') or '').strip() or default_url()
    return hashlib.sha256(json.dumps([target, *(settings.get(key) for key in keys)]).encode()).hexdigest()


def settings_in(db):
    row = db.get(Record, 'system-settings')
    return row.payload.get('feishu', {}) if row else {}


def snapshot_in(db, source):
    row = db.get(Record, SNAPSHOT_ID) if source else None
    return row.payload if row and row.payload.get('binding') == source else {}


def cell_text(value):
    if isinstance(value, list):
        value = ''.join(part.get('text', '') for part in value if isinstance(part, dict))
    return value.strip() if isinstance(value, str) else ''


def read_words(app, settings):
    api = Feishu(app, settings)
    try:
        tables = [table for table in api.items(api.path()) if table.get('name') == '敏感词']
        if len(tables) != 1:
            raise IntegrationError('请核对飞书模板中的「敏感词」表')
        path = api.path(tables[0]['table_id'])
        fields = api.items(path + '/fields')
        if not any(field.get('field_name') == '词' and field.get('type') == 1 for field in fields):
            raise IntegrationError('飞书「敏感词」表缺少文本列「词」')
        words = {}
        for row in api.items(path + '/records'):
            cells = row.get('fields') or {}
            word = cell_text(cells.get('词'))
            if word and normalize(word) not in IGNORED_SENSITIVE_WORDS:
                words.setdefault(word, {'word': word, 'replacement': cell_text(cells.get('替换词')),
                                        'note': cell_text(cells.get('说明'))})
        return list(words.values())
    finally:
        api.http.close()


def refresh(app, *, force=False):
    with _refresh_lock:
        settings = config(app, 'feishu')
        source = binding(settings)
        if not source:
            return {'status': 'disabled'}
        with app.state.Session() as db:
            previous = snapshot_in(db, source)
        if not force and previous and time.time() - previous['synced_at'] < REFRESH_INTERVAL:
            return {'status': 'synced', 'count': len(previous['words'])}
        try:
            words = read_words(app, settings)
        except IntegrationError:
            return {'status': 'stale' if previous else 'unavailable'}
        with app.state.Session.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            if binding(settings_in(db)) != source:
                return {'status': 'unavailable'}
            row = db.get(Record, SNAPSHOT_ID)
            payload = {'binding': source, 'words': words, 'synced_at': time.time()}
            if row:
                row.payload = payload
            else:
                db.add(Record(id=SNAPSHOT_ID, kind='review_word_snapshot', payload=payload))
        return {'status': 'synced', 'count': len(words)}


def schedule_refresh(app):
    """Return cached snapshot status immediately; refresh Feishu dictionary in a single background thread if stale."""
    settings = config(app, 'feishu')
    source = binding(settings)
    if not source:
        return {'status': 'disabled'}
    with app.state.Session() as db:
        previous = snapshot_in(db, source)
    prev_count = len(previous.get('words', [])) if previous else 0
    if previous and time.time() - previous['synced_at'] < REFRESH_INTERVAL:
        return {'status': 'synced', 'count': prev_count}
    app_key = id(app)
    with _bg_lock:
        if app_key in _bg_running:
            return {'status': 'refreshing', 'count': prev_count}
        _bg_running.add(app_key)

    def _run():
        try:
            refresh(app, force=False)
        except Exception:
            pass
        finally:
            with _bg_lock:
                _bg_running.discard(app_key)

    threading.Thread(target=_run, name='feishu-sensitive-words-refresh', daemon=True).start()
    return {'status': 'refreshing', 'count': prev_count}


def review_dictionary(db):
    source = binding(settings_in(db))
    return snapshot_in(db, source) if source else None


def normalize(text):
    return unicodedata.normalize('NFKC', text).casefold()


def matches_in(payload, words):
    fields = {label: normalize(payload.get(key) or '') for key, label in FIELDS.items()}
    matches = []
    for item in words:
        # Words from Feishu are literal phrases, regardless of regex punctuation.
        needle = normalize(item['word'])
        if not needle or needle in IGNORED_SENSITIVE_WORDS:
            continue
        locations = [label for label, value in fields.items() if needle in value]
        if locations:
            matches.append({**item, 'fields': locations})
    return matches
