---
name: jaycen-pixel-finance
description: 王嘉恒 Jaycen 风格 · 纯代码像素金融科普片（Pillow 逐帧画 480×270 像素 ×4 → 1080p + numpy 合成音效 + ffmpeg 编码，零图片/视频素材）。复刻参考片的夜市 A 壳：左椅侧脸主角（阶梯像素侧脸，带眨眼/指/挥手表演）+ 右椅黑团 + 木桌保费箱 + 翻牌屏 + 顶部章节条 + 底部黄白字幕 + 左上角合规名片，镜头固定死、幕间推屏/棋盘格/硬切/叠化转场、每句一个物件动作。含可直接复用的底座 `film_kit.py`（原语/图标库/夜景 A 壳/角色/转场/1080p 叠加/渲染 CLI）、v3 模块 `scene_kit.py`（6 套场景皮肤）、`motion_kit.py`（缓动/画笔/精灵动画预设）、`chart_kit.py`（8 个数据图表组件）、`preflight.py`（渲染前六节预检）、`cover_kit.py`（像素封面三版提示词+红线校验）、`caption_kit.py`（发布配文公式）、`character_kit.py`（角色扩充预览版）、`regress_check.py`（逐字节回归），`audio_kit.py`（15 种 8-bit 音色 + 人声闪避 + 两遍 loudnorm 母带 + 封装）、`hongguo_kit.py`（v5 红果风夜城表演底座：固定镜头、字落实物、一句一动作、反应气泡、第二拍、2× 景别硬切特写），DP 字幕对齐、四检 QA、新集模板与 ep01 全量范例。当鹿哥说“王嘉恒/Jaycen 风格”“按那套像素账房/夜市小人做一条”“纯代码像素金融科普片”“在 ep01 工程上做下一集/改分镜/改音效”，或要把一段保险/金融口播稿做成这套风格的像素科普片时使用。不用于一只索尔 8-bit 游戏风（pixel-explainer-video）或平涂矢量（flat-vector-explainer）。
---

# 王嘉恒 Jaycen 风格 · 纯代码像素金融科普片（film_kit 底座）

**一句话**：`film_kit.py` 管「引擎 + 图标 + 夜市 A 壳 + 角色 + 转场 + 叠加 + CLI」，v3 模块管「场景皮肤 / 动画预设 / 数据图表 / 预检 / 封面配文 / 回归」；每集的 `film.py` 只管「这一集讲什么」（`stage_xxx(t)` 分镜 + 切点 + 接线）；声音走 `audio_kit.py`。全部纯代码，零采样素材、零图片、零 AI 生图。

**已验证样板**：ep01《保险公司拿你的钱去干什么了？》—— 67 句 / 5 章 / 10 镜 / 9 切点 / 191.9s / 1080p30 / H.264+AAC / 26.0MB；QA 四检 PASS（静置最小帧差 0.027、对齐偏差 0.02s）；ebur128 −16.1 LUFS / Peak −1.7 dBFS。鹿哥 2026-12-22 验收通过（"觉得可以"）。
线上工程：`~/Doubao/chats/2026-12-22/new-chat-2/baoxian_money_film/`；范例副本：`examples/ep01_film.py`、`examples/ep01_script_data.py`、`examples/ep01_make_audio.py`。
零回归基线：`examples/ep01_regression_baseline.json`（49 静帧 md5 + silent md5 `6a2af5203156e3ab5e0beebea5ee30b9`），改底座后跑 `scripts/regress_check.py --check-video` 必须 PASS。

## 节目制式 v2（2026-12-22 拆完王嘉恒四条后升级；硬规则十条不变）

- **剧作**：三层/三章递进——冷开场（反差数字→反常识提问→「看完这一集你会知道三件事」→一句免责）→ 每层「小故事→机制/代价→隐藏规则→现实锚点」→ 主动打折扣 → 三问清单 → 算一笔自己的账 → 一个马上能做的动作 → 下集钩子 → 林见鹿固定两句。`script_data.py` 模板带 `HOOK / LAYERS / QUIZ / ACTION / PREV / NEXT` 字段。
- **节奏**：平均 ≤6s/镜（3 分钟片 ≥30–40 镜，参考 3.7–5.2s/镜）；每镜每 1–1.5s 一次可见变化；每集 ≥3 张新地图/场景皮肤（夜市 A 壳只做开场/收尾）。镜头仍固定死。
- **字幕**：一句 ≤20–22 字，黄词 2–3 个；72px / y=948 / 16 向描边不变。
- **大字标注层**（1080p 直画）：`draw_big_label` / `Episode(labels=[…])`——一句一条、88–100px、粗描边＋关键词高亮；`style="ink"`（黑字白边+橙词，浅底）/ `"light"`（白字黑边+黄词，深底）；`pos="low"` y≈800 在字幕上方；不压名片、不做浮空字墙。
- **知识装置**（逻辑画布，全部 opt-in，ep01 不调用）：`popup_card` 弹窗卡、`choice_ab` A/B 选项、`layer_plaque` 解锁层匾额、`lock_vault` 锁卡保险柜、`rule_reveal` 隐藏规则翻牌、`fast_forward_chip` 快进 chip、`timeline_calendar` 时间账日历、`question_cards` 三问卡、`hud_checklist` 清单 HUD、`stamp` 红章、`draw_crowd` 群演（脑壳排 / 站立小人）。
- **转场**：`WIPE_KIND` 可选 `push / vpush / checker / cut / dissolve`；cut 硬切不占窗口，dissolve 交叉叠化 0.42s；不加 zoom / 整屏位移。
- **章节条**：3–6 个 tab，「第一章·解锁年数」式长名自动缩字号（36→22）。
- 声音 / 母带 / 编码 / QA 四检 / 名片 / BGM 全部照旧，v2 不改。

## 节目制式 v3（2026-12-22 全量升级；全部 opt-in，不影响 ep01 旧基线）

- **场景皮肤库 `scene_kit.py`**：6 套统一 `(img, d)` 背景壳——`paper_bg(t, tone="cream"/"cool"/"kraft")` 浅奶油方格纸、`desk_bg(t)` 账房桌面（暖深）、`trading_bg(t)` 交易所大屏（深蓝 + 扫描线/LED）、`city_bg(t)` 城市黄昏剪影、`boardroom_bg(t)` 会议室、`phone_bg(t)` 手机界面（App 骨架屏空白无字）。每集 ≥3 张新地图从这里挑底子再按选题改造，开局用夜景 A 壳、收尾回夜市；不整套照搬。背景 numpy 只算一次并缓存。
- **动画预设层 `motion_kit.py`**：缓动 `ease_out_back/bounce/elastic/ease_in_cubic/ease_out_expo/smoothstep`；时间 `seg/pulse/stagger/shake/bob`；画笔 `text_typewriter/draw_line_reveal/draw_arrow/draw_underline/draw_focus_box/draw_burst/draw_sparkle/draw_progress/draw_ring_tap`；精灵贴图 `blit_tile/blit_pop/blit_drop/blit_slide`（任意局部小画带缩放/旋转/透明合成回逻辑帧）。**只动物件，不提供整屏位移**。
- **数据图表面板 `chart_kit.py`**：`hbar / vbar / line_chart / stack_bar / donut / gauge / formula_strip / delta_badge`，全部带 `u` 进度动画；`theme="dark"`（深底）/ `"light"`（浅纸）。数据类选题不再手搓条形/折线/仪表。
- **渲染前预检 `preflight.py`**：在本集工程目录跑 `python3 preflight.py`，六节：接线 / 字幕 / 大字标注 / 镜头时长 / 每镜抽 4 帧变化 / 基线提醒；退出码 0/1，`--strict` 时 warning 也算挂。ep01 实跑 0.44s：PASS 0 error / 8 warn。**渲染前必跑**。
- **封面套件 `cover_kit.py`**：按 Obsidian《像素封面三版提示词模板》生成 3:4 / 4:3 / 16:9 三版 `image_edit` prompt + 红线校验（顶部 3–6 字、底部 1–2 行、零阿拉伯数字仅 19xx/20xx 年份例外、禁用词、写「保险经纪从业人员」、场景内不放数字/文字）+ 文件命名/归档说明。
- **发布配文 `caption_kit.py`**：接 `kepu-caption-formula`（A 体概念提问型主推 + 3 备选 + 四层标签 4–6 个 + 封面文字 + 置顶 + 自检清单），校验禁用承诺词/生硬免责/身份写法。
- **角色扩充预览 `character_kit.py`**（**待鹿哥确认，未并入 film_kit 默认造型**）：主角新表情 `surprised/think/suspicious/happy/angry` + 新手势 `think`（托腮）/`stop`（伸手叫停）；黑团新眼神 `happy/angry/dizzy/sweat`；配角 `draw_customer/draw_boss/draw_staff`。按规矩先看 `图板_角色扩充_预览.png` 再决定合入。
- **逐字节回归 `regress_check.py`**：`--ep <集目录> --baseline <json> [--check-video]`，49 静帧 md5 + silent mp4 md5 一键比；改底座/模板后必跑。
- **节目壳补件（film_kit 新增，v3）**：`resource_bar` 顶部三格资源条（利润｜价格｜年数，逐格点亮）、`concept_card` 概念金句收藏卡（「今天，你的金融世界观又亮了一块——【概念】」）、`next_episode_card` 下局预告卡；`script_data.py` 增 `EPISODE` 字段。图板 `examples/v3_program_shell_sheet.py`。片尾「林见鹿像素立牌」属新人物造型，按规矩先出预览待鹿哥确认，未擅自并入。

## 节目制式 v4/v5（2026-12-28 红果风·表演优先；鹿哥验收「画面把谁在做什么做得很好，不会让客户觉得看教育 ppt」；下午六项升级定稿为 v5）

- **什么时候用**：鹿哥说“像红果那集”“不要像 PPT”“用动画把意思演出来”“表演优先”时，整集切到红果风；夜市 A 壳/纸面卡片版不再作为默认。
- **六条硬规矩**（详见 `references/hongguo-acting.md`）：① 镜头固定死，禁慢推慢移/整屏位移；② 字只落实物（木牌/匾/翻牌板/问卷/费用单/保单/罐/书页），禁浮空字墙（红果原片的浮空 UI 卡已否决）；③ 一句旁白 = 一个能演的动作（升牌、砸盒、翻牌落槽、拉卷帘、投币、盖章、吐卡、开门走进去、掰开、掉铜钱、锁门）；④ 全片硬切、转场全静音（无推屏/棋盘格/叠化、无 whoosh；match cut＋景别硬切接住切点）；⑤ 常驻微动只挂实物（火把、尘埃、灯、卷帘）；⑥ 每集至少 2–3 个专属舞台/道具，不套预设偷懒。
- **视觉**：红果夜城——深蓝夜空+楼群剪影、石砖拱窗、火把、金檐线、暖光门洞、聚光灯下的老人半身；左上合规名片常驻；章节条不常驻（换章亮 1.6s 后收成顶部居中当前章 chip＋顶部 3px 本章主色线，每章一主色，浮尘同步偏色）；右上角不设角标；字幕/名片仍走 `FK.overlay_1080`。
- **底座**：`scripts/hongguo_kit.py`（可独立 import：`night_stage / interior_bg / signpost / wood_board / iron_plate / paper_card / big_coin / stamp_mark / arrow / person_small / bust_mom / mini_window / storefront / T_ / draw_texts / drop_y / make_checker_wipe`；v5 增：`person_react / react_icon / callout / punch_crop`），1080p 直画字不降级；整片接线仍用 `film_kit.Episode`（`wipe_kind` 全填 `cut`）。
- **样板**：第 78 集 `hg_act.py`（18.6s 表演版：两个极端→翻牌板→医保大厅→费用单→医疗险街）、`film_hg.py`（整集红果表演版）；`out/78-爸妈50岁以后保险怎么买_红果表演版_1080p.mp4`。
- **v5 六项升级**（2026-12-28 鹿哥验收后写入，细节见 `references/hongguo-acting.md`）：
  1. **景别调度**：`PUNCH` 表（镜序号 → `(生效时刻, (x0,y0,240,135))`，`None` 回全景）＋ `HK.punch_crop()` 做 2× 硬切特写（9 镜 13 段），文字同比例换算、越界字丢弃；对照镜加中缝＋VS 徽章做左右分屏；空镜近景压暗角做纵深。
  2. **人物反应**：`HK.person_react(act=nod/shake/wave/point/stepback/jump/wallet)`＋`HK.react_icon(! ? x ...)` 气泡；给事件后 0.3–1.5s 的爸妈/经纪人/职员，气泡坐标 `(x+12, yb-40)`，别给被道具挡住的角色加。
  3. **长镜第二拍**：≥8s 长镜中段（45%–60%）加一个语义动作（金币堆起＋`HK.callout()` 闪星、两档各闪、给结果罐特写）。
  4. **章节条不常驻＋每章主色**：`CHAP_ACCENT` 六色、`CHAP_HOLD=1.6` 整条亮 → `CHAP_COLLAPSE=0.28` 收成 chip（深底＋主色边/底条/左块），顶部 3px 主色线，浮尘按主色偏色；名片不动。
  5. **硬切 match cut**：同一道具前后两镜对同 `wall_seed`、同框位、同标题牌坐标（如 `sh_resp_flip`→`sh_resp_scope` 木框 30,50,450,196＋牌 240,66,190×22）。
  6. **逐动作对位音效＋压低**：`make_audio_hg.py` 加 `ACCENT04`（0–4 章逐镜对位），池轻音 ×0.7、ACCENT04 ×0.78、第 5 章 ×0.9、`mix_final(sfx_gain=0.46)`；母带 `--tp -5.5`；转场仍全静音。

## 硬规则（鹿哥口径，改任何一集都先对一遍）

1. **纯代码**：Pillow 逐帧画 + numpy 合成音效 + ffmpeg 编码，零图片/视频素材。
2. **名片**：左上角常驻本名「林文韬 · 保险经纪」+ 机构全称 + 执业证号（合规展示，刻意保留，**不改林见鹿**）。口播自我介绍 / 片尾落版用「林见鹿」：固定「我是林见鹿，一名懂你的保险经纪。」+「这条不推产品，只讲/只拆/只算××」；片尾「我是林见鹿，我们下期再见。」
3. **右上角栏目角标不要**（2026-12-22 去掉「保险Online · 玩家图鉴」）；只留顶部章节条 + 左上角名片。`draw_logo()` 留代码但 `show_logo=False`。
4. **1080p 直画叠加层**：字幕(72px) / 大字标注(88–100px，v2) / 章节条(36px) / 名片 在 1080p 画布上画，逻辑画布（480×270）只画场景，`NEAREST ×4`。
5. **镜头固定死**：不做整屏位移/推拉/呼吸漂移，动效只做物件动作（金币流、滚数、翻页、盖章、眨眼挥手、黑团压扁、图表生长）；幕间 `push / vpush / checker` 三式轮换（v2 增补 `cut` 硬切、`dissolve` 叠化），不压黑。v3 `motion_kit` 同样**不提供、也不要用 blit 做整屏位移**。
6. **人物不简化**：主角阶梯侧脸 + 表情黑团；禁 `alive.sweep` 柔光扫框；常驻微动只留 `dust` 飘尘等附着物。**人物改造型/加表演先出预览图给鹿哥确认，再合入正式底座**（`character_kit.py` 目前是预览版）。
7. **字落实物**：字只写在牌匾/纸/书页/屏幕/标签上，不做浮空字墙；列表行用 `mini_icon` 13px。
8. **成片口径**：`libx264 -preset slow -crf 10 -tune animation`（30fps）；BGM 固定 `sweet-september` 铺底（RMS −32.1dB + 人声闪避）；母带 −16 LUFS / TP −2（两遍 loudnorm）；QA 四检 PASS 才交付。
9. **口播稿**：大白话直给，不用抽象隐喻；比例写「百分之五十点四」不写「五成/四分之一」；数字写口播读法（二零二五年 / 六点一万亿）。
10. **文件名**不带「一图流」；成片 `out/<片名>_1080p.mp4`，交付：成片+接触表走 `<RichMediaCard>`，文稿+README 走 `present_files`。封面三版按模板归档到本集 `04-封面/`，文件名 `NN 选题 v1.jpg / NN 选题 4比3 v1.jpg / NN 选题 16比9 v1.jpg`，署名只写「林见鹿 / 保险经纪」。
11. **素材原创优先，预设不偷懒**（鹿哥 2026-12-22）：拿到文稿先按内容想画面，v3 的 `scene_kit / motion_kit / chart_kit / character_kit` 只当原料和下限，**不许整集照搬固定壳和通用图标**；每集至少做 2–3 个只属于这集内容的定制视觉素材（新场景细节、新道具、新角色动作、专属图表或装置），能新画就新画、能改造就改造。预设省的是重复劳动，不是省创作。
12. **不要 PPT，要演出来**（鹿哥 2026-12-28）：红果风整集一律表演优先——镜头固定死（禁慢推慢移），字落在实物上，每句旁白配一个能演的物件/人物动作；演不出来就重想道具，不许退回「摆一屏字 + 念字幕」。

## 工程文件分工

| 文件 | 角色 | 每集改吗 |
| --- | --- | --- |
| `film_kit.py` | 底座：画布/调色板/缓动/原语/图标库/夜市 A 壳/主角·黑团·道具/转场五式/cue 读取/1080p 叠加/`Episode`/CLI | 一般不改（要加通用能力才改，改完同步本 skill 的 `scripts/film_kit.py` 并重比静帧 md5） |
| `scene_kit.py` | v3 6 套场景皮肤（paper/desk/trading/city/boardroom/phone），统一 `(img, d)` | 拷；新集直接用 |
| `motion_kit.py` | v3 缓动/时间/画笔画箭/精灵贴图预设 | 拷；新集直接用 |
| `chart_kit.py` | v3 数据图表组件（hbar/vbar/line/stack/donut/gauge/formula/delta） | 拷；数据镜用 |
| `preflight.py` | v3 渲染前六节预检（读当前目录 `film.py`/`script_data.py`） | 拷；渲染前跑 |
| `character_kit.py` | v3 角色扩充**预览版**（主角新表情手势/黑团新眼神/配角 3 个） | 等鹿哥确认后再决定合入 `film_kit` |
| `cover_kit.py` / `caption_kit.py` | v3 发布套件：封面三版 prompt + 配文公式（离线工具，不进成片渲染） | 放 skill 里直接调，不必拷进 eps |
| `regress_check.py` | v3 回归校验（比 baseline 静帧 md5 / mp4 md5） | 放 skill 里，改底座后跑 |
| `film.py` | 本集：`stage_xxx(t)` 分镜、`T_S*_END` 切点、`WIPE_KIND`、`NAMECARD`、`EP = FK.Episode(...)`、`build_logical/overlay_1080/render_frame` 三根接线 | ✅ 每集重写 |
| `script_data.py` | 口播分句 `LINES=[(章, [(字,"w"/"y")…])…]` + `CHAPS`；`plain_lines()` / `tts_text()` | ✅ 每集重写 |
| `audio/audio_kit.py` | 音色库 + `put/roll/coin_stream` + `mix_final`（闪避/软膝）+ `make_bed` + `loudnorm_master` + `mux` + `lufs` | 不改 |
| `audio/make_audio.py` | 本集事件表 `build_sfx()`（按 `C(i)` / `CUTS` 排）+ `main()` 调 `mix_final` | ✅ 每集写 |
| `audio/build_narration.py` | TTS 分段 `chunks/a*.wav` → 裁静音 → 拼 `narration.wav`（GAP 0.42s）+ 打印 span | 不改 |
| `align_cues.py` | DP 对齐 → `out/cues_times.json`（`starts/ends`）；文件顶部填 `CHUNK_SPANS` / `CHUNK_COUNTS` | ✅ 填两个常量 |
| `qa_check.py` | 四检（静置/黑帧、字形、旁白-字幕对齐），参数从 `film.EP` 自动读 | 不改 |
| `out/cues_times.json` | 每句起止（`C(i)` 的数据源） | 自动生成 |
| `fonts/Zpix.ttf` | 唯一字体 | 拷 |

起手命令（新集）：
```bash
SK="<本 skill 目录>"; EP=<新片目录>; mkdir -p $EP/audio/chunks $EP/out $EP/fonts
cp "$SK/scripts/film_kit.py" "$SK/scripts/scene_kit.py" "$SK/scripts/motion_kit.py" "$SK/scripts/chart_kit.py" $EP/
cp "$SK/scripts/fonts/Zpix.ttf" $EP/fonts/
cp "$SK/scripts/templates/episode/film.py" "$SK/scripts/templates/episode/script_data.py" $EP/
cp "$SK/scripts/audio_kit.py" "$SK/scripts/build_narration.py" $EP/audio/
cp "$SK/scripts/templates/episode/audio/make_audio.py" $EP/audio/
cp "$SK/scripts/align_cues.py" "$SK/scripts/qa_check.py" "$SK/scripts/preflight.py" $EP/
```

## 底座速查（详见 `references/style-spec.md`）

```python
import film_kit as FK
import scene_kit as SK          # v3
import motion_kit as MK         # v3
import chart_kit as CK          # v3

# 时间线
_CUES = FK.load_cues("out/cues_times.json", SD.LINES)   # _CUES.C(i) / cue_end(i) / cues / chap_t
EP = FK.Episode(here=HERE, dur=DUR, cues=CUES, chaps=CHAPS, chap_t=CHAP_T,
                cuts=STAGE_CUTS, stage_fns=STAGE_FNS, wipe_kind=WIPE_KIND,
                namecard=FK.Namecard(), silent="out/<silent>.mp4",
                labels=[{"t0": 1.0, "t1": 3.2, "text": "利润涨了 4.5 倍", "hl": ["4.5 倍"],
                         "style": "ink", "pos": "low"}])       # v2 大字标注（可省）
FK.cli(EP)     # still t out.png | preview t... | render | contact [out] [t...]

# 画面（480×270 逻辑画布）
img, d = FK.street_bg(t)                     # 夜市 A 壳（自动 init_shell）
img, d = SK.paper_bg(t, "cream")            # v3 场景壳：paper/desk/trading/city/boardroom/phone
#   SK.desk_bg(t) / SK.trading_bg(t) / SK.city_bg(t) / SK.boardroom_bg(t) / SK.phone_bg(t)
FK.dust(d, t); FK.hero_perform(d, t, [(t0, t1, "point"|"raise")]); FK.draw_blob2(d, t, squash=.., eyes=..)
FK.hanging_board(d, x0, y0, x1, y1, t); FK.premium_box(d, cx, y_bot, lid_open, t)
FK.draw_policy(d, cx, y_bot, t, glow=0, seal=False, seal_u=0); FK.draw_coin_stack(d, x0, x1, y_bot, n)
FK.P(d, xy, text, size, fill, anchor="la"); FK.panel(...); FK.tag_plate(d, cx, cy, text, size)
FK.coin(d, cx, cy, r); FK.flow_coins(d, pts, t, t0, t1, n, speed, r); FK.pipe(d, pts)
FK.big_num(d, cx, cy, text, size=24); FK.mini_icon(d, cx, cy, FK.icon_bank, 13)
FK.icon_bank/bond/stock/fund/house/scroll_gear/lawbook/shop/envelope/megaphone/receipt/gear/safe_mini
FK.vignette(arr, k, floor); FK.light_cone(arr, cx=266)      # 背景 numpy 处理
FK.clamp/eout/eio/lerp/mix/pop/flash/roll_value/along

# v2 知识装置（逻辑画布；u 一般传 pop(t,t0)；左上 0..135×0..50 留名片，别摆装置）
FK.popup_card(d, cx, cy, w=156, h=72, date="2025.01.27", body="…", title="系统提示", kind="info|notice|warn", u=1)
FK.choice_ab(d, cx, cy, "A 文案", "B 文案", picked="B", cursor="B", wrong="A")
FK.layer_plaque(d, cx, y, n=1, name="谁付钱", locked=False); FK.lock_vault(d, cx, cy, locked=False, label="…")
FK.rule_reveal(d, cx, cy, w=320, text="隐藏规则", u=1); FK.fast_forward_chip(d, cx, cy, year="2025.10", label="快进")
FK.timeline_calendar(d, cx, cy, days=30, hi=12, label="每天 2 小时")
FK.question_cards(d, cx, cy, ["找谁", "谈价", "盯人"], lit=1); FK.hud_checklist(d, x, y, title="…", items=[…], checked=[0, 2], w=150)
FK.stamp(d, cx, cy, "套牢"); FK.draw_crowd(d, 30, 330, 252, 10, seed=5, kind="stand|heads")
# v3 节目壳补件（opt-in；避开左上名片逻辑区 0..135×0..50）
FK.resource_bar(d, 68, 72, [("利润", "100"), ("价格", "10000"), ("年数", "?")], lit=[True, True, False], title="你的账本")
FK.concept_card(d, 240, 120, "估值", u=u, tone="dark|paper")       # 概念金句收藏卡
FK.next_episode_card(d, 240, 176, "利息一降，为什么什么都涨价？", u=u, tone="dark|paper")

# v3 数据图表面板（逻辑画布；u 传 pop(t, C(i)) 或 eout(seg(t,t0,.6))；深底 dark / 浅纸 light）
CK.hbar(d, 28, 47, 452, [("债券", 53.2), ("银行存款", 25.1), ("其他", 7.4)], u=u, theme="light", hl={0})
CK.vbar(d, 36, 204, 444, 60, [("第一年", 12), ("第二年", 19)], u=u, theme="light", hl={1})
CK.line_chart(d, 100, 30, 442, 140, [12, 15, 24, 31, 45], u=u, theme="dark", color="gold")
CK.stack_bar(d, 34, 446, 160, 22, [("赔付", 0.42), ("渠道", 0.24), ("管理", 0.18), ("利润", 0.16)], u=u, legend_y=198)
CK.donut(d, 150, 132, 78, [("A", 0.53), ("B", 0.25), ("C", 0.14)], u=u, theme="light", center_text="53%")
CK.gauge(d, 112, 202, 42, 0.72, u=u, value_text="72%", label="充足率")
CK.formula_strip(d, 312, 190, 240, ["利润", "=", ("收入", "green"), "−", ("赔付", "red")], u=u)
CK.delta_badge(d, 182, 58, "涨了 4.5 倍", u=u, color="green", up=True)

# v3 动画预设（逻辑画布；u=seg(t,t0,dur) 或 eout(...)）
MK.seg(t, t0, 0.4); MK.pulse(t, t0); MK.stagger(t, t0, i); MK.shake(t, t0); MK.bob(t)
MK.text_typewriter(d, (34, 52), "利润涨了 4.5 倍", u, size=24, fill="#2b2418")
MK.draw_arrow(d, [(36, 78), (162, 88)], u, fill="#f6b62c", width=2, head=6)
MK.draw_focus_box(d, 270, 44, 392, 92, u, fill="#d97a1e", w=2); MK.draw_underline(d, 36, 256, 86, u)
MK.draw_burst(d, 250, 110, u); MK.draw_ring_tap(d, 236, 112, u); MK.draw_progress(d, 34, 204, 446, 218, u)
MK.blit_pop(img, tile_fn, cx, cy, t=t, t0=t0, size=(74, 30))     # 注意传 img，不是 d！
MK.blit_drop(img, tile_fn, cx, cy, t=t, t0=t0, size=(74, 30)); MK.blit_slide(img, tile_fn, cx, cy, t=t, t0=t0, dx=26)

# v2 大字标注（1080p 直画；不用 Episode.labels 时手动调）
FK.draw_big_label(img, "利润涨了 4.5 倍", hl=["4.5 倍"], style="ink", pos="low", t=t, t0=t0, t1=t1)
# text 也可传 FK 分段列表 [("免费从来不是","w"),("没人付钱","y")]；pos="low|mid|top"；style="ink|light"

# v3 角色扩充（预览版，等鹿哥确认；未改 film_kit 默认造型）
# import character_kit as CH
# CH.hero_act(d, t, acts=[(t0,t1,"think"|"stop")], moods=[(t0,t1,"surprised"|"think"|"suspicious"|"happy"|"angry")])
# CH.draw_blob3(d, t, pop=1, squash=0, eyes="happy"|"angry"|"dizzy"|"sweat")
# CH.draw_customer(d, 240, 218, t); CH.draw_boss(d, 240, 214, t); CH.draw_staff(d, 240, 210, t)
```

## 声音速查（详见 `references/audio-spec.md`）

```python
from audio_kit import put, roll, coin_stream, whoosh, pop, ding, coin, tick, thud, glitch, click, sq, chirp, wood, abacus, page, stone, stamp
sfx = np.zeros(N, np.float32)
put(sfx, C(3), pop(400, 800, 0.09, 0.24)); roll(sfx, C(3)+0.05, 1.2, 860, 8); coin_stream(sfx, C(4), C(8), step=0.22)
K.mix_final("audio/narration.wav", "audio/bed.wav", sfx, "audio/mix_raw.wav", dur=DUR)   # 旁白+BGM×闪避+音效×0.7+软膝
```
```bash
python3 audio/audio_kit.py bed    --mp3 audio/sweet-september.mp3 --dur 191.9 --out audio/bed.wav
python3 audio/audio_kit.py master --src audio/mix_raw.wav --dst audio/mix_master.wav      # 两遍 loudnorm −16/−2
python3 audio/audio_kit.py mux    --video out/silent.mp4 --audio audio/mix_master.wav --out out/片名_1080p.mp4
python3 audio/audio_kit.py lufs   --src out/片名_1080p.mp4
```

## 新集流水线（12 步，v3 含预检与发布套件；命令/产物详见 `references/pipeline.md`）

1. **写稿**：`koubo-content-task` 起稿 → 先定三层大纲 + 三问（`HOOK/LAYERS/QUIZ/ACTION/PREV/NEXT`）→ `script_data.py`（每句 ≤20–22 字，黄词 2–3 个，3–6 章）→ `python3 script_data.py` 看时长 → `01-文稿.md` 先给鹿哥确认。
2. **TTS**：`text_to_audio_plus` 拆 8 段（25–35s/段，整稿易被审核拦）→ `audio/chunks/a0..aN.wav`。
3. **拼旁白**：`cd audio && python3 build_narration.py` → `narration.wav` + chunk span。
4. **对齐**：填 `align_cues.py` 的 `CHUNK_SPANS/CHUNK_COUNTS` → `python3 align_cues.py` → `out/cues_times.json`。
5. **BGM**：`audio_kit.py bed`（sweet-september，−32.1dB）。
6. **分镜**：按 v2 密度排（≤6s/镜、每 1–1.5s 一次变化、≥3 张新地图，从 `scene_kit` 6 壳挑；夜市 A 壳只做开场/收尾）→ 写 `film.py` 的 `stage_open` + 各 `stage_xxx(t)`，用知识装置/数据图表/动画预设/大字标注演知识点 → 切点对 `C(i)`。
7. **预检**：`python3 preflight.py`（必要时 `--strict`）→ 0 error；按 warning 调字幕字数/黄词/镜长/大字位置，再看抽样帧，过了才进渲染。组件图板：`examples/v3_scene_sheet.py` / `v3_chart_sheet.py` / `v3_motion_sheet.py`。
8. **音效**：写 `audio/make_audio.py` 的 `build_sfx()`；`python3 make_audio.py` → `mix_raw.wav`。
9. **出片**：`python3 film.py render` → `audio_kit master` → `audio_kit mux` → `out/<片名>_1080p.mp4`。
10. **QA**：`python3 qa_check.py` 四检 PASS（静置≥0.5s 帧差<0.02 失败 / 黑帧 / Zpix 缺字 / 对齐>0.12s 失败）→ 接触表目检大字标注不压左上名片、不遮字幕；`python3 film.py contact` 30 帧接触表 → `lufs` 复测。
11. **发布套件**：`cover_kit` 出 3:4/4:3/16:9 三版封面 prompt + 红线校验 → 按顺序 image_edit（竖→4:3→16:9）；`caption_kit` 出主推配文+3 备选+四层标签+封面文字+置顶+自检。归档本集 `04-封面/`。
12. **交付**：mp4 + 接触表 + 三版封面（`<RichMediaCard>`）+ `01-文稿.md`/`README.md`/配文（`present_files`）；复盘踩坑写 `pitfalls.md`，通用能力进 `film_kit.py`/v3 模块并跑 `regress_check.py`。

## 参考文件

- `references/hongguo-acting.md` — v5 红果风·表演优先：六条硬规矩（含全片硬切）、夜城视觉语言、七套舞台配方、分镜密度、浮尘层、景别硬切特写/分屏/纵深、人物反应、第二拍、章节 chip＋主色、match cut、逐动作对位音效、样片与整集样板、最小骨架。
- `references/style-spec.md` — 画面硬规格：画布/调色板/字幕/大字标注/章节条/名片坐标数值、A 壳元素、角色表演、原语与图标、知识装置、密度与结构、自建背景套路、文字减负；v3 §12 场景皮肤库 / §13 动画预设 / §14 数据图表 / §15 预检 / §16 发布套件 / §17 角色扩充预览。
- `references/audio-spec.md` — TTS 送审拆段/prompt、`build_narration`、DP 对齐规则、15 音色表、事件编排惯例、闪避/混音、母带/封装、改稿重配流程。
- `references/pipeline.md` — 新集 12 步完整清单 + 改稿/返修对照表。
- `references/pitfalls.md` — 踩坑清单（人物别简化、别加角标、loudnorm、C(i) 索引、重构必比 md5、大字标注别压名片、v3 场景/图表/预检/封面红线、v4 表演优先禁慢推…）。
- `scripts/` — `film_kit.py`、`scene_kit.py`、`motion_kit.py`、`chart_kit.py`、`hongguo_kit.py`（v4 红果表演舞台底座）、`preflight.py`、`cover_kit.py`、`caption_kit.py`、`character_kit.py`(预览)、`regress_check.py`、`audio_kit.py`、`build_narration.py`、`align_cues.py`、`qa_check.py`、`fonts/Zpix.ttf`、`templates/episode/`。
- `examples/` — ep01 旧基线 `ep01_film.py` / `ep01_script_data.py` / `ep01_make_audio.py`，v2 图板 `v2_component_sheet.py`，v3 图板脚本 `v3_scene_sheet.py` / `v3_chart_sheet.py` / `v3_motion_sheet.py` / `v3_character_preview.py`，回归基线 `ep01_regression_baseline.json`。