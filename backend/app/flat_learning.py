"""Per-requester learning. Attached job versions are the reversible source of truth."""
from .db import Record
from sqlalchemy import select

TAGS = ('并发与因果', '对照', '计算条件', '连续动作')
STAGES = ('object_scene', 'process_map', 'service_window', 'night_desk', 'money_table', 'notice_board', 'lecture_hall')


def tags_for(rules):
    return [tag for tag in TAGS if any(rule.startswith(tag + '：') for rule in rules)] or ['通用']


def lesson_from_plan(plan):
    from scripts.flat_runtime import require_flat_plan
    require_flat_plan(plan, plan['duration'])
    stages, tracks, components = [], [], []
    for shot in plan['shots']:
        stage = shot['stage']
        if stage in STAGES and len(stages) < 12:
            stages.append(stage)
        if stage == 'object_scene':
            for item in shot['props']['items']:
                if item.get('parts') and len(components) < 3:
                    from scripts.flat_runtime import check_component
                    component = check_component(item)
                    if component not in components and sum(len(d) for _,d in component['layers']) <= 1200:
                        components.append(component)
                if 'track' in item and item['track'] not in tracks and len(tracks) < 6:
                    tracks.append(item['track'])
    return {'schema': 1, 'tags': tags_for(plan.get('direction_rules', [])),
            'stages': stages, 'tracks': tracks, 'components':components}


def recall(db, requester, draft_id, rules):
    from scripts.flat_runtime import check_motion_track
    if not requester or not draft_id:
        return []
    tags = tags_for(rules)
    p = Record.payload
    rows = db.scalars(select(Record).where(
        Record.kind == 'pixel_media_jobs', p['status'].as_string() == 'attached',
        p['scheme'].as_string() == 'flat', p['requested_by'].as_string() == requester,
        p['draft_id'].as_string() != draft_id, p['deleted_at'].as_string().is_(None),
        p['flat_lesson']['schema'].as_integer() == 1,
    ).order_by(Record.created_at.desc(), Record.id.desc()).limit(80))
    examples, used = [], set()
    for row in rows:
        data = row.payload
        lesson = data['flat_lesson']
        if data.get('learning_disabled') or data['draft_id'] in used:
            continue
        overlap = [tag for tag in tags if tag in lesson['tags']]
        if not overlap:
            continue
        try:
            tracks = [check_motion_track(t) for t in lesson['tracks'][:6]]
        except (ValueError, TypeError, KeyError):
            continue
        stages = [s for s in lesson['stages'][:12] if s in STAGES]
        if not stages:
            continue
        from scripts.flat_runtime import check_component
        from copy import deepcopy
        components = []
        for entry in (lesson.get('components') or [])[:3]:
            try:
                if isinstance(entry, dict):
                    components.append(check_component(deepcopy(entry)))
            except (ValueError, TypeError):
                continue
        examples.append({'tags': overlap, 'stages': stages, 'tracks': tracks, 'components':components})
        used.add(data['draft_id'])
        if len(examples) == 3:
            break
    return examples
