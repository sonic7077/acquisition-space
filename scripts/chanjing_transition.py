"""Give the speaking presenter a separate column, then move it into a corner badge."""
import json
import math
from pathlib import Path
import subprocess
import sys
import wave


def probe(path):
    result = subprocess.check_output([
        'ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-select_streams', 'v:0',
        '-show_entries', 'stream=width,height,duration,avg_frame_rate:format=duration', '-of', 'json', str(path),
    ], timeout=15)
    report = json.loads(result)
    video, = report['streams']
    return video, float(video.get('duration') or report['format']['duration'])


def compose(folder, hook_end, background='#151e2a'):
    base = folder / 'explainer-source.mp4'
    presenter = folder / 'presenter-source.mp4'
    output = folder / 'video-transition.mp4'
    video, seconds = probe(base)
    _, presenter_seconds = probe(presenter)
    with wave.open(str(folder / 'narration.wav'), 'rb') as audio:
        narration_seconds = audio.getnframes() / audio.getframerate()
    if (not math.isfinite(seconds) or not math.isfinite(presenter_seconds)
            or not 0 < narration_seconds <= 300 or not narration_seconds - .15 <= seconds <= narration_seconds + 3.1):
        raise ValueError('视频时长无效')
    if presenter_seconds < narration_seconds - 0.25:
        raise ValueError('数字人人物视频没有覆盖完整配音')
    # The recap outlasts the spoken track. Keep the last picture in the badge.
    tail = max(.3, seconds - presenter_seconds + .3)
    width, height = video['width'], video['height']
    portrait = height > width
    margin = max(10, round(min(width, height) * .04))
    large = round(width * (.31 if portrait else .24)) // 2 * 2
    small = round(large * .68) // 2 * 2
    story_width = (width - large - margin * 2) // 2 * 2
    start = max(0, min(hook_end, seconds - 0.65))
    phase = f'clip((t-{start:.6f})/0.6,0,1)'
    ease = f'({phase}*{phase}*(3-2*{phase}))'
    size = f'trunc(({large}-({large}-{small})*{ease})/2)*2'
    position = f'{margin}+({height}*0.40-{margin})*(1-{ease})'
    edge = 'hypot(X-(W-1)/2,Y-(H-1)/2)'
    # Crop around the upper third for a portrait, then antialias the circular rim.
    filters = (
        f'[0:v]scale={story_width}:-2,setsar=1,pad={width}:{height}:{margin}:(oh-ih)/2:color={background}[story];'
        f"[1:v]setpts=PTS-STARTPTS,crop='min(iw,ih)':'min(iw,ih)':(iw-ow)/2:(ih-oh)*0.28,"
        'scale=256:256,setsar=1,format=yuva444p,'
        f"geq=lum='if(gt({edge},W/2-4),223,lum(X,Y))':"
        f"cb='if(gt({edge},W/2-4),128,cb(X,Y))':cr='if(gt({edge},W/2-4),128,cr(X,Y))':"
        f"a='clip((W/2-{edge})*255,0,255)',"
        f"fps={video['avg_frame_rate']},tpad=stop_mode=clone:stop_duration={tail:.6f},"
        f"scale=w='{size}':h=ow:eval=frame,format=yuva420p[person];"
        f"[story][person]overlay=x=W-{margin}-w:y='{position}':eof_action=pass:repeatlast=0[v]"
    )
    subprocess.run([
        'ffmpeg', '-y', '-v', 'error', '-xerror', '-nostdin', '-filter_complex_threads', '1',
        '-protocol_whitelist', 'file', '-i', str(base), '-protocol_whitelist', 'file', '-i', str(presenter),
        '-filter_complex', filters, '-map', '[v]', '-map', '0:a:0',
        '-t', str(seconds), '-c:v', 'libx264', '-threads', '2', '-pix_fmt', 'yuv420p', '-crf', '20',
        '-c:a', 'copy', '-movflags', '+faststart', str(output),
    ], check=True, timeout=900)
    _, actual = probe(output)
    if abs(actual - seconds) > 0.15:
        raise ValueError('数字人合成后视频时长异常')
    output.replace(folder / 'video.mp4')


if __name__ == '__main__':
    compose(Path(sys.argv[1]), float(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else '#151e2a')
