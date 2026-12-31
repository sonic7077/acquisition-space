# pipeline · 新集从 0 到交付（12 步，v3）

一集完整工程长这样（`<SKILL>` = 本 skill 目录）：

```
<新片>/
  film_kit.py            ← 拷 <SKILL>/scripts/film_kit.py
  scene_kit.py           ← v3 场景皮肤（6 壳）
  motion_kit.py          ← v3 动画预设
  chart_kit.py           ← v3 数据图表
  preflight.py           ← v3 渲染前预检（读当前目录 film.py / script_data.py）
  fonts/Zpix.ttf         ← 拷 <SKILL>/scripts/fonts/Zpix.ttf
  film.py                ← 从 <SKILL>/scripts/templates/episode/film.py 起手；只写本集分镜
  script_data.py         ← 从 template 起手；本集口播分句 + CHAPS
  align_cues.py          ← 拷 <SKILL>/scripts/align_cues.py；填 CHUNK_SPANS/CHUNK_COUNTS
  build_narration.py     ← 拷 <SKILL>/scripts/build_narration.py（放 audio/ 下）
  qa_check.py            ← 拷 <SKILL>/scripts/qa_check.py
  audio/
    audio_kit.py         ← 拷 <SKILL>/scripts/audio_kit.py
    sweet-september.mp3  ← BGM（沿用 ep01 的，别换）
    build_narration.py   ← 同上（它按自身位置找 chunks/ 与 narration.wav）
    chunks/a0..aN.wav    ← TTS 分段
    narration.wav / bed.wav / mix_raw.wav / mix_master.wav
    make_audio.py        ← 从 template 起手；只写 build_sfx() + main()
  out/
    cues_times.json / chunks.json / <silent>.mp4 / contact_sheet.jpg
  04-封面/               ← v3：三版封面图 + 提示词 md（cover_kit）
  01-文稿.md / 发布配文.md / README.md
```
参考実装：`<SKILL>/examples/ep01_film.py`（旧基线：10 镜 67 句全量）+ 线上工程 `~/Doubao/chats/2026-12-22/new-chat-2/baoxian_money_film/`；v2 组件图板 `examples/v2_component_sheet.py`；v3 图板 `examples/v3_scene_sheet.py` / `v3_chart_sheet.py` / `v3_motion_sheet.py`；v3 角色预览 `examples/v3_character_preview.py`。
v3 离线的封面/配文工具 `cover_kit.py` / `caption_kit.py` 与回归 `regress_check.py` 放 skill 目录直接跑，不必拷进每集。

起手命令：
```bash
SK="<本 skill 目录>"; EP=<新片目录>; mkdir -p $EP/audio/chunks $EP/out $EP/fonts
cp "$SK/scripts/film_kit.py" "$SK/scripts/scene_kit.py" "$SK/scripts/motion_kit.py" "$SK/scripts/chart_kit.py" $EP/
cp "$SK/scripts/fonts/Zpix.ttf" $EP/fonts/
cp "$SK/scripts/templates/episode/film.py" "$SK/scripts/templates/episode/script_data.py" $EP/
cp "$SK/scripts/audio_kit.py" "$SK/scripts/build_narration.py" $EP/audio/
cp "$SK/scripts/templates/episode/audio/make_audio.py" $EP/audio/
cp "$SK/scripts/align_cues.py" "$SK/scripts/qa_check.py" "$SK/scripts/preflight.py" $EP/
```

---

## 第 1 步 · 选题 + 写稿（先给鹿哥确认再往下）

- 起稿：用 `koubo-content-task` skill（素材纪律＋长口播写法融合版）。单集 2–4 分钟，每章 30–45 秒。
- **v2 先定三层大纲再写句**：冷开场（反差数字→反常识提问→「看完这一集你会知道三件事」→一句免责）→ 3 层/章，每层走「小故事→机制/代价→隐藏规则→现实锚点」→ 主动打折扣 → 三问清单（`QUIZ`）→ 算一笔自己的账（`ACTION`）→ 下集钩子（`PREV`/`NEXT`）→ 林见鹿固定两句（「我是林见鹿，一名懂你的保险经纪。」/「我是林见鹿，我们下期再见。」，自我介绍可作开场第一句）。栏目名自起，不用王嘉恒的「模拟老板 / 地球Online / 下一局见」。
- 写进 `script_data.py` 的 `HOOK / LAYERS / QUIZ / ACTION / PREV / NEXT`（空格用空字符串），模板字段见 `scripts/templates/episode/script_data.py`。
- 数据类选题：每个数字都要有出处（文末写口径）；比例写正式百分比；数字写成口播读法（「二零二五年」「六点一万亿」「百分之五十点四」）。
- 落成 `script_data.py`：`LINES`（每句 ≤ 20–22 字，黄词 2–3 个）+ `CHAPS`（3–6 章，章名可用「第一章·解锁年数」式 6–8 字）。
- 自检：`python3 script_data.py` 看句数/字数/预估时长；`≈ 0.168 s/字 × 全文字符`。
- 产出：`01-文稿.md`（正文 + 数据口径 + TTS 表 + 状态"待本人审核"）→ 鹿哥确认后改「已确认」。

## 第 2 步 · TTS 分段配音

- 按章节/镜头拆 8 段左右（25–35s/段），逐段调 `text_to_audio_plus`（`tool_search` 取 schema；prompt 见 `audio-spec.md` §1）。
- 下载各段 → `audio/chunks/a0.wav … a7.wav`（用 `curl -L -o`，mp3/wav 都行，`build_narration.py` 只认 16bit wav——不是的话先 `ffmpeg -i x -ar 44100 -ac 1 x.wav`）。
- 记下每段句数（= `CHUNK_COUNTS`）。

## 第 3 步 · 拼旁白

```bash
cd audio && python3 build_narration.py      # → audio/narration.wav + out/chunks.json + 打印 span
```

## 第 4 步 · 对齐字幕时间

- 把 span 抄进 `align_cues.py` 的 `CHUNK_SPANS`，句数抄 `CHUNK_COUNTS`。
- `python3 align_cues.py` → 打印 67 行（序号 起 止 时长 字数 文本）→ **人工扫一遍**：开头是否和句子对得上、有没哪句 0.2s 或 >4s 的异常。
- 产出：`out/cues_times.json`。之后分镜/音效里的 `C(i)` 都吃它。

## 第 5 步 · BGM 铺底

```bash
python3 audio/audio_kit.py bed --mp3 audio/sweet-september.mp3 --dur <DUR> --out audio/bed.wav
```
DUR 先估（`narration 时长 + 1.5s` 左右），最后定稿再按成片 DUR 重跑一遍。

## 第 6 步 · 分镜绘制（`film.py`）

- 先从模板 `film.py` 的 `stage_open`（夜市 A 壳）起手；后面每个镜头一个 `stage_xxx(t)`。
- **v2 密度先排表**：平均 ≤6s/镜（3 分钟片 ≥30–40 镜，参考 3.7–5.2s/镜）；每镜每 1–1.5s 一次可见变化；每集 ≥3 张新地图/场景皮肤（夜市 A 壳只做开场/收尾）。**不加 zoom / 整屏位移**。
- **v3 起手选场景**：从 `scene_kit.py` 六壳选地图（`paper_bg` / `desk_bg` / `trading_bg` / `city_bg` / `boardroom_bg` / `phone_bg`），统一 `(img, d)`，返回和 `street_bg(t)` 一样；壳只画地方不写台词。**壳只是底子，必须按本集内容改造并新画专属素材**：每集至少 2–3 个只属于这集的新场景细节/道具/角色动作/图表/装置，不整套照搬、不整集只换字。场景底色配大字风格：浅纸 → `ink`，深底 → `light`。图板见 `examples/v3_scene_sheet.py`。
- 每镜先想：**这镜是什么地方/什么实物？主角或黑团在干什么？每句口播对应什么物件动作、知识装置或图表？**
- 知识点用装置演（`style-spec.md` §11）：弹窗卡、A/B 选项、解锁匾额、锁卡保险柜、隐藏规则翻牌、快进 chip、时间账日历、三问卡、清单 HUD、红章、群演。
- 数据用图表（`style-spec.md` §14）：`chart_kit` 的 `hbar / vbar / line_chart / stack_bar / donut / gauge / formula_strip / delta_badge`，`u=pop(t, C(i))` 随句生长；浅底 `theme="light"` / 深底 `"dark"`；一屏 1–2 个图，避开左上名片区。图板见 `examples/v3_chart_sheet.py`。
- 动效预设（`style-spec.md` §13）：`motion_kit` 的打字机、聚焦框、箭头、爆点、进度条、`stagger` 错峰、`blit_pop/drop/slide` 精灵入场；**只动物件**，`blit_*` 第一个参数传 `img` 不是 `d`。图板见 `examples/v3_motion_sheet.py`。
- 关键数字/结论用 **大字标注层**：`Episode(labels=[{t0,t1,text,hl,style,pos}])`，一句一条 ≤14–16 字，`ink` 浅底 / `light` 深底，默认 `low`（y≈800，字幕上方），别压左上名片。
- 固定底图用 `build_xxx_bg()` + `init_xxx()`（numpy 只算一次）+ 逐帧 `BG.copy()`；`scene_kit` 壳已内置缓存，`img = BG.copy()` 风格一致。
- 切点 `T_S*_END` 对着"说完某句/换话题"的 `C(i)` 选；`WIPE_KIND` 五式按镜型配（`push/vpush/checker/cut/dissolve`），与 `stage_fns` 等长。
- 开发循环：`python3 film.py still <t> out/x.png` 看单帧 → `python3 film.py preview 5 12 18 ...` 看多帧拼图 → 改。
- 每镜完成用 `film.py still` 抽查 4–6 个时间点（含切点 ±0.1）看转场帧。
- 可选角色扩充（`character_kit.py` 预览版，需鹿哥确认后才在正式集里用）：新表情/手势、黑团新眼神、客户/老板/柜员配角；看 `examples/v3_character_preview.py` 出的预览图板。
- 硬约束见 `style-spec.md`：镜头固定死、字落实物、名片/章节条/字幕/大字标注由 `Episode.overlay_1080` 自动叠（不要自己在 stage 里画）。

## 第 7 步 · 渲染前预检（v3 必跑）

```bash
cd <本集工程目录>
python3 preflight.py                 # PASS（0 error）才往下；WARN 按条修
python3 preflight.py --strict        # 追求 0 warning 时用
python3 preflight.py --json out/preflight.json
```
- 六节：接线 / 字幕字数与黄词 / 大字标注不压名片·不遮字幕 · 不压章节条 / 镜头时长 ≤6s / 每镜抽 4 帧看变化 / 基线提醒。秒级出结果，**不用先渲染整片**。
- 有 error 必须改完再渲染；warning 里字幕 23 字、镜长 >6s、未配 labels 尽量清零/解释。ep01 旧基线实跑 PASS 0 error / 8 warn。

## 第 8 步 · 音效事件（`audio/make_audio.py`）

- `build_sfx()` 里按 `C(i)` 排 `put / roll / coin_stream`（惯例见 `audio-spec.md` §5）。
- 每个镜头的关键动作都要有声音：物件弹出=pop、数字落定=ding、金币流=coin_stream、转场=whoosh、翻页=page、盖章=stamp、重物=thud、算账=abacus、石碑=stone。
- 跑 `cd audio && python3 make_audio.py` → `mix_raw.wav`（看打印的 duck / peak 是否正常：min≈0.58、mix_peak<1）。

## 第 9 步 · 整片渲染 + 母带 + 封装

```bash
python3 film.py render                              # → out/<silent>.mp4（~70s / 3 分钟片）
python3 audio/audio_kit.py master --src audio/mix_raw.wav --dst audio/mix_master.wav
python3 audio/audio_kit.py mux --video out/baoxian_money_silent.mp4 \
        --audio audio/mix_master.wav --out "out/<片名>_1080p.mp4"
python3 audio/audio_kit.py lufs --src "out/<片名>_1080p.mp4"
```
- 渲染参数写死在 `Episode.render`：`libx264 -preset slow -crf 10 -tune animation -pix_fmt yuv420p`，30fps，rawvideo rgb24 直接 pipe。
- 成片命名：`out/<片名>_1080p.mp4`（不带「一图流」后缀）。

## 第 10 步 · QA 四检 + 接触表 + 抽帧目检

```bash
python3 qa_check.py                     # 四检必须 PASS ✓
python3 film.py contact                 # 30 帧接触表 → out/contact_sheet.jpg
```
- 四检：① 静置（10fps 帧差 < 0.02 且 ≥ 0.5s 判失败；黑帧均值 < 4 判失败）② 字形（Zpix 缺字）③ 旁白-字幕对齐（≤ 0.12s）④ 顺带看帧数（应 = DUR×10）。
- 目检：接触表 30 帧 + 每个切点前后静帧（`still`）各看一张；v3 重点看图表不压名片、不遮字幕、场景壳不露左上异物，角色/装置不出框。
- 响度：`lufs` 应在 −16±0.3 LUFS、Peak ≤ −1 dBFS。

## 第 11 步 · 发布套件（v3：封面三版 + 配文）

1. **封面提示词**：`python3 <SKILL>/scripts/cover_kit.py --top "概念词" --bottom "底部问句" --scene "像素场景描述" --num 01 --topic 选题 --prev "<上一期竖版封面 CDN>" --out 04-封面/封面提示词.md`
   - 红线：顶部 3–6 字、底部 1–2 行、**零阿拉伯数字**（只有 19xx/20xx 年份例外）、不写「保险经纪人」要写「保险经纪从业人员」、场景描述无数字/无可读文字、无禁用承诺词。
   - 出图：按 markdown 里 3:4 → 4:3 → 16:9 三版 prompt 依次 `image_edit`（4:3 以本期竖版为参考，16:9 以本期 4:3 为参考）；锚点顺序别乱。
   - 归档：`04-封面/NN 选题 v1.jpg`、`NN 选题 4比3 v1.jpg`、`NN 选题 16比9 v1.jpg`；署名只写左下「林见鹿 / 保险经纪」，无执业证号、无免责语。
2. **发布配文**：写 `CaptionSpec` JSON（`concept/ep/series/action/hook2/compliance/tags/alts/cover_top/cover_bottom/pinned/first_person`）→ `python3 <SKILL>/scripts/caption_kit.py --json spec.json --out 发布配文.md`
   - 主推 A 体概念提问型 + 3 备选 + 四层标签 4–6 个（含系列话题）+ 封面文字 + 置顶提问 + 自检清单；禁用承诺词/生硬免责，身份写「保险经纪从业人员」。
   - 样张见线上 `~/Doubao/chats/2026-12-22/new-chat-3/jaycen_v3_图板/封面提示词_分红不保证_v1.md`、`发布配文_分红不保证_样张.md`。

## 第 12 步 · 交付与复盘

- 交付：成片 mp4 + 接触表 jpg + 三版封面图走 `<RichMediaCard>`；`01-文稿.md`、`README.md`、`发布配文.md` 走 `present_files`；成片用 `ffprobe` 报时长/体积。
- `01-文稿.md`：口播正文 / 数据口径 / TTS 表（分段 URL）/ 成片参数；状态改「已确认」只在鹿哥验收后。
- `README.md`：镜头表（镜号/切点/转场/场景壳/装置图表）、音频链、复现命令、QA 数值、预检摘要。
- 复盘：这集踩到的坑写进 `references/pitfalls.md`；底座缺的通用能力写进 `scripts/film_kit.py` 或 v3 模块——**不往长期记忆里塞流程细节**。
- 改底座/新模块后回归：`python3 <SKILL>/scripts/regress_check.py --ep ~/Doubao/chats/2026-12-22/new-chat-2/baoxian_money_film --baseline <SKILL>/examples/ep01_regression_baseline.json --check-video` 必须 PASS（49 静帧 md5 + silent md5）。

---

## 附：改稿 / 返修流程

| 情况 | 要动的地方 |
| --- | --- |
| 改一句措辞（不增删句） | `script_data.LINES` → 重配该段 TTS → `build_narration` → 改 span/counts（句数不变）→ `align_cues` → `make_audio` → `master/mux` → `preflight` → QA |
| 插/删一句 | 同上，但 `CHUNK_COUNTS` ±1，且 `film.py`/`make_audio.py` 里所有 `C(>=插入点)` 索引后移 |
| 只改画面 | 改 `film.py` 对应 stage → `still/preview` → `preflight` → `render` → `mux` → QA |
| 只改音效 | 改 `build_sfx` → `make_audio` → `master` → `mux` → QA（对齐不受影响） |
| 全片重渲 | 上面第 9 步三条命令 |
| 只加/改大字标注 | 改 `Episode(labels=[...])` 的 t0/t1/text/pos/style → `preflight` → `still` → `render` → `mux` → QA |
| 改知识装置/图表/场景壳 | 改 `film.py` stage 里的调用 → `still` 看位置 → `preflight` → `render` → `mux` → QA |
| 换/改场景壳 | 只换 stage 第一行 `img,d = SK.xxx_bg(t)`；同步检查大字 `style` 与图表 `theme`（浅底 ink/light，深底 light/dark） |
| 改封面/配文 | 改 `CoverSpec`/`CaptionSpec` 字段重新生成；封面红线 error 必须先修 |
| 改 film_kit / v3 模块 | 同步 skill `scripts/` → `regress_check.py` 回归 PASS → 组件图板重出（`examples/v3_*_sheet.py`） |