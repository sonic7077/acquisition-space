# 踩坑清单（排查时先看这里）

## 渲染 / 浏览器
- **必须 `chromium.launch({ channel: 'chrome' })`**：playwright 自带 chromium 缓存版本常与 npm 包期望版本不一致（报 executable doesn't exist）。用本机 `/Applications/Google Chrome.app` 最稳；没装 Chrome 才 `npx playwright install chromium` 并把各脚本的 `channel` 去掉。
- 截图/渲染用 `deviceScaleFactor: 1`，viewport 1920×1080；全览图 `shot_overview.mjs` 用 2x。
- player_core 初始化完即置 `window.__ready=true`；preview/render 打开页面后已各等 700/800ms 再开始截图，手写字体是系统字体无需额外等加载。

## markmap DOM
- `markmap-view` 是自定义元素，内容都在 **shadowRoot** 里：`mv.shadowRoot.querySelector('svg')`，顶层 `<g>` 的 transform 由 player 直接覆写做相机（`translate(AX-cx*z, AY-cy*z) scale(z)`；`AX/AY` 是可用区中心，有字幕时不是屏幕中心），手绘层 `#inkLayer` 和便签层 `#stickyLayer` 施加同一个 transform。
- 工具栏 `.markmap-toolbar` 也在 shadowRoot 里：player 往 shadowRoot append `<style>.markmap-toolbar{display:none!important}</style>`；截全览图同理（见 `shot_overview.mjs`）。
- `g[data-node-id]` 里还混有 `data-key="edge:..."` 的边节点，量测时要过滤；节点顺序与 outline 顺序一致（measure.mjs 有 COUNT MISMATCH / TEXT DIFF 校验）。
- cards 主题每个节点组 DOM：第一个 `:scope > rect` 是卡片（高 32、rx 8），有子节点时第二个 `<rect>` 是折叠圆点（toggleRect，宽 10）；`<text>` 在卡片内偏移。行距只有 ~37（卡片 32 + 3 gap），所以圆圈的 `padY` 只能 1.5~2.3，波浪线画在卡片底边下 5.5px，否则压邻行。
- 常用主题：`theme: cards`（一块一块的圆角边框卡片，按分支上色）。不要用 classic（无边框细字）。
- 新版 markmap（@markmap/cli 1.2.1 内置）选项名与老文档不同：`wrapWidth / levelGap / siblingGap / layout / fitPadding / colorDepth / color / duration / direction`；`maxWidth`、`spacingVertical`、`spacingHorizontal`、`colorFreezeLevel` 写了也不生效。`layout: two-sided` 只有根节点 ≥2 个子节点才分翼；左右翼各自排版，根节点不一定正好在整图正中（会略偏上/偏下，属正常）。
- **按章配色靠 `colorDepth: 2`（根为第 1 层、章为第 2 层）**：默认 `colorDepth: 0` 按叶子 id 哈希，颜色是 10 色碎彩；写 2 后整章同色。选色号是 `hash(节点id) % 调色板长度`，和章节顺序无关——调色板长度不同，8 章可能撞成 4 色（第 84 集 10 色只出 4 色、11 色正好 8 色）；换大纲后核对各章 `rect[stroke]` 是否互不重复。根节点也可能和某一章撞同色（第 84 集根 = 六章同色），不碍读；介意可后处理给 `g[data-node-id="root"]` 单独描边色。
- 导图太长先别缩字号：先加深层级（`###/####` 分组）+ 合并零碎叶子（叶子数决定树高）+ 开 `layout: two-sided` + `siblingGap: 4`。
- 取景框用 `cardRect`（不是 textRect），并且 fit 列表要把该子树的全部节点（含子节点）列全，否则推近后兄弟节点可能贴边被裁。outline 新增叶子后要检查结尾镜头的 fit 是否漏了它。

## 两层 overlay / 字幕
- **v4 拆成两层**：`#penOverlay` 仍是 `mix-blend-mode:multiply`（红笔迹/荧光笔都在这里，荧光黄压字不挡字）；**便签和画笔光标放 `#uiOverlay`（normal，z-index 10000）**，因为便签是不透明黄纸，放 multiply 层会被底图透出来、颜色发脏。荧光笔 `highlight` 仍走 ink 层 multiply。
- 字幕条是独立的 HTML `div#subtitleBar`（z-index 100001，normal），不跟相机缩放、不参与 multiply；`__seek` 里按 `timeline.subtitles` 的 `[t0,t1)` 硬切显隐，**不加 CSS transition**（不做淡入淡出）。
- 字幕条开启后 `timeline.meta.view.bottom` 自动加到约 129px，镜头 pose 的 `(AX, AY)` 用可用区中心 `(left+(W-l-r)/2, top+(H-t-b)/2)`；如果播放器还按 `H/2` 投影，画面会整体偏下被字幕压。改过字幕大小/底部距离后要重跑 `build_timeline`。
- 字幕开启后，由于镜头多为宽度受限（zoom=2.05 左右），上下会露出更多非焦点分支，字幕会盖住底部 1~2 行非焦点卡片——这是正常现象，只要焦点节点在可用区里即可；觉得碍眼就把该镜头 fit 再收紧或把字幕字号调小。
- **资质名片 `div#certBadge`（2026-12-29 起默认常驻）**：固定左下角（left 40 / bottom 34，341×99px），和字幕条同一底部安全带、底边对齐；字幕条居中，最长两行字幕左缘约 x=480，名片右缘约 x=381，留 ~99px 空隙。`view.bottom` 由 build_timeline 自动按名片高度补到约 146px（焦点区底线 y≈934，名片顶 y≈947），所以**别把名片改成顶部/右上角**——顶部只留 40px，卡片常顶到画面上沿必压字。名片不写单行（单行 500px+ 会撞字幕），三行窄块才安全；不随相机动，也不参与 multiply。

## 画笔（player_core.js / build_timeline.mjs）
- **不做淡入淡出**：非焦点节点不变淡（applyCamera 只设 transform）；笔迹 `hide=null`，画完保留到片尾（片尾全景 = 批注版全图）。`opacity` 只在 `t<t0` 时 0、`t>=t0` 时 1 硬切，没有过渡。
- **overlay 设 `mix-blend-mode: multiply`**：荧光笔 `highlight` 用半透明黄 `#FFDD3C`（stroke-opacity 0.78，条宽 18）+ multiply，压在白卡片上变黄、压黑字仍黑，不挡字。
- **手写序号 `num`**：小圈用 path 手绘，数字必须用 `Hannotate SC` 字体（player 里 `text-anchor:middle` + clip 从左到右写出，先画圈（前 52%）再写字（后 52%））。
- 手写批注 `label`：`font-family:"Hannotate SC","HanziPen SC","Kaiti SC","STKaiti",cursive`，`font-weight:700`，**v4 起加白描边打底**（stroke #fff 5px, paint-order:stroke, opacity .88），压在线条上也看得清；clipPath 矩形宽度随进度增长实现“写到哪显到哪”；`brace` 带 `text` 时同样有白描边、`text-anchor` 按 side 取 start/end（左侧括号要 end 才能从尖角往左写）。
- 叉号 `mark cross` 贴卡片右上角外侧 `(右边+10, 顶+2)`；对勾 check 绿 `#1E9E5A`、星 star 金 `#EFA51C` 同一位置（`size` 默认 9.5 / 10.5）。分支卡右侧到子卡之间有 ~80 世界像素空档，放得下；贴在叶子上更宽敞。**星星用一笔画五角星（外顶点隔点连线）**，不要画 5 条辐条。
- **大括号 `brace`**：几何 `xa=并集框外侧9px → xs=脊线再9px → xt=尖角再9px`；程序拼 cubic 圆角 + 两段 quad 尖角，采样成折线；带 `text` 时**先画括号（pathDur）再写字（textDur）**，时长拆开存 `pathDur/textDur`，player 里画笔也跟着先走路径再走字。`side:"left"` 适合括同一列章节（tip 朝左，标签 anchor=end），`side:"right"` 适合括叶子或右侧对照。
- **箭头 `arrow`**：必须给 `from`/`to`（不是 `targets`）。相邻同宽卡片竖排时（间隙仅 5px）自动 sides 会走 bottom→top 变成夹缝小箭头——要用 `fromSide:"right", toSide:"right", bow:42` 从右侧绕。自动 sides 判据 `|dx| ≥ |dy|×1.15` 走左右边，否则走上下边。`bow` 正方向 = 行进方向顺时针 90°。箭头三笔：杆 + 左翼 + 右翼（翼从尖端往回画，笔最后停在尖端）。
- **删除线 `strike`**：一笔过卡片中线（x 左-7 到右+8），斜率 ±1.5% + 手抖；宽 3.2（推近 2.5 倍时约 8px，够粗但别再加宽）。
- **便签 `sticky`**：字段存在 timeline 里的有 `box/lines/lineH/size/padX/padY/tail/rotate/x/y/charCount/paperColor/plus/inkColor/popDur/textDur`；**`charCount` 千万别在 timeline 输出时 strip 掉**（曾 strip 导致 clip 宽度和画笔坐标全 NaN）。player 里便签纸（阴影+尾巴+纸）放 `stickyG` 包成 `<g>` 做 0.86→1 回弹缩放（0.16s，**不淡入**），文字按行 clip 从左到右写；每行字 clip 的 y 带高度 1.6×size，-2° 旋转也不会裁到字。便签盒 + 尾巴会并入镜头 extraBox。
- **extraBox**：`label`、`sticky`、`brace`、`arrow`、`mark` 都会给 `extraBox`，`build_timeline` 把非 `all` 镜头的 extraBox 并入 `fit` 重新算 pose；不加的话大括号标签/便签会被取景框裁掉。
- 笔速按屏幕像素算：`du = clamp(base + 世界长度×zoom/speed, min, max)`，所以同样大小的圈在 overview（zoom 0.57）画得快（显式 `dur` 可覆盖），推近后自动变慢（~1.0~1.9s），像人手。
- 笔迹重叠/跨镜头校验在 `build_timeline.mjs` 末尾：警告打印 `[WARN 重叠]` / `[WARN 跨镜头]`，必须清零。常见修法：把后一条的 `frac` 往后挪（或前一条提前/缩短），带字的笔迹尤其吃时间（0.28s/字）。
- 标注文字里的 `≠`、`×` 等在 Hannotate SC 下正常渲染；带空格会按字算时长，能省则省。
- `poseAt` 缩放用对数插值：`Math.exp(Math.log(prev.zoom)*(1-e)+Math.log(cur.zoom)*e)`，别写成 `Math.exp(prev.zoom + …)`（会炸成 0/NaN，画面全空）。

## 混音（make_mix.py）
- 依赖 numpy（本机 2.5.5 可用）；无 scipy，滤波用 `np.fft.rfft` 做 log 频率高斯带通。
- 输入 `assets/audio/demo_tts.wav`（48k 单声道 16bit）+ `video/timeline.json`；输出 `assets/audio/mix.wav`（48k 立体声 16bit）；ffmpeg 合成时 **`-i ../assets/audio/mix.wav`**。
- 时长取 `timeline.meta.videoDuration`（`timing.total + 1.1`），人声不足补零；ffmpeg 仍加 `-af apad -shortest`。
- 电平基线：BGM 目标 RMS = `voice_rms × 0.155 × bgmGain`（本次约 0.021，句间 RMS ~0.023、-33 dBFS），人声包络平滑后乘 `1−0.58×env` 闪避（说话时 BGM 基本降到 ~0.42×）；BGM 首 0.45s 淡入、尾 1.5s 淡出。成片 `ebur128` 应 ≈ **-16.3 LUFS**、true peak ≈ **-3.5 dBFS**；峰值 >0.985 会自动整体限幅。
- 音效按 `strokes` 逐条合成：铅笔（白噪带通 3.3k + 13~17Hz 颗粒包络）、荧光笔（1.7k 带通 + 1.08k 颤音啸叫）、便签开头加“啵”（215→92Hz 下滑 95ms）。峰值相对 voice_peak 取 0.08~0.14，听感是“有但压不住人声”；嫌小加 `--sfx 1.4`。**修改 timeline 后必须重跑 make_mix.py**（音效时间跟着笔迹走）。
- BGM 是程序化 82BPM 8 小节循环（Cmaj7-Am7-Fmaj7-G6 ×2，pad+拇指琴+软贝斯+沙锤+rim），`tile` 用 0.30s 等功率交叉淡入淡出拼接循环；换风格改 `synth_bgm` 里的 chords/melody/roots 即可。

## TTS / 时间轴
- `say --data-format=LEI16@48000` 产出 48k 单声道 16bit wav，可直接用 `wave` 拼接。每个 clause 单独合成再拼静音，clause 的 start/end 天然精确。
- `TAIL=2.50` 是片尾留白；最后一条便签/手写别超过 `endMinus 1.6` 的镜头切换点（本次片尾 sticky 59.69→61.15，镜头 61.77）。
- 换真人录音后只需替换 wav + 重出同 schema 的 `timing.json`，`build_timeline → build_player → make_mix → preview → render` 原样跑。

## 成片与清理
- ffmpeg 参数：`-framerate 30 -i ../video/frames/f_%05d.png -i ../assets/audio/mix.wav -c:v libx264 -preset slow -crf 16 -pix_fmt yuv420p -profile:v high -level 4.1 -c:a aac -b:a 192k -ar 48000 -af apad -shortest -movflags +faststart`。
- 全色卡片 + 荧光笔 + BGM/音效的 v4 成片约 16.6MB/64.5s（立体声 192k）；嫌大先降 crf 到 18~20，别改分辨率。
- `video/frames/`（1934 张 PNG，几百 MB）、`video/qa/`、`video/qa_mp4/`、`video/render.log`、`assets/audio/_tmp/` 都是临时产物，交付前删掉。
- 若重新截了 `dist/导图全览.png`，记得先隐藏 shadowRoot 里的工具栏，不然右下角会带工具条。
## 跨平台（macOS / Windows）与真人配音（2026-12-29）
- **真人配音是主线（MP3 + SRT）**：用户自己录好整段配音，`source/` 放 `*.mp3` + 配套 `*.srt`，`python3 srt_to_timing.py` 一条命令生成 `script.json` + `timing.json` + `assets/audio/demo_tts.wav`。不要把 `make_tts.py` 当必跑步骤——它只是没录音时打草稿的可选工具。
- **SRT 解析**：每条 cue = 一个 clause，按 cue 结尾标点（。？！!?）归并成句；Windows 导出的 SRT 可能是 GBK/ANSI 或 UTF-8 BOM，脚本已按 utf-8-sig → utf-8 → gb18030 依次解码，CRLF 也兼容。SRT 句子数/分句数变了，storyboard 的 `at`（句序号 + frac）要重新核对。
- **Windows 下 `file://` 不能用字符串拼**：`'file://' + path.join(...)` 在 Windows 变成 `file://C:\...`，Playwright 打不开。4 个脚本（measure / preview / render / shot_overview）已统一改成 `pathToFileURL(...).href`。
- **Windows 字体回退**：手写体字体栈加 `"KaiTi","SimKai","Microsoft YaHei"`（命中系统楷体），字幕/名片加 `"Noto Sans CJK SC"`（命中微软雅黑）。效果比 mac 手札体略「正」，不丢字、不换行错位。
- **Windows 占位 TTS（可选）**：`make_tts.py` 走 `powershell.exe -File _win_tts.ps1`，用 System.Speech 自动挑 zh 语音包（Xiaoxiao/Huihui/…），文本用 UTF-8 base64 传参避开命令行编码坑；无中文语音包会明确报 `NO_ZH_VOICE`。真人 mp3+srt 主线不需要它。
- **scaffold / check_env 跨平台版**：`scripts/scaffold.mjs` 与 `scripts/check_env.mjs` 是通用入口（Node），`.sh` 只是 mac 薄封装；Windows 下 `python3` 写 `py -3` 或 `python`，markmap 可执行文件是 `.\node_modules\.bin\markmap.cmd`。
- **路径**：Windows 项目放短路径（如 `D:\ep85`），避免逐帧 PNG 路径触到 260 字符上限；带空格/中文的路径本身没问题。
