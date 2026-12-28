"""Read only the media addresses returned by the current TikHub request."""
from collections.abc import Iterator
from itertools import zip_longest

from fastapi import HTTPException
import httpx

from . import tikhub
from .common import IntegrationError


def object_value(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def url_values(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        yield from (url for url in value if isinstance(url, str))


def douyin_detail(data: dict) -> dict:
    return object_value(data.get('aweme_detail')) or object_value(data.get('aweme_info'))


def reject_filtered_douyin(data: dict) -> None:
    if not douyin_detail(data) and data.get('filter_detail'):
        raise HTTPException(422, '原视频不可公开访问，请手工补充逐字稿')


def douyin_body_after_error(response: httpx.Response) -> dict:
    # TikHub documents that filtered works can arrive in a successful HTTP
    # response with a nonzero upstream status and a filter_detail.
    if response.status_code != 200 or len(response.content) > 12_000_000:
        return {}
    try:
        payload = object_value(response.json())
    except ValueError:
        return {}
    return object_value(payload.get('data')) if payload.get('code', 200) == 200 else {}


def douyin_urls(data: dict) -> Iterator[str]:
    reject_filtered_douyin(data)
    detail = douyin_detail(data)
    status = object_value(detail.get('status'))
    if status.get('is_private') or status.get('is_delete'):
        raise HTTPException(422, '原视频不可公开访问，请手工补充逐字稿')
    video = object_value(detail.get('video'))

    def playback_urls(entry: dict) -> Iterator[str]:
        for key in ('play_addr_lowbr', 'play_addr_h264', 'play_addr', 'play_addr_265', 'download_addr'):
            yield from url_values(object_value(entry.get(key)).get('url_list'))

    def audio_track_urls(entry: dict) -> Iterator[str]:
        meta = object_value(entry.get('audio_meta'))
        raw_list = meta.get('url_list')
        if isinstance(raw_list, dict):
            for key in ('main_url', 'backup_url', 'fallback_url'):
                yield from url_values(raw_list.get(key))
        else:
            yield from url_values(raw_list)
        yield from playback_urls(entry)

    def known_int(value: object, max_len: int = 12) -> int:
        raw = str(value or '')
        return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= max_len and int(raw) > 0 else 0

    def is_dash_video_only(entry: dict) -> bool:
        # Douyin DASH entries inside video.bit_rate are video-only fragmented tracks (zero audio stream);
        # their companion audio stream lives separately in video.bit_rate_audio.
        if str(entry.get('format') or '').strip().lower() == 'dash':
            return True
        extra = str(entry.get('video_extra') or '').lower()
        return '"format":"dash"' in extra or '"format": "dash"' in extra

    def known_bitrate(entry: dict) -> int:
        return known_int(entry.get('bit_rate'), 10)

    def known_data_size(entry: dict) -> int:
        for key in ('play_addr_lowbr', 'play_addr_h264', 'play_addr', 'play_addr_265'):
            size = known_int(object_value(entry.get(key)).get('data_size'), 12)
            if size > 0:
                return size
        return 0

    def stream_rank(entry: dict) -> tuple[int, int]:
        size = known_data_size(entry)
        rate = known_bitrate(entry)
        return (size if size > 0 else 10**12, rate if rate > 0 else 10**12)

    # Prefer pure audio tracks (video.bit_rate_audio) first: ~6–15 MB even for 8–20 min videos,
    # avoiding 120MB+ HD downloads and video-only DASH streams altogether.
    raw_audio = video.get('bit_rate_audio')
    audio_entries = [object_value(entry) for entry in raw_audio] if isinstance(raw_audio, list) else []
    ranked_audio = sorted(
        audio_entries,
        key=lambda e: (
            known_int(object_value(e.get('audio_meta')).get('size'), 12) or 10**12,
            known_int(object_value(e.get('audio_meta')).get('bitrate'), 10) or 10**12,
        ),
    )
    primary_audio_idx = -1
    for idx, entry in enumerate(ranked_audio):
        urls = list(audio_track_urls(entry))
        if urls:
            primary_audio_idx = idx
            yield from urls
            break

    bitrates = video.get('bit_rate')
    all_variants = [object_value(entry) for entry in bitrates] if isinstance(bitrates, list) else []
    muxed_variants = [entry for entry in all_variants if not is_dash_video_only(entry)]
    ranked_variants = sorted(
        (entry for entry in muxed_variants if known_bitrate(entry) or known_data_size(entry)),
        key=stream_rank,
    )
    preferred: list[str] = []
    for entry in ranked_variants:
        urls = list(playback_urls(entry))
        if urls:
            preferred = urls
            break
    # Keep a copy of the original muxed stream among the first candidates. A low
    # bitrate stream can download successfully while containing no usable audio.
    for low, original in zip_longest(preferred, playback_urls(video)):
        if low:
            yield low
        if original:
            yield original
    for entry in ranked_variants[1:]:
        yield from playback_urls(entry)
    for entry in muxed_variants:
        yield from playback_urls(entry)
    for idx, entry in enumerate(ranked_audio):
        if idx != primary_audio_idx:
            yield from audio_track_urls(entry)


def xhs_video_urls(detail: dict) -> Iterator[str]:
    pending = [(detail, False)]
    while pending:
        item, in_video = pending.pop()
        if isinstance(item, list):
            pending.extend((entry, in_video) for entry in reversed(item))
        elif isinstance(item, dict):
            if in_video:
                for key in ('master_url', 'masterUrl', 'play_url', 'playUrl', 'video_url', 'videoUrl', 'url',
                            'backup_url', 'backup_urls', 'backupUrl', 'backupUrls'):
                    yield from url_values(item.get(key))
            pending.extend(
                (value, in_video or key in ('media', 'video', 'video_info', 'stream'))
                for key, value in reversed(tuple(item.items())) if isinstance(value, (dict, list))
            )


def platform_media_candidates(response: httpx.Response, platform: str) -> list[str]:
    try:
        data = tikhub.unwrap(response)
    except IntegrationError:
        if platform == '抖音':
            reject_filtered_douyin(douyin_body_after_error(response))
        raise

    if platform == '抖音':
        return list(douyin_urls(data))
    if platform == '小红书':
        return list(xhs_video_urls(data))
    media = object_value(data.get('media'))
    if media.get('decode_key'):
        raise HTTPException(422, '视频号返回加密媒体，请手工补充对标逐字稿')
    full_url = media.get('full_url')
    if isinstance(full_url, str) and full_url:
        return [full_url]
    url, token = media.get('url'), media.get('url_token') or ''
    return [url + token] if isinstance(url, str) and isinstance(token, str) else []
