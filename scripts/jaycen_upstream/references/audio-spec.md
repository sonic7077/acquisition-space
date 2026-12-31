# audio-spec · 配音 / 对齐 / 音效 / 母带 / 封装

样板 ep01 实测：67 句 → 8 段 TTS（a0..a7）→ narration.wav 190.38s → 成片 191.9s；成片 ebur128 **−16.1 LUFS / LRA 2.2 / Peak −1.7 dBFS**。

## 1. 写稿与送 TTS

- 稿件格式：`script_data.py` 的 `LINES`（章节号, [(文字, "w"/"y"), ...]）+ `CHAPS`；`plain_lines()` 拼句、`tts_text()` 拼全文。
- 口播文风（鹿哥口径）：大白话直给，不用抽象隐喻；比例写「百分之五十点四」「百分之二十五」，不写「五成/四分之一」；数字读法要过人声——年份「二零二五年」，小数「六点一万亿」，百分号「百分之八点二」；英文缩写能避开就避开。
- 固定句：自我介绍「我是林见鹿，一名懂你的保险经纪。」；常接「这条不推产品，只讲／只拆／只算××」；片尾「我是林见鹿，我们下期再见。」
- **整稿一次性送审容易被 content review 拦**（ep01 实测被 block）。按章节/镜头拆成 **8 段左右**（每段 25–35 秒 / 2–14 句）分别生成。ep01 分段句数：`[10, 14, 3, 2, 6, 10, 10, 12]`。
- 送 TTS 用 `text_to_audio_plus`（先 `tool_search` 取最新 schema）。prompt 模板：

  ```
  用成年男性科普解说员的声音，语速偏快、干脆利落、带一点悬念感的短视频解说腔，在安静室内朗读下面这段旁白。不要背景音乐、不要音效；句子之间按标点自然停顿。

  旁白文本：「……」
  ```
- 分段产物落盘：`audio/chunks/a0.wav … a7.wav`（顺序 = 稿件顺序）。

## 2. 拼旁白 `build_narration.py`（放 `audio/`，直接用 skill 的 `scripts/build_narration.py`）

```bash
cd <工程>/audio && python3 build_narration.py          # 默认 GAP=0.42s
```
- 每段裁首尾静音：10ms 窗 RMS > 0.008 的第一个/最后一个采样 ±0.06s。
- 段间插 `GAP = 0.42s` 静音 → `audio/narration.wav`；同时写 `out/chunks.json` 并打印每段 span。
- 把 span 抄进 `align_cues.py` 的 `CHUNK_SPANS`，并数清每段几句填 `CHUNK_COUNTS`。

ep01 实测：`CHUNK_SPANS = [(0,28.80),(29.20,66.80),(67.15,76.60),(76.95,84.65),(85.05,97.80),(98.20,128.40),(128.80,155.45),(155.80,190.40)]`，`CHUNK_COUNTS = [10,14,3,2,6,10,10,12]`。

## 3. DP 对齐 `align_cues.py`（工程根目录）

```bash
python3 align_cues.py                               # 用文件顶部 CHUNK_SPANS / CHUNK_COUNTS
python3 align_cues.py --counts "10,14,3" --spans "0,28.8;29.2,66.8;67.15,76.6"
```
- `detect_segments`：10ms hop / 30ms 窗 RMS > 0.01 为有声；相邻间隔 < 0.16s 合并成一句。
- 每段内用 DP 把 m 个语音段切成 c 句：代价 `((实际时长 − 预期时长)/预期)^2`，预期 = 句字数/段语速；`spoken_len`：普通字 1，`，、：` 1.0，`。？！` 1.2，`《》` 0。
- 输出 `out/cues_times.json`：`{"starts": [...], "ends": [...]}`（秒，两位小数）。**所有分镜/音效都用 `C(i)` 索引它**。
- 常见报错：
  - `LINES 句数 != CHUNK_COUNTS 总和` → 数错段内句数（数 `script_data.LINES` 里的行，不是空行）。
  - `段只检测到 n 个语音段，不够 c 句` → span 填错/漏了句子；核 `build_narration.py` 打印的 span。
- 质量口径：QA 的"人声/字幕偏差"应 ≤ 0.12s（ep01 0.02s）。

## 4. 音色库（`audio_kit.py`，与 ep01 `audio/make_audio.py` 逐函数数值一致）

| 函数 | 听感 | 典型用途 / 参数 |
| --- | --- | --- |
| `pop(f0=360,f1=820,dur=.085,vol=.30)` | 短促"啵" | 每句新物件弹出；常用 `pop(420,800,0.08,0.22)` |
| `ding(f=1568,dur=.55,vol=.26)` | 清亮"叮" | 数字落定/点亮；1568/1318.5/1760/1975.5/2093/2217.5/2637 阶梯，越高越"高" |
| `coin(vol=.26,f=987.8)` | 硬币双击 | 投币/落币；f 取 820–1100 变化 |
| `tick(f=900,vol=.09)` | 极短嗒 | 滚数字（配 `roll()`）、转盘咔哒 |
| `whoosh(dur=.26,vol=.30,seed=3)` | 风声扫过 | 转场（每切点前一拍 `cy−0.21`，`whoosh(0.42,0.28,seed=41+k)`）、名片滑入 `whoosh(0.22,0.16)` |
| `thud(vol=.5,f0=95,f1=44,dur=.28)` | 低频闷响 | 重物落地/拍下；`thud(0.4,100,48,0.28,13)` |
| `glitch(dur=.14,vol=.30,seed)` | 故障抖动 | 变字/翻牌/打叉前一拍 |
| `click(vol=.34)` | 短点击 | 勾选、小动作 |
| `sq(f,dur,vol,decay,duty)` | 方波 | 自造提示音；`sq(1568,0.04,0.12,55)`=✓ |
| `chirp(f0,f1,dur,vol,decay,wave)` | 滑音 | 拉起/落下；`chirp(900,320,0.22,0.22,10)` |
| `wood(f,vol)` / `abacus(n,gap,vol,f0)` | 算盘珠 / 一串算盘 | 分流、算账（`abacus(7,0.05,0.15)`）；**v2 新增** |
| `page(vol,dur,seed)` | 翻纸页 | 翻法条书、撕单子（`page(0.30,0.18,seed=70+k)`）；**v2 新增** |
| `stone(vol,dur,seed)` | 石头落定 | 法条碑落定（`stone(0.46,0.6,seed=81)`）；**v2 新增** |
| `stamp(vol)` | 盖章闷响 | 红章「大头」「守」（`stamp(0.44)`）；**v2 新增** |

事件工具：
```python
put(sfx, t, sig, gain=1.0)            # 贴到 sfx 轨
roll(sfx, t0, dur, base=900, n=8, vol=.085)      # 滚数 tick 串 (t0+0.08 起)
coin_stream(sfx, t0, t1, step=.22, vol=.075, f=960)  # 连续金币流
```

## 5. 事件编排惯例（`audio/make_audio.py` 的 `build_sfx()`）

- 切点：`for k, cy in enumerate(CUTS): put(sfx, cy-0.21, whoosh(0.42,0.28,seed=41+k))`。
- 名片入场：`put(0.34, whoosh(0.22,0.16,seed=10))`。
- 每句：`put(C(i), pop(...))` + 0.05–0.16s 后的 `coin/ding/thud`；动作与画面同帧（`C(i)+偏移` 跟画面 `t >= C(i)+偏移` 用同一个偏移）。
- 数字滚动：`roll(sfx, C(i)+0.05, 1.2, 860, 8)`，落定处 `put(C(i)+1.3, ding(1568))`。
- 成片音效密度参考 ep01：191.9s 约 120 个 put 事件（平均 1.6s 一个，含金币流）；每个镜头都有专属音色（账房算盘、法条书翻页、法条碑石头、分配盘盖章）。
- 音量：`mix_final(..., sfx_gain=0.70)`；单音色 vol 0.06–0.30 已够，别超 0.5。

## 6. 混音 `mix_final`（`audio_kit.py`）

```python
K.mix_final("audio/narration.wav", "audio/bed.wav", sfx, "audio/mix_raw.wav", dur=DUR)
```
- BGM 闪避 `voice_duck`：`attack=0.40 release=0.022 depth=0.42 thr=0.02 full=0.10`（人声 RMS 过阈 → BGM 增益压到最低 0.58；ep01 实测 min 0.58 / mean 0.66 / 89% 时间在人声下）。
- 软膝限幅：`>0.9` 的瞬态按 `0.9 + 0.08*tanh((a−0.9)/0.08)` 压（ep01 mix_peak 0.962）。
- 输出 44.1k 立体声 `mix_raw.wav`。

## 7. BGM 铺底 `make_bed`（`audio_kit.py budget`）

```bash
python3 audio/audio_kit.py bed --mp3 audio/sweet-september.mp3 --dur 191.9 --out audio/bed.wav
```
- **BGM 一律用 `sweet-september`**（`audio/sweet-september.mp3`；40s 循环底板，不换）。
- 循环交叉淡化 1.6s；RMS 归一 **−32.1 dB**；头 0.3s 淡入、尾 1.4s 淡出。ep01 实测 bed.wav 191.90s / −32.1dB。

## 8. 母带（两遍 loudnorm）与封装

```bash
# 第一遍测量 + 第二遍应用（自动把 measured_* 与 offset 喂回去）
python3 audio/audio_kit.py master --src audio/mix_raw.wav --dst audio/mix_master.wav
#   I=-16  TP=-2  LRA=11  → 48k 立体声 wav
# 封装：无声母版拷视频流 + AAC 192k 48k 立体声 + faststart
python3 audio/audio_kit.py mux --video out/baoxian_money_silent.mp4 \
        --audio audio/mix_master.wav --out "out/片名_1080p.mp4"
# 复测响度
python3 audio/audio_kit.py lufs --src "out/片名_1080p.mp4"
```
- 第二遍 filter 参数名必须是 `measured_I / measured_TP / measured_LRA / measured_thresh / offset / linear=true`。
  **写成 `target_offset=` 会报 `Option not found`**（`target_offset` 只是第一遍 JSON 的字段名）。
- ep01 实测：pass1 `input_i −16.76 / input_tp −0.33 / input_lra 2.50 / input_thresh −27.08 / target_offset 0.12` → 成品 ebur128 `I −16.1 / LRA 2.2 / Peak −1.7 dBFS`。
- 验收线：I 在 −16±0.3 LUFS，Peak ≤ −1 dBFS，无削波。

## 9. 改稿重配流程（ep01 v2 实测）

1. 改 `script_data.LINES`（如插入新句 → 后面所有 `C(i)` 索引后移，分镜里所有 `C(n)` 要跟着改）。
2. 只重配受影响的那一段 TTS（ep01 只重配 a6 → `a6_new.wav`，26.93s）。
3. 重跑 `build_narration.py` → 记新 span；改 `CHUNK_SPANS` 末两段 + `CHUNK_COUNTS`（段内句数 +1）。
4. 重跑 `align_cues.py` → `starts/ends` 全部更新 → 全片 `C(i)` 自动跟着新 json 走。
5. 重跑 `make_audio.py` → `audio_kit master` → `mux`；`qa_check.py` 复核对齐偏差。