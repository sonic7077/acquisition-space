---
name: markmap-explainer-video
description: 把一篇文章成稿做成「markmap 思维导图 HTML + 配音驱动的圈注讲解视频」。当用户要：文章/口播稿转思维导图视频、用 markmap 做导图并配手绘圈注/荧光高亮/关键词圈划/手写批注/大括号/箭头/便签/字幕动画、按配音自动在导图关键位置画圈划线写字、做或改「思维导图讲解」样片与成片时使用。流程覆盖：提炼 outline.md（cards 卡片主题）→ 生成离线思维导图 HTML → 用你录好的配音 MP3 + SRT 对齐分句时间轴（srt_to_timing.py；没录音时可用占位 TTS 打草稿）→ 设计 storyboard 镜头与笔迹（支持 kw 只圈/划关键词）→ 纯人声混音（默认不加 BGM、不加笔迹音效）→ 逐帧渲染 1920×1080/30fps 讲解 MP4（长片分块渲染 render_chunks.py）。macOS 与 Windows 通用。
---

# markmap 思维导图讲解视频

一条已验证的流水线：**文章成稿 → `outline.md` → `dist/mindmap.html`（markmap 原生 cards 主题，离线单文件）→ 配音 + `timing.json` → `storyboard.json` → `timeline.json` → `player.html` → 逐帧渲染 + 混音 → MP4**。

## 定稿口径（用户已确认，默认照做）

- **导图**：`theme: cards`，每个节点是一张带圆角边框的卡片；节点多/层级多时开 `layout: two-sided`（根居中、左右双向展开，高度直接砍半）并收紧 `levelGap: 64` / `siblingGap: 4`；层级可做到 `####`（4~5 层：章→节→组→要点），**叶子越少整图越矮**（树高 ≈ 叶子行数 × 行高）。
- **按章配色（2026-12-29 定稿）**：frontmatter 写 `colorDepth: 2`（根为第 1 层、章为第 2 层）+ 11 色 `color` 调色板，**同一章的章节点与全部子节点共用一色**（卡片边框/连线/折叠点同色），全图不再是 10 色轮换碎彩；色板用下方「做新选题」里的 11 色；换大纲/改章节后要核对各章取色互不重复（markmap 按节点 id 哈希取色，调色板长度 11 时第 84 集 8 章恰好 8 色；撞色就调色板长度或换色）。
- **镜头**：全图固定 + 推近聚焦；只做推近/拉远，**不淡入淡出、非焦点分支不变淡**（所有卡片始终全彩）。
- **笔迹不淡出**：画完保留到片尾；最后回全景时是一张「批注版全图」。
- **关键词级标注 `kw`（2026-12-28 定稿）**：`circle`/`underline`/`highlight`/`strike` 可加 `"kw": "重点字"`，笔迹只落在这个子串的逐字包围盒上（由 `measure.mjs` 导出的 `glyphs` 算），**圈只圈重点字，不整张卡乱圈**；全片 `circle` 数量要克制（约每 3~4 句 1 个），其余用关键词级 `underline`/`highlight` 混搭。
- **音频默认纯人声（2026-12-28 定稿，以后都这样）**：**不加 BGM、不加笔迹音效**。`storyboard.audio` 默认 `{"bgm": false, "sfx": false}`，`make_mix.py` 缺省也按关闭处理，`mix.wav` = 人声双声道。除非用户明确要，别再开 `bgm`/`sfx`。
- **配音来源（2026-12-29 校正）**：成片配音由用户自己录制提供，固定是「整段 MP3 + 配套 SRT」放项目 `source/`；跑 `python3 srt_to_timing.py` 一条命令生成 `video/script.json` + `video/timing.json`，并把 MP3 转成 `assets/audio/demo_tts.wav`（48k 单声道 16bit）。每条 SRT cue = 一个 clause，按句末标点（。？！）归并成句；SRT 支持 UTF-8 / UTF-8 BOM / GBK。`make_tts.py` 只是还没录音时打草稿用的可选工具，不是主线。
- **人手笔速**：按屏幕像素自动算（画圈 ~800px/s、划线 ~700、荧光笔 ~1100、大括号/箭头/符号 ~760、手写 0.28s/字），单笔 0.3~1.9s，镜头推得越近画得越慢。
- **标注 10 种混搭**（详见 `references/storyboard-schema.md`；`circle/underline/highlight/strike` 均支持 `kw` 关键词级落点）：

| kind | 画什么 | 语义 / 用法 |
|---|---|---|
| `circle` | 手绘红圈；带 `kw` 时只圈那几个重点字（首选） | 关键数字、专有名词、核心短词 |
| `underline` | 双道波浪下划线；带 `kw` 只划关键词 | 关键词、对照短句 |
| `highlight` | 荧光笔黄条横扫（带 `kw` 只刷关键词，multiply 压字不挡字） | 金句、公式、核心结论 |
| `mark` | 手绘符号 `shape:"cross"` 红 ✗ / `"check"` 绿 ✓ / `"star"` 金 ★，贴卡片右上角 | ✗ 否定不赔；✓ 肯定做法；★ 核心重点 |
| `num` | 手绘小圈 + 手写数字 1/2/3 | 并列要点 |
| `label` | 手写红字（白描边打底） | 短语归纳 |
| `brace` | 大括号归并多张卡片，`side:"left"|"right"`，可带 `text` 标签（如左侧括三个章节「三层」、右侧括两条叶子「都免责」） | 归类 / 归纳 |
| `arrow` | 两节点间手绘弯箭头，`from`/`to`/`fromSide`/`toSide`/`bow` | 因果、递进、推导（如 11→12、式子→结果） |
| `strike` | 一笔横穿卡片文字（带 `kw` 只划掉关键词） | 划掉错误认知（如 「"确诊就赔"」） |
| `sticky` | 便签气泡（黄纸、微旋转、带指向小尾巴，落笔写字） | 重点提醒、口诀（如「三件事」「缺一不可」「先看条款」） |

- **字幕条**：`storyboard.subtitles` 开启后按分句（clause）硬切字幕，底部居中深色圆角条白字；开启时取景框自动给底部留白，避免压住焦点内容。
- **资质名片（2026-12-29 定稿，默认常驻）**：每集**左下角常驻**经纪人资质名片（不随相机缩放/移动），样式与字幕条同色系——深色半透明圆角块 `rgba(28,30,38,0.84)`、1.5px 琥珀金描边、左侧 3px 金渐变竖条，三行：`林文韬 · 保险经纪`（25px 白 + 19px 灰）/ `明亚保险经纪有限公司湖南分公司`（17px 灰）/ `执业证号 26050043011180062023004176`（15px 灰），整块约 341×99px，左 40px、底 34px 与字幕条底边对齐。**不放左上角**（顶部取景只留 40px 余量，卡片常顶到画面边，必压字）；底部 129px 是字幕留出的安全带，名片落在这里不挡当前焦点节点（最宽两行字幕 x≈480 起，与名片右侧 x≈381 留 ~99px 空隙）。不写单行（单行会拉到 500px+ 撞字幕）。storyboard 顶层 `badge` 可改字段或 `false` 关闭；`build_timeline.mjs` 会给 `view.bottom` 按名片高度自动补足（约 146px）避免压内容。
- **混音（默认纯人声）**：`make_mix.py` 读 `timeline.json` 的 `meta.audioCfg` 生成 `assets/audio/mix.wav`；默认 `bgm:false, sfx:false`，输出就是人声（48k 立体声同相）。需要时才在 storyboard 里显式设 `true` 或临时传 `--bgm/--sfx`（旧版有程序化 lo-fi BGM 与铅笔/荧光笔/便签音效，保留但不默认启用）。
- **体量参考**：64.5 秒片 ≈ 9 句口播（240~280 字）、64 个节点、10 个镜头、31 条笔迹、22 条分句字幕。
- **配色/字体**：红墨 `#E0413A`、高亮 `#FFDD3C`（opacity 0.78）、绿勾 `#1E9E5A`、金星 `#EFA51C`、便签纸 `#FFF3B0` / 边 `#E3C55C` / 字 `#3F3324`、手写体 `"Hannotate SC","HanziPen SC","Kaiti SC","STKaiti",cursive` bold、字幕 `"PingFang SC"` 600 42px。

## 环境前提

**macOS 与 Windows 都支持**（2026-12-29 起）。必需：Node ≥20（实测 22）、正式版 Google Chrome（脚本统一 `chromium.launch({ channel: 'chrome' })`，不要 Chromium/Edge）、ffmpeg + ffprobe、python3 + numpy。字体：macOS 用系统自带 Hannotate SC（个别机器要在「字体册」下载）+ PingFang SC；Windows 用系统自带楷体 KaiTi（手写体回退）+ 微软雅黑（字幕/名片）。占位 TTS（可选）：mac `say -v Tingting`，Windows PowerShell System.Speech 中文语音包——真人配音 MP3+SRT 主线完全不需要 TTS。换机器先跑 `node scripts/check_env.mjs` 逐项自检。依赖已锁定 `assets/package-lock.json`（`@markmap/cli 1.2.1` + `playwright 1.59.1`，用 `npm ci` 装）。Windows 细节见 `references/cross-platform.md`。

## 项目结构

脚本假定**在 `<项目>/tools` 下执行**，项目根 = `..`：

```
项目/
├── source/                      # 用户提供的配音原件（03-配音.mp3 + 03-配音.srt）
├── outline.md                  # cards 主题大纲（markmap 输入）
├── dist/mindmap.html           # 交互导图（离线）
├── dist/导图全览.png
├── dist/样片_xxx.mp4
├── assets/audio/{demo_tts.wav, mix.wav}
├── video/{script,timing,storyboard,layout,timeline}.json
├── video/player_core.js  video/player.html
└── tools/{measure,build_timeline,build_player,preview,render,shot_overview}.mjs,
        srt_to_timing.py, make_tts.py, make_mix.py, package.json, package-lock.json, node_modules
```

## 快速开始（空项目或重跑样片）

```bash
SKILL="<本 skill 目录>"
PROJ="<项目目录>"
node "$SKILL/scripts/scaffold.mjs" "$PROJ" --example   # 建目录+拷脚本（mac/win 通用；--example 附带模板）
cd "$PROJ/tools" && npm ci      # 按 package-lock.json 装锁死版本

# ① 导图：outline.md → HTML + 坐标
./node_modules/.bin/markmap ../outline.md -o ../dist/mindmap.html --no-open
node measure.mjs                 # DOM 实测卡片坐标 → video/layout.json

# ② 配音：用户录好的 mp3 + srt 放 ../source/，一条命令出时间轴
python3 srt_to_timing.py         # → script.json + timing.json + assets/audio/demo_tts.wav
#（没录音打草稿时才用 python3 make_tts.py，按 script.json 合成占位配音）

node build_timeline.mjs          # → timeline.json（必须 warnings 0；含字幕）
node build_player.mjs            # → video/player.html
python3 make_mix.py              # → assets/audio/mix.wav（默认纯人声，无 BGM/音效）
node preview.mjs 12.2 29.15 33.5 42.4 52.4 56.3 60.4 63.5   # 抽帧到 video/qa/ 用 Read 看图自检
# 自检通过后整片渲染：
rm -rf ../video/frames && node render.mjs        # 1934 帧 ≈ 2.5 分钟
ffmpeg -y -framerate 30 -i ../video/frames/f_%05d.png -i ../assets/audio/mix.wav \
  -c:v libx264 -preset slow -crf 16 -pix_fmt yuv420p -profile:v high -level 4.1 \
  -c:a aac -b:a 192k -ar 48000 -af apad -shortest -movflags +faststart "../dist/样片_重疾险三层_讲解.mp4"
node shot_overview.mjs           # → dist/导图全览.png
rm -rf ../video/frames ../video/qa ../video/render.log ../assets/audio/_tmp
```


长片（>2000 帧，如整集 10 分钟+）用分块并行渲染，避免 10GB 磁盘存不下全部 PNG：

```bash
python3 render_chunks.py --workers 3 --chunk 1500     # 每块 render→x264 编码→删帧，最后 concat 出 video/video_only.mp4
```

完整参数、换真人录音、音频开关见 `references/workflow.md`。

## 做新选题的步骤

1. **提炼 outline.md**：读文章成稿，中心句做 `#`，7 个以内 `##` 章节；章节下用 `###` 节、`####` 小组、`-` 列表到叶子，层级做到 4~5 层（根→章→节→组→叶）。**别把所有要点平铺在一层**——markmap 树高 ≈ 叶子行数 × 行高，平铺会把导图拉成细长竖条；能提成小标题的句子就提成 `###/####` 父节点，零碎并列项合并，控制叶子数。每节点短句 4~16 字；短片 50~70 节点，长文（10 分钟+、>90 节点）frontmatter 用双向排版：
   ```yaml
   ---
   markmap:
     theme: cards
     layout: two-sided     # 根居中、左右两翼按叶子数自动平衡；长导图必开
     levelGap: 64          # 横向层间距（默认 80）
     siblingGap: 4         # 纵向行间距（默认 5；越小越矮）
     wrapWidth: 260        # 单卡片最大宽（默认 0 不折行）
     colorDepth: 2         # 按章上色：根=1 层、章=2 层，章内全部同色（默认 0=按叶子哈希碎彩）
     color:                # 11 色板（按章取色、避开撞色；见下方说明）
       - "#3E7BD6"
       - "#E17A2D"
       - "#2E9E6B"
       - "#D1474B"
       - "#8A5AD6"
       - "#B58B2E"
       - "#D4579B"
       - "#2D97A8"
       - "#6E8F35"
       - "#5C6FB8"
       - "#A66A45"
   ---
   ```
   （markmap 新版选项名是 `wrapWidth/levelGap/siblingGap/layout/colorDepth/color`；旧的 `maxWidth/spacingVertical/colorFreezeLevel` 写法不生效。第 84 集实测：单向右展开 156 节点 1154×4565 → 加深层级 + two-sided 173 节点 2377×2328，全图适配缩放 0.199→0.446；再修 P0 + 按章配色后 173 节点 2377×2403（8 章，左右 90:82，0 折行卡，全图 zoom 0.372），8 章取到 8 个不同色号。）
   - **写大纲时的内容预检**：小标题里的数字必须等于它的子节点数（第 84 集「三个照搬坑」下挂了 4 条，转正前一并改成「四个照搬坑」）；同一结论别在两章重复挂叶子（如「别在重疾险里附加身故」和「身故责任：不加」只留一处）；章数多时把「收尾金句 / 行动号召」单独成章（如第 84 集「八、最后叮嘱」），别混在上一章的长清单里。
2. **生成 HTML + 量坐标**：`markmap ...` → `node measure.mjs`（节点数/文字与 outline 不一致会直接报错，先修 outline）。
3. **配音 + 时间轴（用户提供 mp3 + srt）**：把用户录好的整段配音 `*.mp3` 和配套 `*.srt` 放进 `source/`，在 `tools/` 下跑 `python3 srt_to_timing.py`（或 `python3 srt_to_timing.py <srt> <mp3> --voice 鹿哥`）。它自动：每条 SRT cue 当 1 个 clause → 句末标点（。？！）归并成句 → 写 `video/script.json` + `video/timing.json` → ffmpeg 转 48k 单声道 `assets/audio/demo_tts.wav`。口播文案口径（用户会照稿录）：比例写“百分之八十”类正式中文百分比；不写“以条款为准”类兜底句；年份用中文读法。还没录音时，才用 `script.json`（voice/rate/sentences+clauses）+ `python3 make_tts.py` 合成占位配音打草稿。
4. **设计 storyboard.json**：
   - 镜头：`{t:0}` 全景 → 每章一个子树推近 `fit=[该章所有节点 index]` → 中段插一次全景回顾 → 片尾 `{endMinus:1.6}` 回全景。切镜提前 0.2~0.3s 起笔，`dur` 0.85~1.25。
   - 笔迹：每句至少 1 处，落点跟关键词走；10 种标注按语义混搭（见上表 & schema 里的「语义搭配建议」）：金句 highlight、并列 num、否定 mark cross、肯定 mark check、核心 mark star、概念 circle、对照 underline、归类 brace、因果 arrow、划掉错误 strike、提醒 sticky、短语 label。
   - 顶部开关：`"subtitles": {"enabled": true, "size": 42, "bottom": 34}`、`"audio": {"bgm": false, "sfx": false}`；资质名片不写也默认开启（要换文案才写 `"badge": {"name": "...", "role": "...", "org": "...", "license_no": "..."}`，关闭写 `"badge": false`）。
   - 标注落点：圈只圈重点字——写 `kw`（如 `add("circle", at, 12, kw="20 块")`），不要整卡乱圈；`underline/highlight` 同理尽量带 `kw`。
   - 新标注会自动把所属镜头取景框撑开（sticky/brace/arrow/label 的 extraBox 并入 fit），避免写到画外。
   - 全部字段/默认尺寸/自动时长/语义搭配表见 `references/storyboard-schema.md`；示例直接看 `assets/example/storyboard.json`。
5. **时间轴 + 抽帧自检**：`node build_timeline.mjs` 打印镜头/笔迹清单和 WARN——`WARN 重叠`（前一条没画完下一条就起笔）和 `WARN 跨镜头`（下一镜头开始了这条还没画完）必须清零；再 `build_player.mjs` + `preview.mjs <关键时刻>`，用 Read 逐张看图。
6. **QA 清单**：
   - 圆/序号/叉/勾/星贴着卡片但没压到邻行、没盖住文字；叉勾星落在卡片右上角留白处；箭头不穿卡片、头指对目标；大括号两端对齐第一张/最后一张卡片、标签不压字；删除线横穿文字居中；便签不压别的卡片、尾巴指向目标；
   - 荧光条压住整张卡片、文字仍清晰；手写标注完整、不出画；
   - 每条笔迹在镜头切换前画完；节点不变淡；片尾全景能看到累积的全部批注（含便签/大字括号）；
   - 字幕条与口播分句对齐、不压焦点内容、字不换行溢出；
   - 左下角资质名片：姓名/机构/执业证号逐字正确（本名 林文韬，不用林见鹿）、底边与字幕条对齐、不与最长两行字幕相撞、不压当前焦点节点（应落在取景安全带以下）；
   - 混音：默认纯人声——`ffprobe` 看 2 声道；`ffmpeg -af ebur128` true peak < -1 dBFS、无削波；确认为无人声外音轨（无 BGM/音效）；
   - 成片 `ffprobe`：1920×1080 / 30fps / 时长 ≈ `timing.total + 1.1`。
7. **交付**：MP4 与 PNG 用 `<RichMediaCard>{"refs":["<绝对路径>"]}</RichMediaCard>`（图片、视频分开标签）；`mindmap.html` 与 `README.md` 用 `present_files`；所有产物放用户项目目录（本机）。

## 换配音 / 重录（标准路径：mp3 + srt）

把新配音 `*.mp3` + 配套 `*.srt` 放进 `source/`（覆盖旧的），在 `tools/` 下重跑 `python3 srt_to_timing.py` → 生成新的 `script.json` + `timing.json` + `demo_tts.wav`；再从 `build_timeline.mjs → build_player.mjs → make_mix.py → preview/render` 重跑即可（storyboard 里的句子索引/`frac` 会跟着新 timing 走；句子数/分句数变了要核对 storyboard 的 `at` 锚点）。

## 出问题先看

`references/pitfalls.md`：Chrome channel、shadow DOM / 工具栏、cards 几何、两层 overlay（ink multiply + UI normal）、便签 clip、字幕留白、箭头 sides/bow、TTS 尾静音、混音电平、清理临时帧等。

## 后续可继续加的方向

- 对勾/叉号/星星之外的符号（？、！、感叹号）、虚线框、放大镜圈局部
- 逐词下划（需要 textRect 词级坐标）
- 字幕样式预设（描边白字/纯字幕条/中英双语）、字幕关键词变色
- 资质名片的位置/版式扩展（当前定稿：左下角三行常驻；未定稿前不要改位置）
- （可选，默认关）多套 BGM 风格与笔迹音效——用户已定稿以后默认不要
- 章节角标、进度条、片头片尾小标题
- 把某个选题的 `outline.md + script.json + storyboard.json` 存成新模板

## 随附资源

- `scripts/scaffold.mjs`：一键铺项目目录（跨平台；`scaffold.sh` 是 mac 薄封装）
- `scripts/check_env.mjs`：环境自检（mac/win 通用；`check_env.sh` 是 mac 薄封装）
- `scripts/srt_to_timing.py`：**真人配音 mp3 + srt → script.json + timing.json + demo_tts.wav**（主线）
- `scripts/{measure,build_timeline,build_player,preview,render,shot_overview}.mjs`、`make_tts.py`（可选占位配音）、`make_mix.py`、`render_chunks.py`、`player_core.js`：运行时脚本（scaffold 会拷进项目）
- `assets/package.json`：npm 依赖（`@markmap/cli ^1.2.1`、`playwright ^1.59.1`）
- `assets/example/`：已验证的 v4 样片模板（`outline.md`、`script.json`、`storyboard.json`）
- `references/storyboard-schema.md`、`references/workflow.md`、`references/pitfalls.md`、`references/cross-platform.md`（Windows 安装/命令对照）