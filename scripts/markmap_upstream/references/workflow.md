# 详细流程与命令（v6 · macOS + Windows）

所有命令默认在 `<项目>/tools` 目录下执行（脚本里 `rootDir = path.resolve(process.cwd(), '..')`，`srt_to_timing.py` / `make_mix.py` 也按 `<项目>/tools/..` 找项目根）。Windows 下把 `python3` 换成 `python` 或 `py -3`，其余命令一致；PowerShell 的删目录/复制等对照见 `cross-platform.md`。

## 0. 建项目

```bash
SKILL="<skill 目录>"
PROJ="<项目目录>"
node "$SKILL/scripts/scaffold.mjs" "$PROJ"           # 空项目（mac/win 通用）
node "$SKILL/scripts/scaffold.mjs" "$PROJ" --example # 拷入本样片模板（outline.md / script.json / storyboard.json）
# macOS 也可用：bash "$SKILL/scripts/scaffold.sh" "$PROJ" --example
```

生成的目录：

```
项目/
├── source/                    # 用户录好的配音原件（03-配音.mp3 + 03-配音.srt）
├── outline.md                 # markmap 输入（cards 主题）
├── dist/mindmap.html          # 交互导图（离线单文件）
├── dist/样片_xxx.mp4          # 成片
├── dist/导图全览.png          # 导图全览截图
├── assets/audio/demo_tts.wav  # 真人配音转 48k 单声道（srt_to_timing.py 生成）；占位 TTS 也写这里
├── assets/audio/mix.wav       # make_mix.py 生成：默认纯人声（无 BGM / 无音效）
├── video/
│   ├── script.json            # 口播稿（sentences + clauses；srt_to_timing.py 从 SRT 生成）
│   ├── timing.json            # 分句时间轴（SRT 时间码）
│   ├── storyboard.json        # 导演表（镜头 + 笔迹 + subtitles/audio/badge 开关）
│   ├── layout.json            # 节点实测坐标（含 glyphs 逐字包围盒）
│   ├── timeline.json          # 绝对时间轴 + 字幕 + 混音配置
│   ├── player_core.js         # 播放器内核（相机 + 手绘层 + 便签/画笔层 + 字幕 + 名片）
│   └── player.html            # 注入数据后的可 seek 播放器
└── tools/                     # 运行脚本 + package.json/package-lock.json + node_modules
```

## 1. outline.md

```markdown
---
markmap:
  theme: cards
  layout: two-sided      # 可选：根居中、左右双向展开（节点多/长文必开）
  levelGap: 64           # 横向层间距（默认 80）
  siblingGap: 4          # 纵向行间距（默认 5）
  wrapWidth: 260         # 卡片最大宽（默认 0 不折行）
  colorDepth: 2          # 按章上色：根=1 层、章=2 层，章内全部同色（默认 0=按叶子哈希碎彩）
  color: ["#3E7BD6","#E17A2D","#2E9E6B","#D1474B","#8A5AD6","#B58B2E","#D4579B","#2D97A8","#6E8F35","#5C6FB8","#A66A45"]
---

# 中心主题（文章核心句）

## 一、章节标题
### 节标题
#### 小组标题
- 要点
```

- 一级 `#` 中心，二级 `##` 章节（7 个以内），`###` 节、`####` 小组、`-` 列表到叶子，建议 4~5 层；`measure.mjs` 按 `#` 数量解析标题深度（`#`=0、`##`=1、`###`=2、`####`=3…），列表项深度 = 所属标题深度 + 1 + 列表缩进层数，节点顺序 = 渲染 DOM 顺序 = `layout.json` 的 `i`。
- 节点文案短：中间层 4~10 字，叶子 8~16 字；短片 50~70 张卡片，长文 100~180 张也可（需 two-sided）。
- **控长度**：markmap 树高 ≈ 叶子行数 ×（行高 32 + siblingGap），跟总节点数关系不大；所以把要点提成 `###/####` 父节点、合并零碎叶子、`layout: two-sided` 左右分翼，三者组合能把「细长竖条」压成近方形（第 84 集：1154×4565 → 2377×2328，全图适配 zoom 0.199→0.446）。
- 新版 markmap 选项名：`wrapWidth / levelGap / siblingGap / layout(tree|two-sided|org-chart) / fitPadding / colorDepth / color`；旧教程里的 `maxWidth`、`spacingVertical`、`colorFreezeLevel` 在这版不生效。
- **按章配色（2026-12-29 定稿）**：`colorDepth: 2` 让「章」及其全部子孙节点用同一个 `var(--mm-branch-N)`（卡片边框、连线、折叠点同色），根节点单独取色；markmap 按节点 id 哈希选色号，不是按章节顺序——所以调色板长度要试：11 色时第 84 集 8 章正好 8 个不同色号；换大纲/加减章节后要跑一次检查（读 DOM 里 `g[data-node-id]` 的 `rect` 的 `stroke` 是否各章不同），撞色就改调色板长度（如 11→12/13）或调换颜色顺序。
- **大纲预检**：小标题数字必须等于子节点数（「三个照搬坑」实际 4 条属于漏检）；同一结论不重复挂叶子；叶子 ≤ 16~18 字（wrapWidth 260 下不能折行，折行卡会让行高翻倍）；收尾金句/CTA 单独成章，不混在上一章。
- 想让 `strike` 划掉错误认知，可把它单独拆成一个叶子（如 `- "确诊就赔"`）再配一个正向叶子（`- 先看条款再签字`）；新增节点后记得重跑 `markmap` + `measure.mjs`，并检查后续 `storyboard` 的 fit 是否要带上新节点。
- 不要用 markmap 的 math/折叠/HTML 语法，保持纯文本。

## 2. 安装依赖 & 生成 HTML

```bash
cd "$PROJ/tools"
npm ci          # 按 package-lock.json 装锁死版本（@markmap/cli 1.2.1 + playwright 1.59.1）
./node_modules/.bin/markmap ../outline.md -o ../dist/mindmap.html --no-open
node shot_overview.mjs   # → ../dist/导图全览.png（隐藏工具栏，2x 截图）
```

`dist/mindmap.html` 是单文件离线导图，可直接双击打开交互；主题由 outline.md 的 frontmatter `theme: cards` 决定。

## 3. 量节点坐标

```bash
node measure.mjs
```

- 输出 `video/layout.json`：每个节点的 `cardRect`（卡片外框）、`textRect`、`toggleRect`、父/子关系、全图 `bounds`，以及 `nodes[].glyphs`（逐字包围盒 `[[char,x,y,w,h],...]`，给 `kw` 关键词级标注算坐标用）。
- 脚本会比对 outline 解析结果与 DOM 实测节点数、文字，`COUNT MISMATCH` / `TEXT DIFF` 会退出码 1（说明 outline 语法有歧义，先修 outline）。
- 支持深层标题：`###` 下挂 `-`、`####` 下挂 `-` 都能正确算父子（列表项永远挂在最近的标题下）。
- 改了 outline.md 或重新生成 HTML 后必须重跑这一步。

## 4. 配音 + 时间轴（主线：用户提供的 mp3 + srt）

用户自己录好整段配音，并带来两份文件：**`*.mp3`（整段录音）+ `*.srt`（同稿字幕时间码）**。放进 `source/`，跑：

```bash
python3 srt_to_timing.py                      # 自动找 source/ 下的 *.srt + *.mp3/*.m4a/*.wav
# 或显式指定：
python3 srt_to_timing.py ../source/03-配音.srt ../source/03-配音.mp3 --voice 鹿哥
```

脚本做三件事：① 每条 SRT cue = 1 个 `clause`（就是字幕条文字，也是 `storyboard.at.frac` 的定位基准），按 cue 结尾标点（。？！!?）归并成句 → 写 `video/script.json`；② 用 SRT 时间码 + ffprobe 音频总时长写 `video/timing.json`（`total` / `sentences[].start/end` / `clauses[].start/end/text`）；③ ffmpeg 把 mp3 转成 48k 单声道 16bit 的 `assets/audio/demo_tts.wav`。SRT 支持 UTF-8 / UTF-8 BOM / GBK（Windows 常见），换稿重录后重跑本脚本即可。

- 口播稿口径（用户照稿录）：比例写“百分之八十”“百分之二十五”等正式中文百分比；口播大白话，不用抽象隐喻；不写“以条款为准”类兜底句；年份按中文读法。
- 如果 SRT 句子数/分句数变了：`storyboard.json` 里的 `at` 锚点（句序号 + `frac`）要跟着新 `timing.json` 核对一遍。

### 没录音时打草稿（可选，不是主线）

`video/script.json` 也可以手写（`voice` / `rate` / `sentences[{text, clauses[]}]`），再跑：

```bash
python3 make_tts.py     # mac: say -v Tingting；Windows: PowerShell System.Speech 中文语音包
```

逐 clause 合成并插入静音（前 0.55s、句内 0.16s、句间 0.42s、尾 2.50s），写 `assets/audio/demo_tts.wav` + `video/timing.json`。真人配音到位后按上面主线重跑 `srt_to_timing.py` 覆盖即可。

## 5. 导演表 → 时间轴 → 播放器 → 混音

```bash
node build_timeline.mjs   # 读 layout/timing/storyboard → timeline.json；打印 shots/strokes 清单与 WARN
node build_player.mjs     # dist/mindmap.html + layout + timeline + player_core.js → video/player.html
python3 make_mix.py       # timeline.json + demo_tts.wav → assets/audio/mix.wav（sfx + BGM + 闪避）
```

- 必须 `warnings 0` 再往下（`WARN 重叠` / `WARN 跨镜头` 必须修掉）。
- 时长/笔速常量在 `build_timeline.mjs` 顶部：`PEN_SPEED 800`、`LINE_SPEED 700`、`MARK_SPEED 760`、`HL_SPEED 1100`、`BRACE_SPEED 760`、`ARROW_SPEED 760`、`CHAR_TIME 0.28`、`BASE_DRAW 0.22`。想整体更慢就把速度调小。
- 笔迹类型和字段见 `storyboard-schema.md`。
- 字幕开在 storyboard 顶层 `"subtitles": {"enabled": true, "size": 42, "bottom": 34}`；关闭时省略或 `false`。开启后 `timeline.meta.view.bottom` 自动加高给字幕留白（129px），播放器把镜头中心投到可用区中心。
- 资质名片（2026-12-29 定稿，默认开启）：storyboard 不写 `badge` 也会在左下角常驻「林文韬 · 保险经纪 / 明亚保险经纪有限公司湖南分公司 / 执业证号 26050043011180062023004176」三行名片；`build_timeline.mjs` 把 `view.bottom` 补到 `max(字幕留白, 34+名片高+12)`（默认 146px），播放器 `player_core.js` 渲染 `div#certBadge`（z-index 100002，固定不随相机动）。改名片位置/文案只改 storyboard 顶层 `badge`；要关闭写 `"badge": false`。**不要放左上角**——顶部只留 40px，会压卡片。
- 混音 `make_mix.py`：**默认关闭 BGM 和笔迹音效**（`audio` 省略或 `{"bgm": false, "sfx": false}` 都行），`mix.wav` 就是人声双声道同相；只有显式 `bgm/sfx: true` 或临时 `--bgm/--sfx` 才启用旧版 lo-fi BGM 与笔迹音效。改完 storyboard/笔迹时间轴后要重跑 `make_mix.py`。
- 笔迹带 `kw`（`circle/underline/highlight/strike`）时只落在节点里这几个字上；`build_timeline.mjs` 会在 `kw` 找不到时直接 throw，并把 `kw=` 打进清单日志。写 storyboard 的口径：**圈只圈重点字、全片圈数克制**，其余用 `kw` 下划线/高亮。

## 6. 抽帧自检

```bash
rm -rf ../video/qa
node preview.mjs 3.6 12.2 22.2 29.15 33.5 42.4 47.9 52.4 56.3 60.4 63.5
```

`preview.mjs` 用 Playwright 打开 `video/player.html`，`window.__seek(t)` 后逐帧截图到 `video/qa/t_XX.XX.png`。用 Read 看图，按 QA 清单检查，改 storyboard 后重跑第 5、6 步（改笔迹/字幕只需重跑 build_timeline → build_player → make_mix，不用重新 TTS）。kw 笔迹要专门看：圈是否压住相邻字、下划线是否落在卡片内字下方、高亮条是否正好盖住关键词。浏览器 console 若报 `NaN`，多半是 timeline 缺字段（如便签 `charCount` 被 strip）。

## 7. 整片渲染与合成

```bash
rm -rf ../video/frames
node render.mjs          # 1920×1080@30fps 逐帧截图，1934 帧约 2.5 分钟
ffmpeg -y -framerate 30 -i ../video/frames/f_%05d.png -i ../assets/audio/mix.wav \
  -c:v libx264 -preset slow -crf 16 -pix_fmt yuv420p -profile:v high -level 4.1 \
  -c:a aac -b:a 192k -ar 48000 -af apad -shortest -movflags +faststart \
  "../dist/样片_重疾险三层_讲解.mp4"
ffprobe -v error -show_entries format=duration,size:stream=width,height,r_frame_rate,channels -of default=nw=1 "../dist/样片_重疾险三层_讲解.mp4"
ffmpeg -hide_banner -nostats -i "../dist/样片_重疾险三层_讲解.mp4" -af ebur128 -f null - 2>&1 | grep -E "I:|Peak" | tail -3
```

- **音频输入用 `mix.wav`**（不是 demo_tts.wav）；默认就是纯人声，无需再关 BGM/音效。
- 渲染前先确认 `build_player.mjs` 已用最新 timeline 重跑。
- 成片时长 ≈ `timing.total + 1.1`；`render.mjs` 支持 `--from/--to` 分段渲染（比如 0..800 与 800..1934 分两个进程跑）。
- 可从成片再抽 1~2 帧复核：`ffmpeg -y -ss 42.4 -i 成片.mp4 -frames:v 1 /tmp/f.png`。
- **长片（整集 10 分钟+、>2000 帧）必须分块并行渲染**（磁盘只有 ~10GB，存不下 2 万帧 PNG）：

```bash
python3 ../tools/render_chunks.py --workers 3 --chunk 1500 --keep
# 每块：node render.mjs --from a --to b --dir video/frames_XX → x264 编码 video/chunks/c_XX.mp4 → 删帧；全部完成后 concat 出 video/video_only.mp4
ffmpeg -y -i ../video/video_only.mp4 -i ../assets/audio/mix.wav -c:v copy -c:a aac -b:a 192k -ar 48000 -af apad -shortest -movflags +faststart ../dist/<片名>.mp4
```

  注意：`render_chunks.py` 默认在项目根执行（`python3 tools/render_chunks.py`）；并发下 `node render.mjs` 偶发卡在 `browser.close()`，脚本已加 4s 兜底退出与超时放行（帧数齐即放行）。
- 收尾清理：`rm -rf video/frames video/qa video/render.log assets/audio/_tmp`（frames 几百张 PNG，很大；mix.wav 约 12MB 可留作交付/备查，也可删）。

## 8. 交付

- 成片 MP4、导图全览 PNG：走 `<RichMediaCard>{"refs":["<绝对路径>"]}</RichMediaCard>`（图片和视频分开两个标签，不用 present_files / Markdown 链接）。
- `dist/mindmap.html`、`README.md`：走 `present_files`。
- 所有产物落在用户当前项目目录（本机 Mac），不要写跨机目录。
- README 记录：流水线命令、换真人录音步骤、本版标注数量与参数、字幕/音效/BGM 开关。