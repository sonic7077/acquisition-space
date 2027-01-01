"""Per-requester cross-video component & motion learning for Pixel (Jaycen) and Lanshu storyboards.

Mirrors `flat_learning.py`: attached (user-approved) jobs persist their best validated custom
`object_scene` vector components and motion tracks into `storyboard_lesson`, and future videos
for the same requester recall matching components so the AI Director learns & evolves per user.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import select

from .db import Record
from .flat_learning import tags_for


def extract_storyboard_lesson(storyboard: dict[str, Any], scheme: str) -> dict[str, Any] | None:
    """Extract reusable custom drawn objects & motion tracks from a validated pixel/lanshu storyboard."""
    if not isinstance(storyboard, dict) or scheme not in ('pixel', 'lanshu'):
        return None
    beats = storyboard.get('beats')
    if not isinstance(beats, list) or not beats:
        return None

    from scripts.flat_runtime import check_component, check_motion_track

    layouts: list[str] = []
    tracks: list[list[list[int]]] = []
    components: list[dict[str, Any]] = []
    for beat in beats:
        if not isinstance(beat, dict):
            continue
        ly = str(beat.get('layout') or '').strip()
        if ly and len(layouts) < 16:
            layouts.append(ly)
        if ly != 'object_scene' or not isinstance(beat.get('objects'), list):
            continue
        for obj in beat['objects']:
            if not isinstance(obj, dict):
                continue
            if len(components) < 4:
                try:
                    comp = check_component(deepcopy(obj))
                    if comp not in components and sum(len(d) for _, d in comp['layers']) <= 1200:
                        components.append(comp)
                except (ValueError, TypeError, KeyError):
                    pass
            if 'track' in obj and len(tracks) < 6:
                try:
                    tr = check_motion_track(deepcopy(obj['track']))
                    if tr not in tracks:
                        tracks.append(tr)
                except (ValueError, TypeError, KeyError):
                    pass
    if not components and not tracks and not layouts:
        return None
    return {
        'schema': 1,
        'scheme': scheme,
        'tags': tags_for(storyboard.get('direction_rules') or []),
        'layouts': layouts,
        'tracks': tracks,
        'components': components,
    }


def recall_storyboard_lessons(
    db,
    requester: str | None,
    draft_id: str | None,
    scheme: str,
    rules: list[str],
) -> list[dict[str, Any]]:
    """Recall up to 3 relevant attached lessons for the same requester & scheme (excluding current draft)."""
    if not requester or not draft_id or scheme not in ('pixel', 'lanshu'):
        return []
    from scripts.flat_runtime import check_component, check_motion_track

    tags = tags_for(rules)
    p = Record.payload
    rows = db.scalars(
        select(Record)
        .where(
            Record.kind == 'pixel_media_jobs',
            p['status'].as_string() == 'attached',
            p['scheme'].as_string() == scheme,
            p['requested_by'].as_string() == requester,
            p['draft_id'].as_string() != draft_id,
            p['deleted_at'].as_string().is_(None),
            p['storyboard_lesson']['schema'].as_integer() == 1,
        )
        .order_by(Record.created_at.desc(), Record.id.desc())
        .limit(80)
    )
    examples: list[dict[str, Any]] = []
    used_drafts: set[str] = set()
    for row in rows:
        data = row.payload or {}
        lesson = data.get('storyboard_lesson')
        if not isinstance(lesson, dict) or data.get('learning_disabled') or data.get('draft_id') in used_drafts:
            continue
        lesson_tags = lesson.get('tags') or ['通用']
        overlap = [tag for tag in tags if tag in lesson_tags]
        if not overlap:
            continue
        tracks: list[list[list[int]]] = []
        for tr in (lesson.get('tracks') or [])[:6]:
            try:
                tracks.append(check_motion_track(deepcopy(tr)))
            except (ValueError, TypeError, KeyError):
                continue
        components: list[dict[str, Any]] = []
        for comp in (lesson.get('components') or [])[:4]:
            try:
                if isinstance(comp, dict):
                    components.append(check_component(deepcopy(comp)))
            except (ValueError, TypeError, KeyError):
                continue
        layouts = [str(ly) for ly in (lesson.get('layouts') or [])[:16] if ly]
        if not components and not tracks and not layouts:
            continue
        examples.append({
            'tags': overlap,
            'layouts': layouts,
            'tracks': tracks,
            'components': components,
        })
        used_drafts.add(str(data.get('draft_id') or ''))
        if len(examples) >= 3:
            break
    return examples


def count_reused_in_storyboard(
    storyboard: dict[str, Any],
    library_tracks: list[list[list[int]]],
    library_components: list[dict[str, Any]],
) -> int:
    """Count how many recalled motion tracks or custom object components were reused in the directed storyboard."""
    reused = 0
    for beat in (storyboard.get('beats') or []):
        if not isinstance(beat, dict) or beat.get('layout') != 'object_scene':
            continue
        for obj in (beat.get('objects') or []):
            if not isinstance(obj, dict):
                continue
            if obj.get('track') in library_tracks:
                reused += 1
            comp_sig = {k: obj[k] for k in ('layers', 'parts') if k in obj}
            if comp_sig and comp_sig in library_components:
                reused += 1
    return reused
