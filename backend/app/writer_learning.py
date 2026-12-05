"""File-backed learning rules bound to individual writer profiles."""
from hashlib import sha256
from pathlib import PurePosixPath
import json
import unicodedata
from typing import Literal

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import select

from .db import Record, live_record, now
from .demand_analysis import public_record
from .knowledge import EXTENSIONS, MAX_FILE, safe_path, text_from
from .security import can_record, require_record

FILE_SOURCE = 'learning_file'
EVOLUTION_SKILL = 'writer-self-evolve'


def rule_summary(proposals):
    return '\n\n'.join(
        f"{rule['title']}\n改前：{rule['before'] or '无'}\n改后：{rule['after'] or '无'}"
        for rule in proposals
    )


def bound_writer(db, user, writer_id, *, write=False):
    writer = db.get(Record, writer_id) if isinstance(writer_id, str) and writer_id else None
    if not live_record(writer, 'writers') or writer.payload.get('status') == 'archived':
        raise HTTPException(422, '请选择有效写手')
    require_record(db, user, writer, write=write)
    return writer


def visible_rule(db, user, row):
    writer_id = row.payload.get('writer_id')
    try:
        bound_writer(db, user, writer_id)
        return can_record(db, user, row)
    except HTTPException:
        return False


def learning_file(db, user, writer_id, name, raw, speaker, mode):
    writer = bound_writer(db, user, writer_id, write=True)
    name = PurePosixPath(safe_path(name)).name
    if len(name) > 200 or len(name.splitlines()) != 1 or PurePosixPath(name).suffix.lower() not in EXTENSIONS:
        raise HTTPException(422, '请上传 PDF、DOCX、TXT、MD、CSV 或 JSON 文件，文件名最多200字')
    if len(raw) > MAX_FILE:
        raise HTTPException(422, '单个学习文件最多20 MB')
    digest = sha256(raw).hexdigest()
    records = select(Record).where(Record.kind == 'rules', Record.payload['writer_id'].as_string() == writer.id, Record.owner_id == writer.owner_id)
    for existing in db.scalars(records):
        payload = existing.payload
        if (live_record(existing, 'rules') and payload.get('status') != 'archived'
                and (payload.get('title'), payload.get('source_hash'), payload.get('source_speaker'),
                     payload.get('learning_mode')) == (name, digest, speaker, mode)):
            return existing
    document = text_from(name, raw)
    if name.lower().endswith('.pdf'):
        document = unicodedata.normalize('NFKC', document.replace('\x01', ' ').replace('\u200b', ''))
    document = document.strip()
    db_row = Record(kind='rules', owner_id=writer.owner_id, payload={
        'writer_id': writer.id,
        'title': name, 'source': FILE_SOURCE, 'source_hash': digest, 'source_text': document,
        'source_speaker': speaker, 'learning_mode': mode, 'status': 'uploaded', 'body': '',
    })
    db.add(db_row)
    db.flush()
    return db_row


def rule_context(db, user, writer_id, *, evolving=False):
    try:
        bound_writer(db, user, writer_id)
    except HTTPException:
        return []
    rows = select(Record).where(Record.kind == 'rules', Record.payload['writer_id'].as_string() == writer_id).order_by(Record.updated_at.desc(), Record.id)
    rules = [
        {'id': row.id, 'title': row.payload['title'], 'body': row.payload['body'],
         'status': row.payload['status']}
        for row in db.scalars(rows)
        if live_record(row, 'rules') and can_record(db, user, row)
        and row.payload.get('body') and (row.payload.get('status') == 'adopted'
            or (evolving and row.payload.get('status') == 'candidate'))
    ]
    adopted = [rule for rule in rules if rule['status'] == 'adopted']
    candidates = [rule for rule in rules if rule['status'] == 'candidate'][:15]
    return adopted + candidates


def render_rules(rules, *, evolving=False):
    if not rules:
        return ''
    heading = '当前写手学习与规则' if evolving else '当前写手已采纳的学习规则'
    entries = []
    for rule in rules:
        status = '已采纳' if rule['status'] == 'adopted' else '候选'
        entries.append(f"### {rule['title']} · {status}\n{rule['body']}")
    instruction = ('以下为已有学习结果和规则，候选用于差异分析，不能计作独立改稿证据。'
                   if evolving else '以下为表达偏好或业务写作要求。涉及事实时仍需本次适用且已核验的知识。')
    return '\n\n## ' + heading + '\n\n' + instruction + '\n\n' + '\n\n'.join(entries)


def attach_learning(db, user, ctx, writer_id):
    evolving = ctx['skill'] == EVOLUTION_SKILL
    rules = rule_context(db, user, writer_id, evolving=evolving)
    ctx['prompt'] += render_rules(rules, evolving=evolving)
    ctx['learning_scope'] = writer_id
    ctx['learning_fingerprint'] = fingerprint(rules)


def fingerprint(rules):
    return sha256(json.dumps(rules, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def inputs_current(db, user, ctx):
    if 'learning_fingerprint' not in ctx:
        return True
    rules = rule_context(db, user, ctx['learning_scope'], evolving=ctx['skill'] == EVOLUTION_SKILL)
    return fingerprint(rules) == ctx['learning_fingerprint']


def register(app, get_db, current, authenticate, audit):
    @app.post('/api/rules/files')
    def upload(writer_id: str = Form(...), file: UploadFile = File(...), speaker: str = Form(''),
               mode: Literal['style', 'requirements'] = Form('style'),
               user=Depends(current), db=Depends(get_db)):
        speaker = speaker.strip()
        if len(speaker) > 100 or len(speaker.splitlines()) > 1:
            raise HTTPException(422, '请填写单个发言人标识，最多100字')
        row = learning_file(db, user, writer_id, file.filename or '', file.file.read(MAX_FILE + 1), speaker, mode)
        audit(db, user, '上传写手学习文件', row.id)
        return public_record(db, user, row)

    @app.post('/api/rules/{key}/generate')
    def generate(key: str, request: Request):
        from .writer_style import MAX_DOCUMENT_CHARS, analyze, speaker_turns

        def source(db, user):
            row = db.get(Record, key)
            if not live_record(row, 'rules') or row.payload.get('source') != FILE_SOURCE:
                raise HTTPException(404, '学习文件不存在')
            require_record(db, user, row, write=True)
            bound_writer(db, user, row.payload.get('writer_id'), write=True)
            return row

        def model_settings(db):
            row = db.get(Record, 'system-settings')
            model = row.payload.get('model', {}) if row else {}
            if not model.get('enabled') or not all(model.get(k) for k in ('base_url', 'model', 'api_key_encrypted')):
                raise HTTPException(409, '请先在系统设置中配置并启用写作模型')
            return model

        with app.state.Session() as db:
            user = authenticate(request, db)
            row = source(db, user)
            if row.payload['status'] == 'candidate':
                return public_record(db, user, row)
            if row.payload['status'] != 'uploaded':
                raise HTTPException(409, '当前学习文件状态不支持生成规则')
            config = model_settings(db)
            document = row.payload['source_text']
            speaker = row.payload['source_speaker']
            is_requirements = row.payload['learning_mode'] == 'requirements'
            revision = row.updated_at
        if speaker and not is_requirements:
            document = '\n'.join(speaker_turns(document, speaker))
        if len(document) > MAX_DOCUMENT_CHARS:
            raise HTTPException(422, '可分析文字超过30000字，请将需要学习的片段另存为文件后上传')
        proposals = analyze(app, config, speaker or '所提交的样本', document, requirements=is_requirements)
        if not proposals:
            raise HTTPException(422, '没有提炼到可执行规则，请核对文件内容或发言人标识')
        with app.state.Session.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            user = authenticate(request, db)
            row = source(db, user)
            if row.updated_at != revision or row.payload['status'] != 'uploaded' or model_settings(db) != config:
                raise HTTPException(409, '学习文件或模型配置已变更，请刷新')
            row.payload = {**row.payload, 'status': 'candidate', 'body': rule_summary(proposals)}
            row.updated_at = now()
            audit(db, user, '从学习文件生成写手规则', row.id)
            return public_record(db, user, row)
