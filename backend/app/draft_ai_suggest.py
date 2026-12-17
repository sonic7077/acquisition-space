"""AI-assisted revision suggestions based on draft review checks."""
from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from .writing import PUBLISH_COPY_LIMIT, SKILLS, clean_format_markers

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r'^```(?:json)?\s*|\s*```$', re.IGNORECASE)


class DraftAiSuggestInput(BaseModel):
    draft_id: str | None = None
    version: int | None = None
    ip_id: str | None = None
    skill: str = 'original-video-writer'
    title: str = Field(default='', max_length=2000)
    cover: str = Field(default='', max_length=2000)
    body: str = Field(default='', max_length=20000)
    publish_copy: str = Field(default='', max_length=5000)
    reference: str = Field(default='', max_length=20000)


def _describe_check_issue(item: dict[str, Any]) -> str:
    cid = item.get('id', '')
    level = '【需修正】' if item.get('blocking') else '【建议优化】'
    parts = [f"{level}{item.get('name', cid)}"]
    if item.get('count') is not None and item.get('limit') is not None:
        parts.append(f"当前 {item['count']} 字，上限 {item['limit']} 字")
    if item.get('phrases'):
        parts.append('命中导流话术：' + '、'.join(item['phrases']))
    if item.get('matches'):
        words = []
        for m in item['matches']:
            rep = f"（建议替换为「{m['replacement']}」）" if m.get('replacement') else ''
            words.append(f"{m.get('word', '')}{rep}")
        parts.append('命中敏感词：' + '、'.join(words))
    if item.get('format_hits'):
        parts.append(f"发现 {item.get('hit_count', len(item['format_hits']))} 处 Markdown 排版标记，须全部去除为纯文本")
    if item.get('style_hits'):
        samples = [f"「{h.get('matched', '')}」({h.get('suggestion', '')})" for h in item['style_hits'][:8]]
        parts.append('命中模板腔/AI味表达：' + '；'.join(samples))
    if item.get('issues'):
        samples = [
            f"[{h.get('type', '')}] {h.get('matched', '')}（{h.get('suggestion', '')}）"
            for h in item['issues'][:8]
        ]
        parts.append('复审问题明细：' + '；'.join(samples))
    if cid == 'overlap' and item.get('state') == 'compared':
        ratio = item.get('ratio') or 0
        threshold = item.get('threshold') or 0.08
        parts.append(f"与对标逐字稿重合度 {ratio:.1%} 超过上限 {threshold:.1%}")
        frags = []
        for sent in (item.get('matched_sentences') or [])[:6]:
            for f in sent.get('fragments') or []:
                if f.get('text'):
                    frags.append(f['text'])
        if frags:
            parts.append('须彻底改写以下重合片段：' + ' / '.join(frags[:10]))
    if cid == 'reference_title':
        parts.append('标题与对标作品重复，请改用新的切入角度')
    if cid == 'reference_opening':
        parts.append('正文首句与对标逐字稿相同，请重写开场句')
    if cid == 'dash':
        parts.append('正文中不要出现破折号（— / --），改用逗号、句号或冒号')
    if cid == 'comments_phrase':
        parts.append('正文中不要出现「评论区」字样')
    if cid == 'resource_hook':
        parts.append('如适合，可在结尾自然说明可整理的实用资料价值（不编造赠品或导流）')
    return '；'.join(parts)


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    text = _FENCE_RE.sub('', text).strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = text.find('{')
    end = text.rfind('}')
    if start >= 0 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    raise HTTPException(502, 'AI 返回的修改建议格式解析失败，请稍后重试')


def _call_llm(
    app,
    model_cfg: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
) -> str:
    api_key = app.state.secrets.decrypt(model_cfg['api_key_encrypted'])
    endpoint = str(model_cfg['base_url']).rstrip('/') + '/chat/completions'
    model_name = str(model_cfg.get('model') or '')
    body: dict[str, Any] = {
        'model': model_name,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_prompt},
        ],
        'max_tokens': 4000,
    }
    if urlsplit(endpoint).hostname == 'api.apikey.fan':
        body['response_format'] = {'type': 'json_object'}
    transport = getattr(app.state, 'ai_suggest_transport', None)
    client_kwargs: dict[str, Any] = {
        'timeout': httpx.Timeout(90, connect=15),
        'follow_redirects': False,
        'trust_env': False,
    }
    if transport is not None:
        client_kwargs['transport'] = transport
    from .credits import post_chat_completions
    try:
        with httpx.Client(**client_kwargs) as client:
            resp = post_chat_completions(
                app,
                base_url=str(model_cfg['base_url']),
                api_key=api_key,
                model=model_name,
                payload=body,
                client=client,
                action_key='biz_ai_review_fix',
            )
            resp.raise_for_status()
            payload = resp.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f'AI 模型服务返回 HTTP {exc.response.status_code}，请稍后重试') from None
    except httpx.TimeoutException:
        raise HTTPException(504, '生成 AI 修改建议超时，请稍后重试') from None
    except httpx.HTTPError:
        raise HTTPException(502, '无法连接 AI 模型服务，请稍后重试') from None
    except Exception as exc:
        logger.warning('AI draft suggestion failed (%s)', type(exc).__name__)
        raise HTTPException(502, 'AI 修改建议生成失败，请稍后重试') from None

    choices = payload.get('choices') if isinstance(payload, dict) else None
    if not choices or not isinstance(choices, list):
        raise HTTPException(502, 'AI 模型未返回有效建议内容，请稍后重试')
    message = choices[0].get('message') or {}
    content = message.get('content')
    if isinstance(content, list):
        content = ''.join(part.get('text', '') for part in content if isinstance(part, dict))
    if not isinstance(content, str) or not content.strip():
        raise HTTPException(502, 'AI 模型返回内容为空，请稍后重试')
    return content


def suggest_draft_fixes(
    app,
    Session,
    authenticated_user,
    row_for,
    setting_data,
    can_review_transcript,
    review_checks,
    request,
    data: DraftAiSuggestInput,
) -> dict[str, Any]:
    # Step 1: Load draft, model settings, and compute current rule checks in a short DB session
    with Session() as db:
        user = authenticated_user(request, db)
        if data.draft_id:
            row = row_for(db, user, data.draft_id, 'drafts')
            base_payload = dict(row.payload)
        else:
            base_payload = {'skill': data.skill, 'fact_status': 'pending'}
        skill = data.skill or base_payload.get('skill') or 'original-video-writer'
        if skill not in SKILLS:
            raise HTTPException(422, '未知写手能力')
        merged = {
            **base_payload,
            'skill': skill,
            'title': data.title,
            'cover': data.cover,
            'body': data.body,
            'publish_copy': data.publish_copy,
        }
        if skill != base_payload.get('skill'):
            merged.pop('word_limit', None)
        restricted = not can_review_transcript(db, user, base_payload)
        if not restricted and 'reference' in data.model_fields_set:
            merged['reference'] = data.reference
            merged['transcript_confirmed'] = bool(data.reference.strip())

        settings = setting_data(db)
        model_cfg = settings.get('model', {})
        if (
            not model_cfg.get('enabled')
            or not model_cfg.get('base_url')
            or not model_cfg.get('model')
            or not model_cfg.get('api_key_encrypted')
        ):
            raise HTTPException(409, '管理员尚未启用 AI 模型配置，暂无法生成 AI 修改建议')

        rules_cfg = settings.get('rules', {})
        before_checks = review_checks(db, merged, rules_cfg, restricted)

    if not merged.get('title', '').strip() and not merged.get('body', '').strip():
        raise HTTPException(422, '请先填写标题或正文内容，再获取 AI 修改建议')

    failed_checks = [c for c in before_checks if not c.get('passed') and c.get('id') != 'analysis']
    issue_lines = [_describe_check_issue(c) for c in failed_checks]
    skill_label = SKILLS[skill][0]
    title_max = 30 if skill in ('gzh-writer', 'tietu-writer') else 16

    system_prompt = (
        '你是资深中文短视频与新媒体文案审校编辑。你的任务是根据规则体检结果对给定稿件做精准改稿。'
        '严禁编造任何未出现在原稿中的事实、案例、数字、条款或承诺；必须保留原稿核心观点与真实信息。'
        '所有字段必须为纯文本（严禁使用 Markdown 井号标题、加粗星号、代码围栏等排版符号）。'
        '当前环境没有任何外部工具，请直接输出合法的纯 JSON 对象，不要包含额外解释或代码块围栏。'
    )
    issues_section = (
        '\n'.join(f'{i + 1}. {line}' for i, line in enumerate(issue_lines))
        if issue_lines
        else '当前规则体检项已全部通过。请在不改变原事实和字数要求的前提下，对语言流畅度、口语自然度和标题吸引力给出温和优化建议。'
    )
    user_prompt = (
        f'【稿件文体】{skill_label}（标题上限 {title_max} 字，简述上限 {PUBLISH_COPY_LIMIT} 字）\n\n'
        f'【规则体检需处理项】\n{issues_section}\n\n'
        f'【当前稿件内容】\n'
        f'标题：{merged.get("title", "")}\n'
        f'封面字：{merged.get("cover", "")}\n'
        f'正文：\n{merged.get("body", "")}\n\n'
        f'简述：\n{merged.get("publish_copy", "")}\n\n'
        '请严格按以下 JSON 结构返回修改后的完整稿件：\n'
        '{\n'
        '  "summary": "用1-3句话概括本次修改了哪些规则问题",\n'
        '  "changes": ["具体修改点1", "具体修改点2"],\n'
        '  "title": "修改后的标题（纯文本，不超过上限字数）",\n'
        '  "cover": "修改后的封面字（纯文本，若无需修改可保持原样）",\n'
        '  "body": "修改后的完整正文（纯文本，满足所有字数与合规要求）",\n'
        '  "publish_copy": "修改后的简述（纯文本，不超过500字，若原稿未填写可按正文简明概括或留空）"\n'
        '}'
    )

    # Step 2: Reserve credits and call LLM outside any DB transaction
    credits_svc = getattr(app.state, 'credits', None)
    if credits_svc is not None:
        with credits_svc.billed_op(
            user_id=user.id,
            user_role=user.role,
            team_id=user.team_id,
            action_key='biz_ai_review_fix',
            ref_kind='draft',
            ref_id=str(data.draft_id or 'new'),
        ):
            raw = _call_llm(app, model_cfg, system_prompt, user_prompt)
            parsed = _extract_json_object(raw)
    else:
        raw = _call_llm(app, model_cfg, system_prompt, user_prompt)
        parsed = _extract_json_object(raw)

    def _clean_field(field_name: str, fallback: str) -> str:
        val = parsed.get(field_name)
        if not isinstance(val, str):
            val = fallback
        cleaned, _, _ = clean_format_markers(val)
        return cleaned.strip()

    suggestion = {
        'title': _clean_field('title', merged.get('title', ''))[:2000],
        'cover': _clean_field('cover', merged.get('cover', ''))[:2000],
        'body': _clean_field('body', merged.get('body', ''))[:20000],
        'publish_copy': _clean_field('publish_copy', merged.get('publish_copy', ''))[:PUBLISH_COPY_LIMIT],
    }
    summary = str(parsed.get('summary') or '').strip() or '已根据规则体检结果生成改稿建议，请核对后决定是否应用。'
    raw_changes = parsed.get('changes')
    changes = [str(x).strip() for x in raw_changes if str(x).strip()][:8] if isinstance(raw_changes, list) else []

    # Step 3: Re-run checks on the suggested fields in a fresh short DB session
    suggested_payload = {**merged, **suggestion}
    with Session() as db:
        after_checks = review_checks(db, suggested_payload, setting_data(db).get('rules', {}), restricted)

    after_failed = [c for c in after_checks if not c.get('passed') and c.get('id') != 'analysis']
    return {
        'summary': summary,
        'changes': changes,
        'suggestion': suggestion,
        'issue_count_before': len(failed_checks),
        'issue_count_after': len(after_failed),
        'blocking_before': sum(1 for c in failed_checks if c.get('blocking')),
        'blocking_after': sum(1 for c in after_failed if c.get('blocking')),
        'after_checks': after_checks,
    }
