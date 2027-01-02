"""Give the speaking presenter a separate column, then move it into a corner badge."""
from fractions import Fraction
import math
from pathlib import Path
import subprocess
import sys
import wave

import numpy as np
from PIL import Image, ImageDraw

if __package__:
    from .pyav_media import encode_video_pyav, ffmpeg_bin, probe_media
else:
    from pyav_media import encode_video_pyav, ffmpeg_bin, probe_media


def probe(path):
    report = probe_media(path)
    video = next(s for s in report['streams'] if s.get('codec_type') == 'video')
    return video, float(video.get('duration') or report['format']['duration'])


def _hex_rgb(color):
    text = (color or '#151e2a').lstrip('#')
    if len(text) == 6:
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    return (21, 30, 42)


def _compose_pyav(base, presenter, output, video, seconds, hook_end, background):
    import av

    width, height = int(video['width']), int(video['height'])
    fps_frac = Fraction(video.get('avg_frame_rate') or '24')
    fps = max(1, int(round(float(fps_frac)))) if fps_frac > 0 else 24
    portrait = height > width
    margin = max(10, round(min(width, height) * .04))
    large = round(width * (.31 if portrait else .24)) // 2 * 2
    small = round(large * .68) // 2 * 2
    story_width = (width - large - margin * 2) // 2 * 2
    start = max(0.0, min(hook_end, seconds - 0.65))
    bg_rgb = _hex_rgb(background)

    def circle_badge(img, diameter):
        side = min(img.width, img.height)
        left = (img.width - side) // 2
        top = int((img.height - side) * 0.28)
        cropped = img.crop((left, top, left + side, top + side)).resize((diameter, diameter), Image.Resampling.LANCZOS)
        mask = Image.new('L', (diameter, diameter), 0)
        mdraw = ImageDraw.Draw(mask)
        mdraw.ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
        badge = Image.new('RGBA', (diameter, diameter), (0, 0, 0, 0))
        badge.paste(cropped.convert('RGBA'), (0, 0), mask)
        bdraw = ImageDraw.Draw(badge)
        rim = max(2, diameter // 64)
        bdraw.ellipse((rim // 2, rim // 2, diameter - 1 - rim // 2, diameter - 1 - rim // 2),
                      outline=(223, 223, 223, 255), width=rim)
        return badge

    # Decode base audio as stereo/mono PCM16 so original explainer audio (voice + BGM + SFX) is preserved.
    pcm_chunks = []
    audio_rate = 44100
    audio_layout = 'stereo'
    with av.open(str(base)) as bcont:
        if bcont.streams.audio:
            asrc = bcont.streams.audio[0]
            audio_rate = int(asrc.codec_context.sample_rate or 44100)
            audio_layout = 'mono' if int(asrc.codec_context.channels or 2) == 1 else 'stereo'
            resampler = av.AudioResampler(format='s16', layout=audio_layout, rate=audio_rate)
            for frame in bcont.decode(asrc):
                for rf in resampler.resample(frame):
                    pcm_chunks.append(rf.to_ndarray().tobytes())
            for rf in resampler.resample(None):
                pcm_chunks.append(rf.to_ndarray().tobytes())
    raw_audio = b''.join(pcm_chunks)
    pcm = np.frombuffer(raw_audio, dtype=np.int16)
    if audio_layout == 'stereo' and len(pcm) >= 2:
        pcm = pcm[:len(pcm) - (len(pcm) % 2)].reshape(-1, 2)

    def frames():
        with av.open(str(base)) as bcont, av.open(str(presenter)) as pcont:
            bv = bcont.streams.video[0]
            pv = pcont.streams.video[0]
            btb = float(bv.time_base) if bv.time_base else (1.0 / fps)
            ptb = float(pv.time_base) if pv.time_base else (1.0 / fps)
            p_iter = pcont.decode(pv)
            last_p = None
            next_p = None

            def pull_p():
                try:
                    pf = next(p_iter)
                except StopIteration:
                    return None
                pt = float(pf.pts * ptb) if pf.pts is not None else 0.0
                return pt, pf.to_image().convert('RGB')

            next_p = pull_p()
            if next_p is not None:
                last_p = next_p[1]

            for idx, bf in enumerate(bcont.decode(bv)):
                t = float(bf.pts * btb) if bf.pts is not None else (idx / fps)
                if t > seconds + 0.05:
                    break
                while next_p is not None and next_p[0] <= t + 0.5 / fps:
                    last_p = next_p[1]
                    next_p = pull_p()
                story_img = bf.to_image().convert('RGB')
                story_h = max(2, int(round(story_img.height * story_width / max(1, story_img.width))) // 2 * 2)
                story_resized = story_img.resize((story_width, story_h), Image.Resampling.LANCZOS)
                canvas = Image.new('RGB', (width, height), bg_rgb)
                canvas.paste(story_resized, (margin, (height - story_h) // 2))
                if last_p is not None:
                    phase = max(0.0, min(1.0, (t - start) / 0.6))
                    ease = phase * phase * (3.0 - 2.0 * phase)
                    size = max(16, int((large - (large - small) * ease) // 2 * 2))
                    pos_y = int(round(margin + (height * 0.40 - margin) * (1.0 - ease)))
                    badge = circle_badge(last_p, size)
                    canvas.paste(badge, (width - margin - size, pos_y), badge)
                yield canvas

    encode_video_pyav(
        frames(), width, height, fps, output,
        pcm_audio=pcm if len(pcm) > 0 else None,
        audio_rate=audio_rate, audio_layout=audio_layout,
        crf=20, preset='veryfast', audio_bitrate=128000,
    )


def compose(folder, hook_end, background='#151e2a'):
    base = folder / 'explainer-source.mp4'
    presenter = folder / 'presenter-source.mp4'
    output = folder / 'video-transition.mp4'
    video, seconds = probe(base)
    _, presenter_seconds = probe(presenter)
    with wave.open(str(folder / 'narration.wav'), 'rb') as audio:
        narration_seconds = audio.getnframes() / audio.getframerate()
    if (not math.isfinite(seconds) or not math.isfinite(presenter_seconds)
            or not 0 < narration_seconds <= 3600 or not narration_seconds - .25 <= seconds <= narration_seconds + 8.0):
        raise ValueError('视频时长无效')
    if presenter_seconds < narration_seconds - 0.25:
        raise ValueError('数字人人物视频没有覆盖完整配音')
    ff = ffmpeg_bin()
    if ff:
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
            ff, '-y', '-v', 'error', '-xerror', '-nostdin', '-filter_complex_threads', '1',
            '-protocol_whitelist', 'file', '-i', str(base), '-protocol_whitelist', 'file', '-i', str(presenter),
            '-filter_complex', filters, '-map', '[v]', '-map', '0:a:0',
            '-t', str(seconds), '-c:v', 'libx264', '-threads', '2', '-pix_fmt', 'yuv420p', '-crf', '20',
            '-c:a', 'copy', '-movflags', '+faststart', str(output),
        ], check=True, timeout=900)
    else:
        _compose_pyav(base, presenter, output, video, seconds, hook_end, background)
    _, actual = probe(output)
    if abs(actual - seconds) > 0.25:
        raise ValueError('数字人合成后视频时长异常')
    output.replace(folder / 'video.mp4')


if __name__ == '__main__':
    compose(Path(sys.argv[1]), float(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else '#151e2a')
