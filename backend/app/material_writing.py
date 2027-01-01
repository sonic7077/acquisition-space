"""Preview and queue a selected default or personal writer against a material."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from .db import Record, as_record, live_record, now
from .security import require_ip, require_record, can_record
from .writing import ORAL_SKILLS, SKILLS, build_context, reference_context, relative_length_ranges, resolve_writer_model_config, review_word_limit
from .writer_profiles import get_writer, CONTENT_SKILLS
from .default_writers import PREFIX,builtin
from .rewrite import writer_context
from .demand_analysis import labels,attach_demand
from .career_growth import is_koubo_route_locked
from .integrations.transcript import manual_transcript_key, progress_view, supported_identity, transcript_key, video_identity
from .integrations.image_ocr import combined_material_reference, is_xhs_image_note
from .integrations.kepu_caption import MAX_HASHTAGS, extract_source_hashtags, reconcile_hashtags
from .integrations.writing_skills import apply_writing_skill_strategy

class MaterialInput(BaseModel):
    ip_id:str|None=None
    writer_id:str
    writer_version:int
    enhancement_version:int|None=None
    source_version:int|None=None
    reference:str=Field(default='',max_length=20000)
    transcript_confirmed:bool=False
    comment_ids:list[str]=Field(default_factory=list,max_length=50)
    evidence_ids:list[str]=Field(default_factory=list,max_length=30)
    need_id:str|None=None
    allow_any_lead:bool=False
    topic_title:str=Field(default='',max_length=200)
    instructions:str=Field(default='',max_length=2000)
    request_id:str=Field(default='',max_length=100)
    koubo_route:str|None=Field(default=None,max_length=20)
    world_name:str=Field(default='',max_length=40)
    primary_style:str|None=Field(default=None,max_length=40)
    secondary_style:str|None=Field(default=None,max_length=40)


class DirectDraftInput(BaseModel):
    title: str = Field(default='', max_length=2000)
    body: str = Field(default='', max_length=20000)
    cover: str = Field(default='', max_length=2000)
    publish_copy: str = Field(default='', max_length=5000)
    skill: str = 'original-video-writer'
    need_id: str | None = None
    allow_any_lead: bool = False


def _is_manual_material_payload(payload: dict) -> bool:
    if payload.get('is_manual') or payload.get('source_type') == 'manual':
        return True
    return (
        not payload.get('collected_at')
        and not payload.get('legacy_source')
        and not payload.get('platform_id')
        and not payload.get('author_id')
        and not payload.get('source_type')
    )


def _job_for_dialog(row: Record, user, *, hide_reference: bool = False) -> dict:
    hidden = {'context'} if user.role == 'admin' or row.owner_id == user.id else {'context', 'raw_output'}
    out = {k: v for k, v in as_record(row).items() if k not in hidden}
    ctx = row.payload.get('context') or {}
    if not hide_reference and isinstance(ctx.get('reference'), str) and ctx.get('reference'):
        out['reference_preview'] = ctx['reference']
    return out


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


def material_inputs_current(db,user,ctx):
    checks = [*[(c['id'],'leads') for c in ctx.get('comments',[])],*[(d['id'],'drafts') for d in ctx.get('evolution_evidence',[])]]
    if not ctx.get('publish_derivative'):
        checks.insert(0, (ctx.get('material_id'),'materials'))
    for key,kind in checks:
        if not key:continue
        row=db.get(Record,key)
        if not row or row.kind!=kind or not can_record(db,user,row):return False
        if kind=='leads' and row.payload.get('material_id')!=ctx.get('material_id'):return False
    return True


def register(app,get_db,current,audit):
    def assemble(db,user,key,data,source_kind='materials',*,allow_auto_transcript=True):
        generic = source_kind == 'materials' and data.ip_id is None
        if data.ip_id:
            require_ip(db,user,data.ip_id)
        mat=db.get(Record,key)
        if not live_record(mat, source_kind):raise HTTPException(404,'源记录不存在')
        require_record(db,user,mat)
        if generic and data.writer_id.startswith(PREFIX) and data.writer_id != PREFIX + 'ip-writer-skill-builder':
            raise HTTPException(422, '请选择初始化写手或已启用的自建写手')
        w=builtin(data.writer_id) if data.writer_id.startswith(PREFIX) else get_writer(db,user,data.writer_id).payload
        skill='viral-rewrite-writer' if generic else (w.get('skill') or 'viral-rewrite-writer')
        if source_kind=='drafts':
            if data.source_version!=mat.payload.get('version'):raise HTTPException(409,'稿件已变更，请刷新')
            if skill in CONTENT_SKILLS:raise HTTPException(422,'此入口只作辅助分析，内容改编请使用适配改写')
        material_id=key if source_kind=='materials' else mat.payload.get('material_id')
        effective_reference = data.reference
        xhs_image_ocr_pending = False
        mat_payload = mat.payload or {}
        mat_body_trimmed = str(mat_payload.get('body') or '').strip()
        ref_is_just_caption = (not effective_reference.strip()) or (
            bool(mat_body_trimmed) and effective_reference.strip() == mat_body_trimmed
        )
        if source_kind == 'materials' and ref_is_just_caption:
            identity = supported_identity(mat_payload)
            if not effective_reference.strip():
                t_row = db.get(Record, transcript_key(mat.id, identity)) if (identity and allow_auto_transcript) else None
                if t_row is None and allow_auto_transcript:
                    t_row = db.get(Record, manual_transcript_key(mat.id))
                if (
                    live_record(t_row, 'material_transcript')
                    and progress_view(t_row.payload)['status'] == 'completed'
                    and t_row.payload.get('text')
                ):
                    effective_reference = str(t_row.payload['text'])
            if not identity and is_xhs_image_note(mat_payload):
                combined_ref = combined_material_reference(mat_payload)
                if combined_ref:
                    effective_reference = combined_ref
                ocr_st = str(mat_payload.get('ocr_status') or '')
                ocr_already_done = (
                    (ocr_st == 'completed' and bool(str(mat_payload.get('ocr_text') or '').strip()))
                    or ocr_st == 'empty'
                )
                if not ocr_already_done:
                    xhs_image_ocr_pending = True
        if skill=='viral-rewrite-writer' and not generic and (not effective_reference.strip() or not data.transcript_confirmed):raise HTTPException(422,'复刻口播须补充并确认逐字稿，作品描述不能代替全文')
        if generic and (data.comment_ids or data.evidence_ids):
            raise HTTPException(422, '素材改写仅接受当前作品所选需求')
        comments=[]
        for ident in dict.fromkeys(data.comment_ids):
            r=db.get(Record,ident)
            if not r or r.kind!='leads':raise HTTPException(422,'评论不存在')
            require_record(db,user,r)
            if not material_id or r.payload.get('material_id')!=material_id:raise HTTPException(422,'只能选择同作品且有权限的评论')
            comments.append({'id':r.id,'body':r.payload.get('body','')[:2000],**labels(r.payload),'likes':r.payload.get('likes')})
        knowledge_query = '\n'.join([
            (mat.payload.get('body') or '')[:3000],
            effective_reference[:2000],
            *(comment['body'][:500] for comment in comments[:5]),
        ])
        topic = mat.payload.get('title', '素材任务')
        if not generic:
            topic = (topic + ' ' + data.instructions)[:2000]
        ip = db.get(Record, data.ip_id) if data.ip_id else None
        ctx = build_context(ip, None, topic, skill)
        if generic:
            ctx['generic_material'] = True
        ctx['rule_ids'] = []
        source={k:mat.payload.get(k) for k in ('title','body','source','author_id','author','platform')}
        source_hashtags: list[str] = []
        if source_kind == 'materials':
            source_hashtags = extract_source_hashtags(
                str(mat.payload.get('title') or ''),
                str(mat.payload.get('body') or ''),
                mat.payload.get('tags') if isinstance(mat.payload.get('tags'), list) else None,
                max_count=MAX_HASHTAGS,
            )
        elif mat.payload.get('source_hashtags'):
            source_hashtags = extract_source_hashtags(
                extra_tags=mat.payload.get('source_hashtags'),
                max_count=MAX_HASHTAGS,
            )
        ctx.update(material_id=material_id,author_id=mat.payload.get('author_id'),comments=comments,
                   reference=effective_reference,transcript_confirmed=bool(effective_reference.strip() and data.transcript_confirmed))
        if xhs_image_ocr_pending:
            ctx['xhs_image_ocr_pending'] = True
        if source_hashtags:
            ctx['source_hashtags'] = source_hashtags
        if source_kind=='materials':
            ctx['material_snapshot']=source
        else:
            ctx.update(parent_draft_id=key,parent_version=mat.payload['version'],analysis_draft_snapshot=source)
        evidence=[]
        for ident in dict.fromkeys(data.evidence_ids):
            d=db.get(Record,ident)
            if not d or d.kind!='drafts':raise HTTPException(422,'改稿证据不存在')
            require_record(db,user,d)
            before=next((h.get('body') for h in reversed(d.payload.get('history',[])) if h.get('body') and h['body']!=d.payload.get('body')),None)
            if not before:raise HTTPException(422,'须有真实改前改后正文')
            evidence.append({'id':d.id,'before':before[:5000],'after':d.payload.get('body','')[:5000],'root_id':d.payload.get('material_id') or d.payload.get('root_draft_id') or d.id})
        ctx['evolution_evidence']=evidence
        ctx['prompt']+='\n素材参考数据（作品描述不是已确认逐字稿；经历不自动当作本次写作事实）：\n'+json.dumps(source,ensure_ascii=False)
        if generic:
            ctx['prompt'] += '\n对标逐字稿（用于结构分析及相似度检查，事实另行核验）：\n' + effective_reference
        else:
            ctx['prompt']+=reference_context(effective_reference,data.transcript_confirmed)
        ctx['prompt']+='\n选择的原作品评论：\n'+json.dumps(comments,ensure_ascii=False)+'\n真实改稿对照证据：\n'+json.dumps(evidence,ensure_ascii=False)
        if skill=='writer-self-evolve' and len({d['root_id'] for d in evidence})<3:
            ctx['prompt']+='\n缺少3篇独立真实改稿证据，只能提候选建议，不得声称形成长期语感规律。'
        attach_demand(db,user,ctx,data.need_id,allow_any_lead=bool(data.allow_any_lead))
        if data.topic_title.strip():
            ctx['topic_title'] = data.topic_title.strip()
            ctx['prompt'] += (
                '\n本次二次改稿结合的客户评论选题方向（请把该选题疑问与原素材结构自然融合，作为核心切入点）：\n'
                + data.topic_title.strip()
            )
        ctx=writer_context(db,user,ctx,data.writer_id,data.writer_version,knowledge_query=knowledge_query,generic=generic)
        if source_kind == 'materials':
            recent_drafts = [
                d for d in db.scalars(select(Record).where(Record.kind == 'drafts').order_by(Record.created_at.desc()))
                if live_record(d, 'drafts') and can_record(db, user, d)
            ]
            same_mat_titles = []
            other_titles = []
            for d in recent_drafts:
                t = str(d.payload.get('title') or '').strip()
                if not t:
                    continue
                if d.payload.get('material_id') == material_id:
                    if t not in same_mat_titles:
                        same_mat_titles.append(t)
                elif t not in other_titles:
                    other_titles.append(t)
            avoid_titles = (same_mat_titles + other_titles)[:15]
            if avoid_titles:
                ctx['prompt'] += (
                    '\n【标题与表达差异化要求】以下为近期已生成过的历史标题，本次新稿标题必须另起切入角度，严禁与下列标题重复或仅替换一两个字：\n'
                    + json.dumps(avoid_titles, ensure_ascii=False)
                    + '\n请围绕本条素材独有的具体场景、人群、案例数字或关联客户问题拟定差异化标题（如疑问式、反差对比式、具体场景式或结论判断式），'
                    '且正文中不要每篇都机械复用相同的固定过渡句（如反复出现「这里记住一点」「先看……再看……」）。'
                )
        if source_kind == 'materials' and skill in ORAL_SKILLS:
            settings = db.get(Record, 'system-settings')
            rules_config = settings.payload.get('rules', {}) if settings else {}
            minimum = int(rules_config.get('overlap_min', 8))
            threshold = float(rules_config.get('overlap_max', .08))
            ctx['prompt'] += '\n选题口播审稿要求：标题最多16字。'
            if skill != 'viral-rewrite-writer':
                if ctx.get('word_limit'):
                    ctx['word_limit'] = review_word_limit(skill, ctx.get('word_limit'))
                    ctx['prompt'] += f'正文最多{ctx["word_limit"]}字。'
                elif ctx.get('writer_snapshot') and not ctx['writer_snapshot'].get('is_system'):
                    ctx['word_limit'] = None
                    ctx['prompt'] += '正文字数不限制，根据原始文案自然改写生成。'
                else:
                    ctx['word_limit'] = review_word_limit(skill, ctx.get('word_limit'))
                    ctx['prompt'] += f'正文最多{ctx["word_limit"]}字。'
            ctx['prompt'] += (
                '重写论述和表达，避免破折号、“评论区”字样和导流话术（打关键词、私信领、加微信等）。'
                '只有确有适用资料时，结尾自然说明资料价值，不编造赠品或领取渠道。'
                f'若提供了对标逐字稿，连续{minimum}字及以上相同的片段占正文比例须不超过{threshold:.2%}，'
                '沿用原段落的功能和信息顺序，用自己的措辞重讲，不能仅改标点。'
            )
        if data.enhancement_version is not None and ctx['writer_snapshot'].get('is_system') and ctx['writer_snapshot']['enhancement_version']!=data.enhancement_version:
            raise HTTPException(409,'写手增强规则已变更，请刷新后重新预览')
        koubo_locked = is_koubo_route_locked(db, user)
        try:
            apply_writing_skill_strategy(
                ctx,
                skill=skill,
                topic=f'{data.topic_title or ""} {topic}'.strip(),
                reference_text=effective_reference or str(mat.payload.get('body') or ''),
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

    @app.get('/api/drafts/{key}/analysis/latest-job')
    def draft_latest_job(key: str, user=Depends(current), db=Depends(get_db)):
        return latest_job_for_source(db, user, key, 'drafts')

    @app.post('/api/drafts/{key}/analysis/context')
    def draft_preview(key:str,data:MaterialInput,user=Depends(current),db=Depends(get_db)):
        return assemble(db,user,key,data,'drafts')

    @app.post('/api/drafts/{key}/analysis')
    def draft_submit(key:str,data:MaterialInput,user=Depends(current),db=Depends(get_db)):
        return queue_job(db,user,key,data,'drafts')

    @app.get('/api/materials/writing/active-jobs')
    def active_material_writing_jobs(user=Depends(current), db=Depends(get_db)):
        rows = list(
            db.scalars(
                select(Record)
                .where(Record.kind == 'jobs')
                .order_by(Record.created_at.desc())
                .limit(250)
            )
        )
        by_mat: dict[str, list[Record]] = {}
        for j in rows:
            if not live_record(j, 'jobs'):
                continue
            if j.owner_id != user.id and not (user.role == 'admin' and can_record(db, user, j)):
                continue
            ctx = j.payload.get('context') or {}
            mat_id = ctx.get('material_id')
            if not mat_id or ctx.get('parent_draft_id'):
                continue
            by_mat.setdefault(str(mat_id), []).append(j)
        result: dict[str, dict] = {}
        for mat_id, matched in by_mat.items():
            own = [j for j in matched if j.owner_id == user.id]
            pool = own or matched
            active = next((j for j in pool if j.payload.get('status') in ('queued', 'running')), None)
            recent = None
            if active is None:
                for j in pool:
                    if j.payload.get('status') in ('completed', 'failed') and _is_recent_iso(j.updated_at or j.created_at, minutes=20):
                        recent = j
                        break
            if active is not None or recent is not None:
                result[mat_id] = {
                    'active_job': _job_for_dialog(active, user) if active else None,
                    'recent_job': _job_for_dialog(recent, user) if recent else None,
                }
        return {'jobs_by_material': result}

    @app.get('/api/materials/{key}/writing/latest-job')
    def material_latest_job(key: str, user=Depends(current), db=Depends(get_db)):
        return latest_job_for_source(db, user, key, 'materials')

    @app.post('/api/materials/{key}/direct-draft')
    def material_direct_draft(key: str, data: DirectDraftInput, user=Depends(current), db=Depends(get_db)):
        mat = db.get(Record, key)
        if not live_record(mat, 'materials'):
            raise HTTPException(404, '源素材不存在')
        require_record(db, user, mat)
        if data.skill not in SKILLS:
            raise HTTPException(422, '未知写手能力')
        title = (data.title or mat.payload.get('title') or '').strip()
        body = (data.body or mat.payload.get('body') or '').strip()
        if not title:
            raise HTTPException(422, '请填写稿件标题')
        if not body:
            raise HTTPException(422, '请填写稿件正文后再直接保存为稿件')
        mat_tags = extract_source_hashtags(
            str(mat.payload.get('title') or ''),
            str(mat.payload.get('body') or ''),
            mat.payload.get('tags') if isinstance(mat.payload.get('tags'), list) else None,
            max_count=MAX_HASHTAGS,
        )
        direct_pub_copy, direct_tags = reconcile_hashtags(
            (data.publish_copy or '').strip(),
            None,
            source_hashtags=mat_tags,
            max_count=MAX_HASHTAGS,
        ) if (mat_tags or (data.publish_copy or '').strip()) else ('', [])
        payload: dict = {
            'title': title,
            'body': body,
            'cover': (data.cover or '').strip(),
            'publish_copy': direct_pub_copy,
            'tags': direct_tags,
            'source_hashtags': mat_tags,
            'skill': data.skill,
            'material_id': key,
            'version': 1,
            'approved_version': None,
            'status': 'pending',
            'fact_status': 'none',
            'history': [],
            'source_ids': [],
            'direct_from_manual_material': True,
        }
        if data.need_id:
            tmp_ctx: dict = {'prompt': '', 'ip_id': mat.ip_id, 'skill': data.skill}
            attach_demand(db, user, tmp_ctx, data.need_id, allow_any_lead=bool(data.allow_any_lead))
            if tmp_ctx.get('need_id'):
                payload['need_id'] = tmp_ctx['need_id']
            if tmp_ctx.get('demand_snapshot'):
                payload['demand_snapshot'] = tmp_ctx['demand_snapshot']
        row = Record(kind='drafts', ip_id=mat.ip_id, owner_id=user.id, payload=payload)
        db.add(row)
        db.flush()
        if can_record(db, user, mat):
            mat.payload = {**mat.payload, 'status': 'adopted'}
            mat.updated_at = now()
        audit(db, user, '手工素材直接转为稿件', row.id)
        return {'id': row.id, 'title': title, 'skill': data.skill, 'status': 'pending', 'material_id': key}

    def latest_job_for_source(db, user, key: str, source_kind: str):
        mat = db.get(Record, key)
        if not live_record(mat, source_kind):
            raise HTTPException(404, '源记录不存在')
        require_record(db, user, mat)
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
            if source_kind == 'materials':
                if ctx.get('material_id') != key or ctx.get('parent_draft_id'):
                    continue
            else:
                if ctx.get('parent_draft_id') != key:
                    continue
            matched.append(j)
        # Prioritize current user's own jobs if admin views a material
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
            'active_job': _job_for_dialog(active, user) if active else None,
            'recent_job': _job_for_dialog(recent, user) if recent else None,
        }

    @app.post('/api/materials/{key}/writing/context')
    def preview(key:str,data:MaterialInput,user=Depends(current),db=Depends(get_db)):
        return assemble(db,user,key,data)

    @app.post('/api/materials/{key}/writing')
    def submit(key:str,data:MaterialInput,user=Depends(current),db=Depends(get_db)):
        return queue_job(db,user,key,data,'materials')

    def queue_job(db,user,key,data,source_kind):
        if not data.request_id.strip():raise HTTPException(422,'缺少提交标识')
        digest=hashlib.sha256((source_kind+key+data.model_dump_json()).encode()).hexdigest()
        for j in db.scalars(select(Record).where(Record.kind=='jobs',Record.owner_id==user.id)):
            if j.payload.get('request_id')==data.request_id:
                if j.payload.get('input_hash')!=digest:raise HTTPException(409,'同一提交标识内容已变化，请重新提交')
                require_record(db,user,j)
                return {'id':j.id,'status':j.payload['status']}
        ctx=assemble(db,user,key,data,source_kind)
        if source_kind == 'materials' and not ctx.get('generic_material') and ctx['skill'] in ORAL_SKILLS and not ctx['transcript_confirmed']:
            material = db.get(Record,key)
            if data.reference.strip() or video_identity(material.payload):
                raise HTTPException(422, '请先填写并确认对标逐字稿，再提交口播改写')
        settings=db.get(Record,'system-settings');model=resolve_writer_model_config(settings.payload if settings else {}, skill=ctx.get('skill'))
        if not model.get('enabled') or not all(model.get(k) for k in ('base_url','model','api_key_encrypted')):raise HTTPException(409,'管理员尚未启用模型，可先预览或导出提示包')
        job_payload={'status':'queued','context':ctx,'attempts':0,'request_id':data.request_id,'input_hash':digest}
        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None:
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key='biz_ai_copywriting',
                ref_kind=source_kind,
                ref_id=str(key),
            )
            job_payload['credits_op_id'] = hold.op_id
        j=Record(kind='jobs',ip_id=data.ip_id,owner_id=user.id,payload=job_payload)
        db.add(j);db.flush();audit(db,user,'素材调用写手',j.id)
        return {'id':j.id,'status':'queued'}
