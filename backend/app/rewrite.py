"""Versioned rewrite inputs and structured candidate output, without overwriting sources."""
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from fastapi import Depends,HTTPException
from pydantic import BaseModel,Field
from sqlalchemy import select
from .db import Record,as_record,live_record,now
from .security import can_record, require_ip, require_record
from .knowledge import writer_knowledge_documents
from .writer_profiles import CONTENT_SKILLS, FORMAT_REFERENCE_HEADING, get_writer, revision
from .writing import DRAFT_LIMITS, ORAL_SKILLS, PUBLISH_COPY_INSTRUCTION, attach_knowledge, build_context, is_generic_draft, length_instruction, reference_context, relative_length_ranges, resolve_writer_model_config, video_publish_copy
from .demand_analysis import attach_demand, labels
from .career_growth import is_koubo_route_locked
from .writer_learning import attach_learning
from .integrations.kepu_caption import MAX_HASHTAGS, extract_source_hashtags
from .integrations.writing_skills import apply_writing_skill_strategy

class RewriteInput(BaseModel):
    version:int
    ip_id: str | None = None
    writer_id:str
    writer_version:int
    skill:str='viral-rewrite-writer'
    reference:str=Field(default='',max_length=20000)
    transcript_confirmed:bool=False
    comment_ids:list[str]=Field(default_factory=list,max_length=50)
    need_id:str|None=None
    instructions:str=Field(default='',max_length=2000)
    request_id:str=Field(default='',max_length=100)
    koubo_route:str|None=Field(default=None,max_length=20)
    world_name:str=Field(default='',max_length=40)
    primary_style:str|None=Field(default=None,max_length=40)
    secondary_style:str|None=Field(default=None,max_length=40)


def generic_writer_preferences(profile):
    style_questions = {'2', '5', '6', '7', '8', '10'}
    if not profile.get('skill_text_edited'):
        preferences = [f'{number}. {answer}' for number, answer in enumerate(profile.get('answers', []), 1)
                       if str(number) in style_questions]
        preferences.extend(rule['title'] + '：' + rule.get('after', '') for rule in profile.get('rules', [])
                           if rule.get('status') == 'adopted')
        return '\n'.join(preferences)

    preferences = []
    # Generic material tasks use style sections without importing personal identity or evidence.
    sections = re.split(r'^#{1,2}[ \t]+([^\n]+)\n', profile['skill_text'], flags=re.MULTILINE)
    for heading, section in zip(sections[1::2], sections[2::2]):
        heading = heading.strip()
        if heading in ('结构与节奏', '语感规则', '语感规则（仅已采纳）', '通用稿表达规则'):
            preferences.append(section.strip())
        elif heading == '我的12问':
            answers = re.split(r'^###[ \t]+(\d+)\.[ \t]+[^\n]*\n', section, flags=re.MULTILINE)
            preferences.extend(f'{number}. {answer.strip()}' for number, answer in zip(answers[1::2], answers[2::2])
                               if number in style_questions)
    return '\n'.join(preferences)


def writer_context(db,user,ctx,writer_id,writer_version,*,knowledge_query='', generic=False):
    demand = ctx.get('demand_snapshot', {})
    demand_terms = '\n'.join(demand.get(field) or '' for field in ('title', 'body', 'sel_topic', 'doc_name', 'product')).strip()
    if demand_terms:
        knowledge_query = demand_terms[:1500] + '\n' + knowledge_query
    if writer_id.startswith('default:'):
        from .default_writers import apply_context
        attach_knowledge(ctx, writer_knowledge_documents(db, user), knowledge_query=knowledge_query)
        return apply_context(db,user,ctx,writer_id,writer_version,generic=generic)
    row=get_writer(db,user,writer_id);revision(row,writer_version)
    if row.payload['status']!='active':raise HTTPException(409,'请先生成并启用可用写手')
    p=row.payload
    content = ctx['skill'] in CONTENT_SKILLS
    if p.get('skill') and ctx['skill'] != p['skill'] and (not content or p['skill'] not in CONTENT_SKILLS):
        raise HTTPException(422, '辅助分析写手须使用对应的基础 Skill')
    docs = writer_knowledge_documents(db, user)
    if generic:
        docs = [
            doc for doc in docs
            if (doc.payload or {}).get('source_writer_id') != row.id
            and (doc.payload or {}).get('source') != 'owner_profile'
        ]
    attach_knowledge(ctx, docs, knowledge_query=knowledge_query,
                     pinned_ids=p.get('knowledge_ids', []),
                     preferred_ids=[source['id'] for source in p.get('knowledge_sources', [])])
    sources = [{k: source[k] for k in ('id', 'title', 'hash', 'category_id', 'category_path')}
               for source in ctx['sources']]
    ctx['knowledge_snapshot'] = {'documents': sources, 'count': len(sources),
                                 'fingerprint': hashlib.sha256(json.dumps(sources, sort_keys=True, ensure_ascii=False).encode()).hexdigest()}
    snapshot={k:copy.deepcopy(p.get(k)) for k in ('name','version','answers','skill_text','word_limit','skill')}
    snapshot.update(id=row.id,ip_id=row.ip_id)
    ctx['writer_snapshot'] = snapshot
    # Keep the full export in the snapshot and apply the archived personal rules with the live task template.
    if generic:
        ctx['prompt'] += ('\n所选写手的受众与表达偏好（仅作风格参考，不套用个人身份、签名、产品或经历）：\n'
                          + generic_writer_preferences(p))
    else:
        config = p['skill_text']
        if not p.get('skill_text_edited'):
            config = config.rpartition('\n' + FORMAT_REFERENCE_HEADING)[0] or config
        ctx['prompt']+='\n专属写手配置（应用本号的身份、称呼、禁区及已采纳语感；文体按本次所选模板）：\n'+config
        ctx['prompt']+='\n知识规则以本次任务为准。请使用系统为此次任务提供的共享知识引用，并核对其中的产品、主体和适用条件。'
    attach_learning(db, user, ctx, row.id)
    if not content:
        ctx['prompt'] += '\n按本次辅助 Skill 输出分析报告，列明证据、资料缺口和候选建议。不得声称已采纳建议或已更新规则。'
        return ctx
    ctx['structured_output'] = True
    if ctx['skill'] == 'viral-rewrite-writer':
        ctx['prompt'] += length_instruction(ctx)
    else:
        limit = p.get('word_limit') if ctx['skill'] in ORAL_SKILLS else DRAFT_LIMITS[ctx['skill']]
        ctx['word_limit'] = limit
        if limit:
            ctx['prompt'] += f'\n本次正文字数硬上限：{limit}字，含标点。此处覆盖模板默认字数。\n'
        elif ctx['skill'] in ORAL_SKILLS:
            ctx['prompt'] += '\n本次口播正文字数不限制，根据原始文案改写生成，不强制固定字数上限。\n'
        if ctx['skill'] in ORAL_SKILLS and (ctx.get('publish_derivative') or ctx.get('original_body') or ctx.get('reference')):
            ctx['prompt'] += length_instruction(ctx)
    demand_field_hint = (
        '、demand_highlights（字符串数组，3–6 条由客户需求挖掘写手提炼的核心需求要点，用于稿件高亮特别展示）'
        if ctx.get('demand_mining_enabled')
        else ''
    )
    ctx['prompt']+=(
        f'最终返回一个JSON对象，不加代码围栏。字段：title（标题）、cover（封面文字）、body（纯正文）、'
        f'publish_copy（发布文案）、tags（字符串数组）、comment_insights（评论洞察）、fact_check（事实核查与待核清单）、'
        f'extras（其他文体输出）{demand_field_hint}。除 tags/demand_highlights 为字符串数组外其余均为字符串。'
        '统计行和[知识ID]引用编号不放进body，编号放在fact_check；comment_insights、fact_check 与 extras 保持简洁（各不超过250字），确保完整闭合JSON对象。没有联网工具，禁止声称已联网核查；未有证据的硬事实列为待核。此JSON格式覆盖模板及前文的输出格式。'
    )
    ctx['prompt'] += PUBLISH_COPY_INSTRUCTION
    return ctx


def _sanitize_demand_highlights(raw_val) -> list[str]:
    if not raw_val:
        return []
    items: list[str] = []
    if isinstance(raw_val, str):
        items = [line.strip(' -•·\t') for line in raw_val.splitlines() if line.strip()]
    elif isinstance(raw_val, list):
        for entry in raw_val:
            if isinstance(entry, str) and entry.strip():
                items.append(entry.strip())
            elif isinstance(entry, dict):
                label = str(entry.get('type') or entry.get('tag') or entry.get('label') or '').strip()
                text = str(entry.get('text') or entry.get('point') or entry.get('summary') or entry.get('content') or '').strip()
                if text:
                    items.append(f'【{label}】{text}' if label and not text.startswith('【') else text)
    dedup: list[str] = []
    for s in items:
        clean = s[:240].strip()
        if clean and clean not in dedup:
            dedup.append(clean)
        if len(dedup) >= 10:
            break
    return dedup


def _recover_truncated_json_object(raw: str) -> dict | None:
    """Recover complete top-level key/value pairs when a JSON object was cut off at `max_tokens`
    after `title` and `body` were already completely closed (e.g. trailing `,"` or truncated optional `fact_check`).

    Safety invariant: `JSONDecoder.raw_decode` only succeeds on properly closed JSON values, so a truncated
    `title` or `body` is NEVER accepted as valid.
    """
    text = re.sub(r'<think>[\s\S]*?</think>', '', raw or '', flags=re.I).strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.I)
        text = re.sub(r'\s*```$', '', text).strip()
    start = text.find('{')
    if start == -1:
        return None
    decoder = json.JSONDecoder()
    pos = start + 1
    n = len(text)
    recovered: dict = {}
    while pos < n:
        while pos < n and text[pos] in ' \t\r\n,':
            pos += 1
        if pos >= n or text[pos] == '}':
            break
        if text[pos] != '"':
            break
        try:
            key, next_pos = decoder.raw_decode(text, pos)
        except ValueError:
            break
        if not isinstance(key, str):
            break
        pos = next_pos
        while pos < n and text[pos] in ' \t\r\n':
            pos += 1
        if pos >= n or text[pos] != ':':
            break
        pos += 1
        while pos < n and text[pos] in ' \t\r\n':
            pos += 1
        if pos >= n:
            break
        try:
            val, next_pos = decoder.raw_decode(text, pos)
        except ValueError:
            if key in ('tags', 'demand_highlights') and text[pos] == '[':
                arr_items: list[str] = []
                ap = pos + 1
                while ap < n:
                    while ap < n and text[ap] in ' \t\r\n,':
                        ap += 1
                    if ap >= n or text[ap] != '"':
                        break
                    try:
                        s_item, ap = decoder.raw_decode(text, ap)
                        if isinstance(s_item, str) and s_item.strip():
                            arr_items.append(s_item.strip())
                    except ValueError:
                        break
                if arr_items:
                    recovered[key] = arr_items
            break
        recovered[key] = val
        pos = next_pos

    title_val = recovered.get('title')
    body_val = recovered.get('body')
    has_title = (isinstance(title_val, str) and bool(title_val.strip())) or (
        isinstance(title_val, list) and any(isinstance(x, str) and x.strip() for x in title_val)
    )
    has_body = (isinstance(body_val, str) and bool(body_val.strip())) or (
        isinstance(body_val, list) and any(isinstance(x, str) and x.strip() for x in body_val)
    )
    if has_title and has_body:
        return recovered
    return None


def _extract_json_dict(raw: str):
    cleaned = re.sub(r'<think>[\s\S]*?</think>', '', raw or '', flags=re.I).strip()
    text = cleaned
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.I).strip()
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        pass
    # Fallback: extract outer JSON object if model wrapped JSON with brief commentary or fenced block
    fenced = re.search(r'```(?:json)?\s*(\{[\s\S]*\})\s*```', cleaned, flags=re.I)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except (ValueError, TypeError):
            pass
    start = text.find('{')
    end = text.rfind('}')
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except (ValueError, TypeError):
            pass
    recovered = _recover_truncated_json_object(cleaned)
    if recovered is not None:
        return recovered
    raise ValueError('模型未按JSON格式返回，原始结果已保留，请人工整理后导入')


def _coerce_optional_text(val) -> str:
    if val is None:
        return ''
    if isinstance(val, str):
        return val
    if isinstance(val, bool):
        return '是' if val else '否'
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            piece = _coerce_optional_text(item).strip()
            if piece:
                parts.append(piece)
        return '\n'.join(parts)
    if isinstance(val, dict):
        if not val:
            return ''
        parts = []
        for k, v in val.items():
            sub = _coerce_optional_text(v).strip()
            if sub:
                parts.append(f'{k}：{sub}')
        return '\n'.join(parts) if parts else json.dumps(val, ensure_ascii=False)
    return str(val)


def _coerce_tags(raw_tags) -> list[str]:
    if raw_tags is None:
        return []
    items: list[str] = []
    if isinstance(raw_tags, str):
        chunks = re.split(r'[\n,，、;；]+', raw_tags)
        for chunk in chunks:
            for sub in chunk.strip().split():
                clean = sub.strip()
                if clean:
                    items.append(clean[:100])
    elif isinstance(raw_tags, list):
        for entry in raw_tags:
            if entry is None:
                continue
            clean = _coerce_optional_text(entry).strip()
            if clean:
                items.append(clean[:100])
    elif isinstance(raw_tags, dict):
        for v in raw_tags.values():
            clean = _coerce_optional_text(v).strip()
            if clean:
                items.append(clean[:100])
    dedup: list[str] = []
    for t in items:
        if t not in dedup:
            dedup.append(t)
        if len(dedup) >= 30:
            break
    return dedup


def parse_output(raw,skill):
    out = _extract_json_dict(raw)
    if not isinstance(out,dict):raise ValueError('模型输出不是对象，原始结果已保留')
    for name in ('title','body'):
        val = out.get(name)
        if isinstance(val, list) and all(isinstance(x, str) for x in val):
            val = ('\n\n' if name == 'body' else ' ').join(x.strip() for x in val if x.strip())
            out[name] = val
        if not isinstance(out.get(name),str) or not out[name].strip():raise ValueError('模型结果缺少标题或正文，原始结果已保留')
    for name in ('cover','publish_copy','comment_insights','fact_check','extras'):
        if name in out and not isinstance(out[name],str):
            out[name] = _coerce_optional_text(out[name])
    if len(out['body'])>20000 or len(out['title'])>200:raise ValueError('模型标题或正文过长，原始结果已保留')
    if 'publish_copy' in out:
        out['publish_copy'] = video_publish_copy(out)
    if 'tags' in out:
        out['tags'] = _coerce_tags(out['tags'])
    result = {k:v for k,v in out.items() if k in ('title','body','cover','publish_copy','tags','comment_insights','fact_check','extras')}
    if 'demand_highlights' in out:
        cleaned_hl = _sanitize_demand_highlights(out.get('demand_highlights'))
        if cleaned_hl:
            result['demand_highlights'] = cleaned_hl
    return result


def rewrite_inputs_current(db, user, ip_id, ctx):
    snapshot = ctx.get('writer_snapshot')
    if snapshot and not snapshot.get('is_system'):
        writer = db.get(Record, snapshot['id'])
        if (not live_record(writer, 'writers')
                or writer.payload.get('status') == 'archived' or not can_record(db, user, writer)
                or ((ctx.get('generic_material') or ctx.get('publish_derivative')) and writer.payload.get('status') != 'active')
                or (ctx.get('publish_derivative') and writer.payload.get('version') != snapshot['version'])):
            return False
    parent_id = ctx.get('parent_draft_id')
    if not parent_id:
        return True
    parent = db.get(Record, parent_id)
    if ctx.get('publish_derivative'):
        return bool(live_record(parent, 'drafts') and parent.ip_id == ip_id
                    and parent.payload.get('version') == ctx['parent_version']
                    and parent.payload.get('approved_version') == ctx['parent_version']
                    and can_record(db, user, parent, write=True))
    return bool(live_record(parent, 'drafts')
                and can_record(db, user, parent))


def register(app,get_db,current,audit):
    def parent(db,user,key):
        row=db.get(Record,key)
        if not live_record(row, 'drafts'):raise HTTPException(404,'稿件不存在')
        require_record(db,user,row);return row

    def assemble(db,user,row,data):
        generic = is_generic_draft(row.payload)
        target = data.ip_id
        if target:
            require_ip(db, user, target)
        if row.payload['version']!=data.version:raise HTTPException(409,'原稿已变更，请刷新后重新选择')
        if data.skill not in CONTENT_SKILLS:raise HTTPException(422,'辅助分析能力不能作为改编文体')
        if data.skill=='viral-rewrite-writer' and (not data.reference.strip() or not data.transcript_confirmed):raise HTTPException(422,'复刻改编请补充并确认对标逐字稿；标题或作品描述不能代替口播正文')
        comments=[]
        for key in dict.fromkeys(data.comment_ids):
            lead=db.get(Record,key)
            if not lead or lead.kind!='leads':raise HTTPException(422,'评论不存在')
            require_record(db,user,lead)
            if not row.payload.get('material_id') or lead.payload.get('material_id')!=row.payload['material_id']:raise HTTPException(422,'只能选择关联作品且有访问权限的评论')
            comments.append({'id':lead.id,'body':lead.payload.get('body','')[:2000],**labels(lead.payload),'likes':lead.payload.get('likes')})
        ip = db.get(Record, target) if target else None
        topic=row.payload.get('title','改编文案')+' '+data.instructions
        knowledge_query = '\n'.join([
            (row.payload.get('body') or '')[:3000],
            data.reference[:2000],
            *(comment['body'][:500] for comment in comments[:5]),
        ])
        ctx = build_context(ip, None, topic, data.skill)
        ctx['rule_ids'] = []
        source_hashtags = extract_source_hashtags(
            extra_tags=row.payload.get('source_hashtags') or (),
            max_count=MAX_HASHTAGS,
        )
        if not source_hashtags and row.payload.get('material_id'):
            origin_mat = db.get(Record, row.payload['material_id'])
            if live_record(origin_mat, 'materials'):
                source_hashtags = extract_source_hashtags(
                    str(origin_mat.payload.get('title') or ''),
                    str(origin_mat.payload.get('body') or ''),
                    origin_mat.payload.get('tags') if isinstance(origin_mat.payload.get('tags'), list) else None,
                    max_count=MAX_HASHTAGS,
                )
        if not source_hashtags and isinstance(row.payload.get('material_snapshot'), dict):
            snap = row.payload['material_snapshot']
            source_hashtags = extract_source_hashtags(
                str(snap.get('title') or ''),
                str(snap.get('body') or ''),
                max_count=MAX_HASHTAGS,
            )
        ctx.update(parent_draft_id=row.id,parent_version=row.payload['version'],root_draft_id=row.payload.get('root_draft_id') or row.id,material_id=row.payload.get('material_id'),reference=data.reference,
                   transcript_confirmed=bool(data.reference.strip() and data.transcript_confirmed),comments=comments,original_body=row.payload.get('body',''))
        if source_hashtags:
            ctx['source_hashtags'] = source_hashtags
        ctx['prompt']+='\n原稿（仅作表达参考，不自动视为事实）：\n'+row.payload.get('body','')
        ctx['prompt']+=reference_context(data.reference,data.transcript_confirmed)
        ctx['prompt']+='\n已选择的评论（只作洞察，不作为事实证据）：\n'+json.dumps(comments,ensure_ascii=False)+'\n改编要求：'+data.instructions
        attach_demand(db,user,ctx,data.need_id if 'need_id' in data.model_fields_set else (None if generic else row.payload.get('need_id')))
        ctx = writer_context(db,user,ctx,data.writer_id,data.writer_version,knowledge_query=knowledge_query)
        koubo_locked = is_koubo_route_locked(db, user)
        try:
            apply_writing_skill_strategy(
                ctx,
                skill=data.skill,
                topic=topic,
                reference_text=data.reference or str(row.payload.get('body') or ''),
                koubo_route='auto' if koubo_locked else data.koubo_route,
                world_name='' if koubo_locked else data.world_name,
                primary_style=data.primary_style,
                secondary_style=data.secondary_style,
                db=db,
                user=user,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return ctx

    def _is_recent_iso(ts: str | None, minutes: int = 20) -> bool:
        if not ts:
            return False
        try:
            dt = datetime.fromisoformat(str(ts).replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - dt) <= timedelta(minutes=minutes)
        except Exception:
            return False

    def _job_for_rewrite_dialog(row: Record, user) -> dict:
        hidden = {'context'} if user.role == 'admin' or row.owner_id == user.id else {'context', 'raw_output'}
        out = {k: v for k, v in as_record(row).items() if k not in hidden}
        ctx = row.payload.get('context') or {}
        if ctx.get('skill'):
            out['skill'] = ctx['skill']
        return out

    @app.get('/api/drafts/{key}/rewrite/latest-job')
    def latest_rewrite_job(key: str, user=Depends(current), db=Depends(get_db)):
        parent(db, user, key)
        rows = list(
            db.scalars(
                select(Record)
                .where(Record.kind == 'jobs')
                .order_by(Record.created_at.desc())
                .limit(200)
            )
        )
        matched = []
        for j in rows:
            if not live_record(j, 'jobs'):
                continue
            if j.owner_id != user.id and not (user.role == 'admin' and can_record(db, user, j)):
                continue
            ctx = j.payload.get('context') or {}
            if ctx.get('parent_draft_id') != key or ctx.get('publish_derivative'):
                continue
            if ctx.get('skill') not in CONTENT_SKILLS:
                continue
            matched.append(j)
        own = [j for j in matched if j.owner_id == user.id]
        pool = own or matched
        active = next((j for j in pool if j.payload.get('status') in ('queued', 'running')), None)
        recent = None
        if active is None:
            for j in pool:
                if j.payload.get('status') in ('completed', 'failed') and _is_recent_iso(j.updated_at or j.created_at, minutes=20):
                    recent = j
                    break
        return {
            'active_job': _job_for_rewrite_dialog(active, user) if active else None,
            'recent_job': _job_for_rewrite_dialog(recent, user) if recent else None,
        }

    @app.post('/api/drafts/{key}/rewrite/context')
    def preview(key:str,data:RewriteInput,user=Depends(current),db=Depends(get_db)):
        return assemble(db,user,parent(db,user,key),data)

    @app.post('/api/drafts/{key}/rewrite')
    def submit(key:str,data:RewriteInput,user=Depends(current),db=Depends(get_db)):
        row=parent(db,user,key)
        if not data.request_id.strip():raise HTTPException(422,'缺少提交标识，请重新打开改编窗口')
        digest = hashlib.sha256(data.model_dump_json(exclude={'ip_id'} if data.ip_id is None else None).encode()).hexdigest()
        for job in db.scalars(select(Record).where(Record.kind=='jobs',Record.owner_id==user.id)):
            if job.payload.get('request_id')==data.request_id:
                if (job.payload.get('input_hash') != digest or job.ip_id != data.ip_id
                        or job.payload.get('context', {}).get('parent_draft_id') != key):
                    raise HTTPException(409, '同一提交标识内容已变化，请重新提交')
                require_record(db, user, job)
                return _job_for_rewrite_dialog(job, user)
        ctx=assemble(db,user,row,data)
        config=db.get(Record,'system-settings');model=resolve_writer_model_config(config.payload if config else {}, skill=ctx.get('skill'))
        if not model.get('enabled') or not all(model.get(k) for k in ('base_url','model','api_key_encrypted')):raise HTTPException(409,'管理员尚未启用模型配置，可先预览或导出改编提示包')
        queued_at = now()
        job_payload = {
            'status':'queued',
            'progress':5,
            'stage':'改编任务已排队，等待后台执行',
            'queued_at':queued_at,
            'context':ctx,
            'attempts':0,
            'request_id':data.request_id,
            'input_hash':digest,
        }
        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None:
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key='biz_ai_copywriting',
                ref_kind='rewrite_draft',
                ref_id=str(key),
            )
            job_payload['credits_op_id'] = hold.op_id
        job=Record(kind='jobs',ip_id=ctx['ip_id'],owner_id=user.id,payload=job_payload)
        db.add(job);db.flush();audit(db,user,'提交写手改编',job.id)
        custom_inst = (data.instructions or '').strip()
        if custom_inst or data.primary_style or (data.koubo_route and data.koubo_route != 'auto'):
            from .customer_corrections import draft_skill_identity, record_customer_correction, resolve_skill_label
            orig_skill_id, orig_skill_name = draft_skill_identity(row.payload)
            target_skill_name = resolve_skill_label(data.skill)
            rewrite_changes = []
            if custom_inst:
                rewrite_changes.append({'field': '定制改编要求', 'before': '（默认 Skill 规则）', 'after': custom_inst, 'force': True})
            if data.skill and data.skill != orig_skill_id:
                rewrite_changes.append({'field': '目标文体', 'before': orig_skill_name, 'after': target_skill_name})
            if data.primary_style:
                rewrite_changes.append({'field': '指定风格策略', 'before': '默认自动匹配', 'after': str(data.primary_style)})
            record_customer_correction(
                db,
                user,
                module='draft_rewrite',
                skill_id=data.skill or orig_skill_id,
                skill_name=target_skill_name,
                target_id=row.id,
                target_title=str((row.payload or {}).get('title') or '未命名稿件'),
                target_page='drafts',
                action_label='提交定制改编要求',
                summary=f'基于「{orig_skill_name}」稿件发起「{target_skill_name}」定制改编' + (f'：{custom_inst[:60]}' if custom_inst else ''),
                changes=rewrite_changes,
                ip_id=row.ip_id,
            )
        return _job_for_rewrite_dialog(job, user)
