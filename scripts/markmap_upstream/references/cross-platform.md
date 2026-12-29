# 跨平台说明（macOS / Windows）

2026-12-29 起 skill 同时支持 macOS 与 Windows。主流程完全一致：**outline.md → markmap HTML + measure → 你提供的配音 MP3+SRT → srt_to_timing.py → storyboard → build_timeline/build_player/make_mix → preview → render → ffmpeg 成片**。

## 1. 两边都要装的 5 样

| 组件 | macOS | Windows |
|---|---|---|
| Node.js ≥ 20（实测 22） | `brew install node@22` 或官网安装包 | `winget install OpenJS.NodeJS.LTS` 或官网 LTS 安装包 |
| Google Chrome（正式版） | 装到 `/Applications/Google Chrome.app` | `winget install Google.Chrome` |
| ffmpeg + ffprobe | `brew install ffmpeg` | `winget install Gyan.FFmpeg`（或 `choco install ffmpeg`），装完重开终端 |
| Python 3 + numpy | `brew install python@3` → `pip3 install numpy` | python.org 装 Python 3（勾 Add python.exe to PATH）→ `py -3 -m pip install numpy` |
| 字体 | 系统自带 PingFang SC；Hannotate SC 若缺到「字体册」点下载 | 系统自带 微软雅黑 + 楷体（KaiTi）；手写体自动回退楷体 |

> 装完运行 `node scripts/check_env.mjs`（mac 也可 `bash scripts/check_env.sh`），全 `[OK]` 再开工。

## 2. 命令对照（在 `<项目>/tools` 下）

| 用途 | macOS / bash | Windows PowerShell |
|---|---|---|
| 环境自检 | `node ../../<skill>/scripts/check_env.mjs` | `node ..\..\<skill>\scripts\check_env.mjs` |
| 建项目 | `node <skill>/scripts/scaffold.mjs ~/ep85 --example` | `node <skill>\scripts\scaffold.mjs D:\ep85 --example` |
| 装依赖 | `npm ci` | `npm ci` |
| 生成导图 | `./node_modules/.bin/markmap ../outline.md -o ../dist/mindmap.html --no-open` | `.\node_modules\.bin\markmap.cmd ..\outline.md -o ..\dist\mindmap.html --no-open` |
| 量坐标 | `node measure.mjs` | `node measure.mjs` |
| 配音→时间轴 | `python3 srt_to_timing.py` | `py -3 srt_to_timing.py`（或 `python srt_to_timing.py`） |
| 其余脚本 | `node build_timeline.mjs` 等 | 完全一样 |
| 清临时帧 | `rm -rf ../video/frames ../video/qa` | `Remove-Item -Recurse -Force ..\video\frames, ..\video\qa` |
| 打开抽帧目录 | `open ../video/qa` | `explorer ..\video\qa` |

`python3` 只是命令名：Windows 上通常用 `py -3` 或 `python`，脚本内部全部用 `os.path` / `pathlib`，不依赖斜杠方向。`render_chunks.py` 里调用 `node`、`ffmpeg`，只要它们进了 PATH 即可。

## 3. Windows 专属注意

- **路径**：项目放在短路径（如 `D:\ep85`）最稳，别放很深的中文长目录——逐帧 PNG 路径过长可能触发 260 字符限制。含空格/中文的路径本身没问题。
- **字体**：手写标注字体栈是 `Hannotate SC → HanziPen SC → Kaiti SC → STKaiti → KaiTi → SimKai → Microsoft YaHei`；Windows 命中「楷体 KaiTi」，手写味比 mac 手札体弱一点但可读、不丢字。字幕/名片命中微软雅黑。若机器没有楷体（少见），会回退微软雅黑。
- **占位 TTS（可选）**：`python3 make_tts.py` 在 Windows 走 PowerShell `System.Speech`，自动挑已装的中文语音包（Xiaoxiao/Huihui/Yaoyao/Kangkang…），输出 48k 单声道 16bit wav。没有中文语音包时，设置 → 时间和语言 → 语音 → 添加「中文(简体)」。**真人配音 MP3 + SRT 主线不用它。**
- **SRT 编码**：Windows 上导出的 SRT 可能是 GBK/ANSI 或带 BOM 的 UTF-8，`srt_to_timing.py` 三种都能读；CRLF 换行也兼容。
- **PowerShell 执行策略**：脚本里只临时调用 `powershell.exe -ExecutionPolicy Bypass`，不需要改系统策略。
- **Playwright**：`chromium.launch({ channel: 'chrome' })` 自动找系统装的 Chrome；装了 Edge 不算，必须 Chrome。
- **渲染速度**：Windows 全屏 1920×1080 逐帧截图同样吃 CPU，长片照样用 `py -3 tools\render_chunks.py --workers 3 --chunk 1500`。

## 4. macOS 专属注意

- 字体：Hannotate SC（手札体-简）在少数机器上默认未下载——打开「字体册」搜 Hannotate SC 点下载；缺了会回退 HanziPen SC / 楷体。
- 占位 TTS（可选）：系统设置 → 辅助功能 → 朗读内容 → 系统声音 → 管理声音 → 中文（中国）加 Tingting。
- `scaffold.sh` / `check_env.sh` 只是 `node scaffold.mjs` / `node check_env.mjs` 的薄封装。

## 5. 冒烟测试

**A. 验证真人配音主线（不依赖 TTS）**

```bash
node <skill>/scripts/scaffold.mjs <测试项目> --example
cd <测试项目>/tools && npm ci
<markmap 命令> ../outline.md -o ../dist/mindmap.html --no-open
node measure.mjs
# 把你自己的一条 mp3 + 同名 srt 放进 ../source/，然后：
python3 srt_to_timing.py          # Windows 用 py -3
# 看到 sentences=… clauses=… total=… 且 ../assets/audio/demo_tts.wav 已生成（48k mono 16bit）= 主线通
ls ../video/script.json ../video/timing.json ../assets/audio/demo_tts.wav
```

**B. 示例模板一条链跑到抽帧（用可选 TTS 的 64 秒样片）**

```bash
python3 make_tts.py               # 需要可用 TTS（mac say Tingting / win 中文语音包）
node build_timeline.mjs
node build_player.mjs
python3 make_mix.py
node shot_overview.mjs
node preview.mjs 3.6 33.5
# 打开 ../video/qa 看到 2 张带导图+笔迹+字幕的图 = 放映链路通
```
