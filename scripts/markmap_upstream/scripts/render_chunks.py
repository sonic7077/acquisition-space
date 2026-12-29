#!/usr/bin/env python3
"""分段渲染 + 分段编码 + 拼接：磁盘不够一次存 21890 帧时用。
每块：node render.mjs --from a --to b --dir frames_XX → ffmpeg 编码成 video/chunks/c_XX.mp4 → 删帧目录。
多个 worker 并行拉块。全部完成后 concat 出 video/video_only.mp4。
用法: python3 tools/render_chunks.py [--workers 3] [--chunk 1500] [--from 0] [--to TOTAL]
"""
import argparse, os, shutil, subprocess, sys, time, threading, queue
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / 'tools'
VIDEO = ROOT / 'video'
CHUNKS = VIDEO / 'chunks'
FPS = 30

def probe_total():
    import json
    d = json.loads((VIDEO / 'timeline.json').read_text(encoding='utf-8'))
    dur = d.get('meta', {}).get('videoDuration') or d.get('videoDuration') or d.get('duration')
    if not dur:
        dur = max(s.get('end', 0) for s in d.get('subtitles', [{}])) if d.get('subtitles') else None
    return int(round(float(dur) * FPS))

def run_chunk(idx, a, b, log):
    fdir = VIDEO / f'frames_{idx:02d}'
    out = CHUNKS / f'c_{idx:02d}.mp4'
    shutil.rmtree(fdir, ignore_errors=True)
    t0 = time.time()
    timeout = max(300, int((b - a) * 0.45) + 180)
    try:
        r = subprocess.run(['node', 'render.mjs', '--from', str(a), '--to', str(b), '--dir', str(fdir)],
                           cwd=str(TOOLS), capture_output=True, text=True, timeout=timeout)
        rc = r.returncode
        tail = (r.stdout[-400:] + r.stderr[-400:]) if rc != 0 else ''
    except subprocess.TimeoutExpired:
        # 并发下偶发 node 卡在 browser.close()：帧已全部落盘则放行
        rc, tail = 0, 'timeout->accepted if frames complete'
    n = len(list(fdir.glob('f_*.png')))
    if rc != 0 or n != b - a:
        log(f'[{idx:02d}] render FAIL rc={rc} frames {n}/{b-a}\n{tail}')
        return False
    tr = time.time() - t0
    cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-framerate', str(FPS), '-start_number', str(a),
           '-i', str(fdir / 'f_%05d.png'), '-c:v', 'libx264', '-preset', 'slow', '-crf', '16',
           '-pix_fmt', 'yuv420p', '-profile:v', 'high', '-level', '4.1', '-r', str(FPS), str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        log(f'[{idx:02d}] ffmpeg FAIL\n{r.stderr[-800:]}')
        return False
    te = time.time() - t0 - tr
    shutil.rmtree(fdir, ignore_errors=True)
    size = out.stat().st_size / 1e6
    log(f'[{idx:02d}] {a}-{b} OK  render {tr:.0f}s encode {te:.0f}s size {size:.1f}MB  ({time.strftime("%H:%M:%S")})')
    return True

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--workers', type=int, default=3)
    ap.add_argument('--chunk', type=int, default=1500)
    ap.add_argument('--from', dest='start', type=int, default=0)
    ap.add_argument('--to', dest='end', type=int, default=0)
    ap.add_argument('--keep', action='store_true', help='chunks 已存在则跳过')
    a = ap.parse_args()
    total = a.end or probe_total()
    CHUNKS.mkdir(exist_ok=True)
    jobs = []
    i = 0
    for s in range(a.start, total, a.chunk):
        e = min(total, s + a.chunk)
        out = CHUNKS / f'c_{i:02d}.mp4'
        if a.keep and out.exists() and out.stat().st_size > 0:
            i += 1
            continue
        jobs.append((i, s, e))
        i += 1
    print(f'total frames={total} jobs={len(jobs)} workers={a.workers} chunks={i}', flush=True)
    lock = threading.Lock()
    def log(msg):
        with lock:
            print(msg, flush=True)
    q = queue.Queue()
    for j in jobs: q.put(j)
    ok_cnt = [0]; fail = []
    def worker(wid):
        while True:
            try: j = q.get_nowait()
            except queue.Empty: return
            ok = run_chunk(*j, log)
            if ok: ok_cnt[0] += 1
            else: fail.append(j)
    ths = [threading.Thread(target=worker, args=(w,)) for w in range(min(a.workers, max(1, len(jobs))))]
    t0 = time.time()
    for t in ths: t.start()
    for t in ths: t.join()
    print(f'ALL DONE ok={ok_cnt[0]} fail={len(fail)} elapsed={time.time()-t0:.0f}s fail_jobs={fail}', flush=True)
    if fail:
        sys.exit(1)

if __name__ == '__main__':
    main()