---
name: flat-vector-explainer
description: 用代码做平涂矢量信息动画（对标抖音「永恒世界服务器」那一路：平涂为主、8 色量化、只有一个高饱和主色、字幕压底、HUD 常驻计时、约 1.7 秒一个硬切、人物正侧面演戏、画面拍场景不拍表格 PPT）。2026-12-22 起分两档：**质感档**（默认：解禁渐变/光效、`fx.person2` 带五官人物、3–5 层前后景、画中画、群像；模板 `assets/stagekit-texture/`）与信息图档（旧硬规格）。当用户要做「平涂矢量」「矢量信息动画」「扁平小人动画」「信息动画 / 解释型动画」「把一段文案做成动画短片」「按永恒世界那种风格做一条」，或要在这套 stagekit 工程上继续改场景、加动作、修人物、复刻某条参考片时使用。内含可直接运行的 SVG 渲染器（v2：rig2 侧面人物 3.1「生图复刻」+ 骨骼 IK + 道具/配件库 + 场景模板；质感档 fx.js）、人物画法拆解、动作演绎规则、三条导演铁律、QA 静帧/落位/色板检测与编码口径。
---

# 平涂矢量信息动画（stagekit）

把文案做成"一支笔画的"信息动画：全场平涂无描边、八色量化、只有一个高饱和主色，人物是没有五官的剪影小人，知识不靠旁白靠**道具演**，26 秒里塞六个场景、切点密度 1.7 秒。

**不是像素风、不是手绘风、不是 Motion Graphics 花字。** 判据是：把画面缩成 8 个色块还能认出来，且人物几乎不给正脸。

## 先认片子：这套风格的硬特征

| 维度 | 定死的规格 | 为什么 |
| --- | --- | --- |
| 描边 / 渐变 | 都没有。纯色块，靠色阶差分层 | 一加描边就变成插画，不是信息图 |
| 调色板 | 8 色量化，全场米灰蓝打底，**只有主色一个高饱和**（参考片是黄 `#f0c25c`） | 主色出现 = 观众视线自动跳过去，等于免费的高亮 |
| 人物 | 无眼无嘴的极简侧脸，**一律画正侧面**（`Actor({side:true})`）：当前 **3.1「生图复刻」**——小鼻梁小下巴的蛋形头 + 露耳发型（翘发/背头/低马尾/丸子/老年灰发/短发）+ 同色长袖（袖到腕）+ 放大的水滴手 + 略加粗的直筒裤 + 小扁鞋；约 6.8 头身、`headScale` 默认 1.06（小孩 1.16），可挂双肩包/围裙/文件夹等配件；低饱和莫兰迪衣色，亮黄只给主角/HUD | 同一副骨架换发型/衣色/身高/配件就是另一个人；不画正脸、不画斜 3/4；造型依据与数值见 `references/character-drawing.md` 第 10 节 |
| 镜头 | **拍场景，不拍表格/PPT**：每场是一处实景（屋里、桌上、柜台、台阶、软木板、书桌），信息长在实物上（钱捆、挂历、便签、笔记本、凭证） | 整屏表格、多列卡片、漂浮 KPI 卡 = PPT 味，第一眼就掉档次 |
| 字幕 | 屏幕下方 1/6 处，深色半透明底条 + 白字，一句话 ≤ 16 字 | 与 HUD 分区，互不打架 |
| HUD | **左上常驻合规名片**（`makeSegHUD()`，452×124 深色半透明牌 + 左侧金条：`林文韬 · 保险经纪` / `明亚保险经纪有限公司湖南分公司` / `执业证号 26050043011180062023004176`，右上角金底黑字段落胶囊；章节纸条 `chapterTab` 让位到 x=510）+ 右上数字角标（这一份 / 余额） | 合规展示常驻 + 观众不用听数字，眼睛一直在算；名片占 x36..488，别让章节条/人物压上去 |
| 切点 | 硬切为主，间隔中位数 1.7s；转场只两种：match_cut、推屏 | 软过渡一多就"PPT 感" |
| 时长 | 单条 20–30s（demo 档）或 3–4 分钟（正片档），节拍表驱动 | 有格子写稿快一倍 |

**画法两档（2026-12-22 鹿哥看过试片回「不错，可以写进去」）**：上表是**信息图档**的定死规格；同一套 stagekit 上另有**质感档**——把 6 处放开：解禁渐变、加光效（光锥/光晕/光斑/暗角）、人物带五官（`film/fx.js` 的 `person2`）、3–5 层前后景、画中画、群像镜头。**新集默认走质感档**，模板 `assets/stagekit-texture/`（11 镜 26.2s v2 试片，可复跑，含花字/标注/贴纸 `film/typo.js`、closeUp 相机、转场、纸纹、QA 与音效 cue），API 与合成约定见 `references/texture-v2.md`。同一集别混用两档。

## 两条导演铁律（2026-12 定版，改任何一集都先对这两条）

1. **人只画正侧面。** 原博主人物画得好的原因就是只用人的侧面：鼻子、耳朵、侧发一个剪影，两臂在同一个平面里前后摆，肘弯用正角度、IK `bend = -1`，永远不会出现"两条胳膊在胸前拧麻花"。`rig2.js` 的 `Actor({ side: true })` 是唯一正解；`stander(o)` 直接透传 `side: true`。别再用 `turn` 做侧后 3/4。
2. **画面拍场景，别列表格、别摆 PPT。** 每一场先问"这件事发生在哪个屋子里"，把抽象版式翻译成实景 + 实物：
   - 两个并列卡片 → 左右分屏两间屋子（一间保险柜，一间沙发）
   - 三色条 / 三行数据 → 木桌上三摞钱 + 桌面价签
   - 12 个月格子 → 墙上挂历 + 绳子图钉
   - 对比卡 A/B → 两户人家街景 + 门前小牌
   - 三张凭条 → 银行柜台（凭证立在柜台上，到期标签在柜台正面）
   - 三列柱图 → 三级台阶（钱捆一级一摞）
   - 三步大卡 / 整屏表格 → 软木板钉便签 / 书桌上的手写笔记本
   - 唯一例外：表格允许作为**场景里的纸面道具**出现（笔记本、凭证、小票），不能整屏铺开当版式。
   - **画面感六条**（73 集整集重改验证，细则/母题库/分镜四格见 `film-grammar.md` 第八节）：一场一个主角道具（占画面 ≥1/4）、抽象关系画成物理变化、人物当操作员不当报幕员、补 1–3 件生活质感、文字只落在实物表面、转场承接上一场物件；不罗列胶囊形牌子或标志。

## 起步：把工程跑起来

**新片优先用 `assets/stagekit-v2/`**（68 集《手里有五十万》验证过的 v2 引擎：rig2 侧身骨 IK + kit 道具库 + 25 场成片样例，整套 preflight/静帧/接触表 QA 都能直接跑）。`assets/stagekit/` 是 v1 宿舍六场样板，仅作历史参考。**走质感档（默认）时把 `assets/stagekit-texture/` 整份考走改集**（它自带 `film/fx.js` 与 4 镜示范，QA 脚本从 stagekit-v2 的 `qa/` 拷齐）。

```bash
cp -R "<SKILL_DIR>/assets/stagekit-v2" ./stagekit && cd ./stagekit
npm i                                   # 只有 puppeteer-core 一个依赖
node qa/shots.mjs 5.0 22.6 --out chk    # 单点抽帧（带 HUD/字幕），改完一场先看
node qa/rigshot.mjs chk/rig.png         # 抓 rig_test.html 人物样张（改人物造型先看它）
node qa/preflight.mjs --step 0.1        # 六检：取词/落位/布局/片名/色板/层序
node render.mjs --out frames            # 全片 30fps
```

**新集开工清单（69 集验证过，按顺序走）：**

1. 从上一集 `工程/*/stagekit`（或 `assets/stagekit-v2`）整份复制 → `kit68.js` 复制改名 `kit{集}.js`（**内容零差异**：它是跨集共享的 UI 道具层，别往里堆本集道具）；复制后 sed 把内部 `./kit75.js` 等相对 import 与 `film/_h75.js` 一起改成新集号、上集缺的 `ui.js` 补拷；本集实物道具另写 `props{集}.js`（样例 `props69.js`）。
2. **别复制 `node_modules`**：上一集那份是指向另一台机路径的符号链接（68 集 → `/Users/lwt/...`），换机就失效。在本工程里 `npm install puppeteer-core@23`（约 1 分钟）。
3. `subs.js` 由 `03-配音.srt` 生成：`python3 qa/gen_subs.py ../../../03-配音.srt --out subs.js`（69 集 116 条；不要手改时间）。
4. `bgm.m4a` 用 `assets/bgm/松弛科普背景音.m4a`（142.000s / 3,449,036B）拷进 stagekit，别去别的机器找。
5. `main.js` 写完 `TL`（每段 `from/to/name`）→ `node qa/gen_ranges.mjs` 生成 `qa/ranges.json`（check_static 的场次表）。

v2 文件分工（v1 的 lib/ui/rig 仍保留在 `assets/stagekit/`，对应关系见该目录）：

| 文件 | 职责 |
| --- | --- |
| `lib.js` | 缓动、配色 `C`、图元、`kf()`、`motes()`、`flatBg()` |
| `rig2.js` | `Actor(o)` 可驱动人物：`side` 正侧面 3.1（极简侧脸 + 露耳发型 + 长袖 + 水滴手 + 直筒裤 + 小扁鞋，脚底仍落 local y≈126 兼容 `standY`）、两骨 IK、`flip` 镜像、`shoulder/head/lean/armL/armR/legL/legR`、`style`（quiff/sweptBack/short/pony/bun/elderShort/elderBun/bob/cap）、`sleeves/shoeCol/headScale`，配件 `backpack/apron/hold:'folder'`。造型依据见 `references/character-drawing.md` 第 10 节 |
| `rig_test.html` + `qa/rigshot.mjs` | 人物造型样张（站姿 / 指人 / 抬手 / flip / 成片比例），改 rig2 前先在这里迭代 |
| `stages.js` | `stander(o)` 站姿人物（透传 Actor 参数，`side:true` 即侧面） |
| `kit.js` | 通用道具：`windowBox` 窗、`plant` 盆栽、`moneyBundle` 钱捆、`bucket` 桶、`stageShell` |
| `kit68.js`（复制到新集改名 `kit{集}.js`，内容零差异） | 跨集共享的 UI 道具层：`COL` 色板、`pill`、`paper`、`chapterTab`、`stampBox`、`ico`、`arrow`、`drifter` 尘点、`pulseRing`、`show/ap` 入场工具。`kit69.js` 与 `kit68.js` 逐字节一致——别再往里堆本集道具 |
| `props{集}.js` | 本集专用实物道具（样例 `props69.js`：`folder / folderStack / sheet / pinTag / slip / woodSign / building / balance / gaugeBar`）；桌子、天平、楼、挂牌这类「实物」放这里 |
| `film/part1-4.js` | 场景数组（每场返回 `{node, update(t, local)}`），25 场样例可直接照着改 |
| `subs.js` / `main.js` | 字幕表（`qa/gen_subs.py` 从 03-配音.srt 生成，勿手改时间） / `TL` 时间轴 + `renderAt(t)` + `TOTAL` + 左上常驻合规名片与段落胶囊。**时间轴暴露在 `window.__tl`（不是 `window.TL`）** |
| `qa/` | `preflight.mjs` 六检、`shots.mjs` / `scene_shots.mjs` / `some_shots.mjs` 抽帧、`diag.mjs` 页面报错、`gen_ranges.mjs`、`check_static.py` + `check_static.mjs`、`contact_sheet.py`、`gen_subs.py`、`encode_mix.sh`、`palette.json` |

**唯一不可破的约束：画面是时间的纯函数。** `renderAt(t)` 里禁止 `requestAnimationFrame`、`Date`、`Math.random()`。同一个 t 永远出同一帧——这是断点续渲、改一帧不重跑全片、以及 QA 逐帧比对的前提。

## 制作流程

1. **定节拍表再写稿。** 先按 `references/film-grammar.md` 的 77 槽结构拉出 `TL`（`from/to/name/make/hud/clock/subs`），再填内容。别写完稿再想分镜。
2. **布景先行。** 在 `stages.js` 里把场景画到"去掉所有人物也成立"的程度：家具、光源方向、地面分层、远景天际线。人物是后加进去的。
3. **一场一场写 `update(t, local)`。** 每场返回 `{node, update}`，`local` 是场景内秒。所有动作都用 `kf(local, [[t, v], ...])` 写成姿态链，不要写单段 tween。
4. **人物按 `references/motion-craft.md` 的四条规矩摆。** 演动作的镜头给背影，一个动作拆 4–6 个姿态，颈先动、躯干后跟，末端不收干净。
5. **登记音效 cue**（`actions.json`），走 `shouzhuo-sfx` 的 `scripts/render_sfx.py` 渲四引擎 wav，再与 BGM 混。cue 表按「场号 + local 秒」登记、再用 `main.js` 的 TL 起点换成全片秒（`qa/gen_actions_69.py` 是这种写法：时间轴一改 cue 自动跟着挪）。
6. **过 QA（下一节，必过），再编码。**
7. **收尾四件套（每集同款）**：成片 `cp` 回集根命名 `<集名>-创意片.mp4`；接触表 `<集名>-接触表.jpg`；工程里写 `README.md`（出片链路 + 本集坑）；回填 `_index.json` 的 `assets.video / covers / engine / sheet`。

## 动作演绎四条硬规矩

细则、数值和反例在 `references/motion-craft.md`，这里是判据：

1. **演动作的镜头不给正脸，一律正侧面。** v2 用 `stander({side:true})` / `Actor({side:true})`；v1 老工程至少用 `personBack()` / `buildActor({back:true})`。极简画风画不了五官，正面一张空白脸再大的动作也像纸片。
2. **一个动作 = 4–6 个姿态的链，中间不留静止帧。** 坐起不是"躺→起→停"，是"平躺 → 只抬头 → 折起 45° → 坐直（路过）→ 探身够东西 → 举高"。末端**不收干净**，停在半路让下一个动作接着起。
3. **折叠顺序要物理对。** 头先动（绕脖子根，不是绕头心），躯干后动，腿和被子不跟着躯干转。
4. **人物不动时，让小元素动。** 手机屏 0.33s 换一张、手指持续划屏、余烬飘、鸟扇翅——眼睛被小东西钉住，就不会觉得"卡住了"。
5. **远景的情绪要靠剪影，不靠微表情。** 人物在画面里只有 500px 高时，肩线 ±5px 只占 1%，观众看不见。远景要演情绪，改成"手臂张开搭在东西上""整个人前倾"这类**轮廓会变**的动作（实测：s06 天台 7 秒情绪弧，肩线没人看得出，手搭栏杆一眼就懂）。

## 长戏怎么写（3 秒以上的一场）

短的 3–7 秒靠"姿态链"就够；超过 5 秒必须有**形状变化**，否则观众会觉得卡住。可复用的结构是四拍：

1. **落位（0–1.3s）**：人站定/坐定，手脚在原位，只有呼吸（`sin(local*k)*1~1.5`）。
2. **一个"搭上去"的动作（1.3–2.5s）**：手搭栏杆、手插兜、坐下、靠墙。这一步定义这场戏的空间关系。
3. **情绪（2–3.5s）**：肩塌 + 头低 + 躯干前倾三件套同时给，幅度宁大勿小；**用 `stander` 逐帧改，别用静态 `personBack`**。
4. **转折（3.5–5s）**：头抬起来 / 转身 / 迈一步。之后停在新的姿态上，只留呼吸，别再回原位。

## QA 链路（出片前必过）

```bash
node qa/diag.mjs                                 # 页面报错 READY / TOTAL + CONSOLE 报错（负宽 rect 等）；render 只报 15s 超时，这里一秒看到 Unexpected token
node <SKILL_DIR>/scripts/lint_film.mjs film/part*.js   # 静态查：pin/tag 建了没 appendChild、prog 第三参写成时长（75 集踩过）
node qa/shots.mjs 55.2 92.2 --out chk            # 改完一场先抽 2–3 帧放大目视（构图/压字/穿模）
node qa/some_shots.mjs 9 23                      # 只抽指定场（场末前 0.45s 一帧）
node qa/preflight.mjs --gen-palette              # 加了新色值（包括 flatBg 底色）后必须重生色板
node qa/preflight.mjs --step 0.1                 # 六检：取词/落位/布局/片名/色板/层序，全过才往下
node qa/gen_ranges.mjs                           # TL → qa/ranges.json（check_static 的场次表）
node qa/scene_shots.mjs qa/scenes > qa/scene_shots.log 2>&1   # 逐场场末一帧 → 拼总览（全片一眼过）；别接 `| head`，SIGPIPE 会只写几张就退出
node render.mjs --qa --step 2 --out qa_frames    # 隐藏 HUD/字幕的 QA 帧（改完 film 必须重渲，旧帧不算）
python3 qa/check_static.py qa_frames             # 静置必须 0.00%（要 numpy+PIL；没有就 node qa/check_static.mjs qa/frames）
node render.mjs --out frames                     # 正式帧
python3 qa/contact_sheet.py demo.mp4 out.jpg --n 37   # 37 格总览（没有 PIL 用 ffmpeg 拼，见下）
```

v1 旧命令（`node render.mjs --from 0 --to 32.2 --out qa_frames --qa --step 2`）同样适用，参数以各项目 README 为准。

- **抽帧/渲染脚本已加首帧预热（80 集）**：Chrome headless 首次截图会丢一层混合图层（整片黑块），`render.mjs` / `qa/shots.mjs` / `qa/scene_shots.mjs` 先渲一张丢弃；`par_render.sh` 的 TOTAL 同时读 `main.js` 与 `film/plans.js`（80 集起 TOTAL 在 plans.js，只读 main.js 会静默 exit 1）。
- **最后一环别省（69 集教训）**：`qa/ranges.json` 必须已生成 + `qa_frames` 必须是**最后一次改 film 之后**渲的 + `check_static` 跑过并留结果。69 集三样都缺（ranges 没生成、机器没 numpy/PIL 跑不了 py 版、QA 帧还是改 film 之前的旧帧），漏了 12.0s 静置（s09 4.5s、s23 7.5s）。**这三项要在出片前逐项打勾。**
- **没有 PIL / numpy 的机器**（Mac mini 的三个 python 都没有）：
  - 静置检测：`node qa/check_static.mjs qa/frames`（Node 版，内部 ffmpeg 转 480×270 灰度，口径、判定、exit 1 与 `check_static.py` 一致）
  - 接触表：`node qa/scene_shots.mjs` 出 27 张后 `ffmpeg -y -framerate 1 -start_number 1 -i qa/scenes/%02d.png -vf "scale=560:315,tile=9x3" -frames:v 1 接触表.jpg`
- **场子写长了容易静置**：update 里最后一个 `ap(local, …)` 的 local 时刻要 ≥ 场长 − 1.5s。69 集 s23 是 15.5s 的场，动作 local 7.5s 就收工，后 8 秒干站被抓到 7.5s 静置。写完一场对一下 `to − from`。

- `--qa` 导出的帧**必须**是没有 HUD、字幕、章节标签的干净画面，否则"字幕一直在变"会让静置检测假通过。
- `check_static.py` 口径：15fps 采样、1.5s 窗口、裁掉 y<110 与 y>950；窗口内相邻帧最大像素差 < 10 且变化像素占比 < 0.02% 判为静置。**任何一段 ≥ 1.5s 静置就 `exit 1`，回去给那段加动作。**
- `qa/ranges.json` 是场次表，由 `node qa/gen_ranges.mjs` 从 `main.js` 的 `TL` 生成（单一真源，别手改）；`TL` 每段要写 `name`。
- 时间轴一改，`qa/actions.json` 里受影响的 cue 必须跟着复核——**旧 cue 对不上新动作是这套流程最容易漏的坑**。

## 编码与混音口径（68/69 定稿，别再退回 v1 的数）

视频（先出无声，再混音）：

```bash
ffmpeg -y -framerate 30 -i frames/%05d.png \
  -c:v libx264 -preset slow -crf 10 -tune animation -pix_fmt yuv420p -movflags +faststart _silent.mp4
```

三轨混音（模板 `scripts/encode_mix.sh`：拷到 `qa/encode_mix.sh` 后 `bash qa/encode_mix.sh`；DUR 自动从 `03-配音.mp3` 取）：

- 人声：`pan=stereo|c0=c0|c1=c0,asplit=3`（BGM 闪避 / SFX 闪避 / amix 各一路；直接写两次同 label 会悄悄掉 3dB）。
- BGM《松弛科普背景音.m4a》（源文件 `assets/bgm/松弛科普背景音.m4a`，142.000s）：`atrim=0:142,asplit=2` → `acrossfade=d=1.5` 循环铺满 → `atrim=0:DUR+0.3` → `afade in 1.5 / out 4 (st=DUR−4)` → `volume=-9dB`。
  - **循环天花板：两段 282.5s / 三段 423.0s / 四段 563.5s**（每加一段净增 140.5s）；`encode_mix.sh` 已按 DUR 自动切 ≤282.5 两段、≤423 三段、>423 四段（78 集 423.996s 首用四段），不用手改滤镜；编完必看 `ffprobe` 时长是否等于 TOTAL，短了就是 BGM 段数不够被 `-shortest` 剪尾。
- BGM 闪避：`sidechaincompress=threshold=0.03:ratio=5:attack=20:release=420`。
- SFX：`volume=0.6`，单独一路人声侧链 `threshold=0.03:ratio=5:attack=12:release=280`。
- 合并：`amix=inputs=3:normalize=0:duration=first` → `alimiter=limit=0.891:level=disabled`（**`level=disabled` 不能省**，否则限幅器把峰值拉回 0dB）。
- 封装：`-c:v copy -c:a aac -b:a 192k -ar 48000 -ac 2 -shortest -movflags +faststart`。
- 交付前核：`ffprobe` 1920×1080 / 30fps / h264 / aac 48k 立体声 / 时长对；`ffmpeg -i 成片 -af volumedetect -f null -` 的 **mean ≈ −21.0 dB、max ≈ −1.3 dB**（跟纯配音一致＝人声没被拉低，BGM 闪避后约 −37dB）。

## 每集收尾：复盘迭代（鹿哥 2026-12-19 定）

每集交付后必做一次短复盘，只问三句：① 本集哪里卡壳 / 目检被打回（有没有下一次能防住的坑）？② 哪条旧规矩这集没用上甚至帮倒忙（该删该改）？③ 有没有这集做顺的新手法值得沉淀？

**防臃肿四则（宁缺毋滥）：**

- **分层归位**：SKILL.md 只留「每集都会用到」的流程、铁律、口径；细节手法进 `references/`；单集专用手法留在该集 `stagekit/README.md`，不回灌 skill；能脚本化的直接改 `scripts/`。
- **先查重，再替换**：新条目前先搜 SKILL.md / references 有没有同义条 —— 有就改写旧条目（替换，不追加），没有才加。同一坑第二次出现，说明文字没拦住，必须转成 preflight / check_static 的断言。
- **增量预算**：SKILL.md 每集净增 ≤ 10 行，超了先删/并旧条目；「别再试」的事不回流。
- **模板级修复必须同步回流**：改在单集 `stagekit/qa/*.sh` 或 `film/*` 的通用修复（滤镜/脚本/流程），当轮必须同步到 skill 的 `scripts/` 与 `assets/stagekit-v2/`，并在 SKILL.md / pitfalls 写明首用集号；只提单集不回流＝下一集必重踩（78 集 4 段 BGM 只改单集就漏过一轮）。
- **汇报一句**：复盘完给鹿哥说清「改了哪几处 / 删并了什么 / 为什么」，没值得改的就直说「本集无新增」。

## 已知短板（下一轮从这儿接）

第 1 轮列了六条，第 2 轮解决四条、判死一条、留一条待定。下面是当前真实状态：

**已解决，别再当坑踩：**

- **3/4 侧后发型跳帧** —— `rig.js` 现在三段式：`yaw>0.62` 用 `HAIR_SIDE`、`yaw>0.30` 用 `HAIR_QUARTER`、其余正面。过渡连续。
- **手没有朝向** —— `hand(cx, cy, w, fill, len, w0)` 支持手掌角度（`w` 度，0=向下）。`person()` / `personBack()` / `buildActor()` / `waker()` / `stander()` 全都接了 `wristL` / `wristR`。不传就退化成圆点，旧代码不用改。
- **情绪没通道** —— `shoulder` 参数（-1 塌 / +1 耸，±5px，塌肩时整个人缩 6px）+ `head` 角度 + `lean` 前倾。**但记住上面第 5 条硬规矩：远景无效，只有近景能用。**
- **长戏没验证** —— s06 做到 7 秒四拍结构（见"长戏怎么写"），全片 32.2s 实测过静置 0.00%。

**判死，别再试：**

- **在下铺做"坐 → 站"** —— 几何上不成立。`bedY=682`、地面 900、腿长 120，站着时胯部要在 780，**比床面还低 98px**。下铺没有任何站立空间。要"下床"必须换机位（镜头下沉或人横移出床），别在原地硬凑。

**已拍板（2026-12）：**

- **正脸空白脸怎么处理** → 人物一律**正侧面剪影**（`rig2.js` 的 `side: true`），不给正脸、不做斜 3/4。手臂只在前后一个平面里摆，肘弯 `+elbow`，IK `bend = -1`，从根上避免手臂扭曲/交叉。
- **侧面人物 3.0「永恒世界风」（2026-12-17 鹿哥要求对标抖音「永恒世界服务器」后定版）** → 拆解 65 帧原片后定稿：蛋形空白头（27×34.6，**连鼻尖、耳朵都不画**）+ 整块实心头发压住额头（`style: short/bob/pony/bun/swept/cap`）+ 细脖子（宽 9）+ 同色长袖套头衫（袖盖到腕，`sleeves:'short'` 仅作特例）+ 腕末小水滴手 + 细直筒裤 + 小扁圆头鞋（长约 20、高约 10，无鞋底条、无浅色底）；6.76 头身、总高 ≈234 local（**脚底仍落 126**，`standY(floor,s)=floor−111.9s` 不用改，压的是上半身不是拉腿）；四肢细长杆（臂 5.0→4.2→3.6、腿 7.4→5.6→6.1→4.2）。旧 2.0 的凸鼻大耳、短袖露臂、粗四肢、运动鞋全部废弃。**改人物先看 `references/character-drawing.md` 并在 `rig_test.html` 抓样张。**
- **侧面人物 3.1「生图复刻」（2026-12-17 晚鹿哥确认"可以，就这样"）** → 路线改为先生成 8 个年龄/职业/性别角色设定图（暖白底无描边平涂），取样配色后用代码逐个复刻：极简侧脸（小鼻梁小下巴、无眼无嘴）+ 露耳（仅 quiff/sweptBack/bun/elderShort）+ 新发型 `quiff/sweptBack/elderShort/elderBun`（旧 `swept` 名保留别名、`cap/bob` 保留）+ 短颈（neck y−74/h16.2，**领口必须后画盖住脖子**）+ 略粗四肢与放大 1.2 倍手 + `headScale`（side 默认 1.06、小孩 1.16）+ 配件 `backpack/apron/hold:'folder'`；老人靠 `lean9~11 + head7~9 + shoulder−0.25` 出驼背。脚底 126、IK、非 side 分支不变。数值/色板/配方见 `references/character-drawing.md` 第 10 节；3.0 引擎备份 `assets/stagekit-v2/rig2-v3.0.bak.js`。
- **左上角常驻合规名片（2026-12-17 鹿哥确认保留）** → `makeSegHUD()` 画 452×124 深色半透明名牌（左金条 + 三行：`林文韬 · 保险经纪` / `明亚保险经纪有限公司湖南分公司` / `执业证号 26050043011180062023004176`）+ 右上金底黑字段落胶囊。**逐字照填，不改名、不缩写**；原「段落」黑盒废弃。`chapterTab` 统一 `translate(510 46)`，preflight 的 `HUD_L = {36,30,500,160}`。
- **背景音口径（2026-12-17，SFX 三轨 2026-12-18 69 集补齐）** → `松弛科普背景音.m4a` 两段（DUR>282.5s 自动三段）`acrossfade d=1.5` 循环铺满全片 + `afade in 1.5 / out 4 (st=总长−4)` + `volume=-9dB`；人声 `pan=stereo|c0=c0|c1=c0`；`sidechaincompress=threshold=0.03:ratio=5:attack=20:release=420` 闪避（闪避后 BGM 均值比人声低约 17dB）；SFX `volume=0.6` + 单独一路人声侧链 `attack=12/release=280`；`amix inputs=3 normalize=0` + `alimiter=limit=0.891:level=disabled`；视频 `-c:v copy` remux。完整链与模板见 `scripts/encode_mix.sh`；BGM 源文件已收进 `assets/bgm/松弛科普背景音.m4a`。
- **表格/卡片版式怎么处理** → 一律改场景化：见上面「两条导演铁律」的翻译对照表。
- **质感档（2026-12-22 鹿哥确认）** → 旧「无渐变 / 无五官剪影 3.1」只是信息图档；质感档新集默认：`grad()` 渐变只建景期调用（`update()` 里禁调，会破坏纯函数）、`person2()` 带五官含眨眼/口型（anchor:'foot'|'hip'）、`backHead()` 6 种发型+原点在头心且呼吸要带 `translate(cx cy+dy)`、前景虚化 `filter="url(#blur18)"`、不用 SVG `transform-origin` 做呼吸。**质感档 v2（同日拍板「1-9 都做」）**：`SHOTS` 镜头表 + closeUp 相机（`cam:{cx,cy,k}`，视口别越界/别把大字带压进字幕区）、cut/dissolve/zoom/push 转场、`typo.js` 花字/标注/爆炸贴纸/脉冲环/火花、纸纹 `grainPattern()`、跨场 `GRADES` soft-light 罩色、`actions.json` 音效 cue（whoosh.direction 只认 ltr/rtl，typing 要 text）、无配音两轨混音口径。细则与踩坑 `references/texture-v2.md`、模板 `assets/stagekit-texture/`。
- **质感档 v3「表演优先」（80 集重做后定版）** → 动作改用有物理感的动词：人物的手真伸到实物上（`film/act80.js` 的 `handAt` 两骨 IK + `popIn/dropIn/unfold/flipTo/shakeIt/squash/toss/tickUp/gavelHit`，已回流模板），别只用 `slideTo` 淡入+位移；初 opacity 0 的节点必须在 update 里每帧写 opacity（跳帧渲染下漏写就永远不显示）。细则见 `pitfalls.md`「80 集 v3」。
- **质感档分镜安全区（78 集 167 镜验证）** → k≤1.36 才装得下整张 560–690 高的纸/板（cy 取纸中心）；k≥1.5 是细节特写，视口顶要落到标题下沿以下、底签要高于字幕带；left-origin 收据横排 x 是左边缘；长镜最后 1.5s 给道具留 5–7px sin 呼吸防静置。细则见 `references/texture-v2.md`。 **80 集补**：镜头越界（cx<960/k、cx>1920−960/k，cy 同理）会露画布外黑边 → `camTransform` 前用 `clampCam()` 钳制；a 镜尾段同样要留常驻微动（只补 b 镜不够）。
- **check_static.py 兼容 ranges 的 name 字段** → `r.get('id', r.get('name'))`，已回流 `scripts/` 与 `assets/stagekit-texture/qa/`（78 集首用）。
- **并行渲染脚本 `scripts/par_render.sh`（79 集回流）** → 合并块的 TOTAL 不再写死旧集数字，自动从 `main.js` 的 `const TOTAL` 读；渲前查磁盘余量 <6GB 直接停（全片 12872 帧 + 15fps 静置 6436 帧约占 10GB，旧集 `frames*/qa_frames*` 确认交付后可清）。

**还没动：**

- **`mateSeated` 室友还是正面** —— 它是"抬头看主角一眼"的戏，改背影会丢表演，取舍未定。
- **换装不换人** —— `person()` / `stander()` 都接受 `shirt/pants/hair`，逻辑现成，但样例只有一个宿舍、没有换装的叙事位置。搬到保险口播里会有（工装 / 西装 / 病号服串三场）。

## 参考文件

- `references/character-drawing.md` — 人物画法拆解（对标抖音「永恒世界服务器」+ 3.1 生图复刻）：比例表、发型/长袖/水滴手/小扁鞋、取样色板、站走坐姿、构图、版本 checklist、rig2 数值映射；**第 10 节是当前 3.1 的覆盖项（新发型/配件/headScale/老人姿态/配色），改人物造型前先读第 10 节。**
- `references/motion-craft.md` — 动作与场景演绎：原片五条结论、13 条手法、`waker` / `stander` 的数值与参数表、骨骼/IK 的正解与反例、远景剪影原则。**改人物动作前先读这篇。**
- `references/film-grammar.md` — 视觉规格（配色/字号实测）、镜头语法、77 槽节拍表、叙事模板、搬到保险口播怎么改；**第八节「场景优先」含画面感六条、母题库、分镜四格，写新场前先读。**
- `references/pitfalls.md` — 已踩过的坑清单（SVG 属性、坐标系统、编码、脚本兼容性），动手前扫一眼能省半天。
- `assets/stagekit-v2/` — **新片用这份**：rig2 侧身人物 + 道具库 + 25 场成片样例 + QA 全套脚本；`props69.js` 是实物道具层样例。
- `assets/stagekit-texture/` — **质感档模板（2026-12-22 v2）**：`film/fx.js` 2.1（grad / glow / softFill / grainPattern / person2 / backHead）+ `film/typo.js`（huazi / callout / burst / ring / sparks）+ `film/act80.js`（v3 表演动作库：handAt IK + popIn/dropIn/unfold/toss…）+ 4 场景 11 镜示范（窗口×3 / 夜桌×2 / 宣传栏×3 / 讲堂×3）+ `main.js`（SHOTS 表、closeUp 相机、转场、HUD、字幕、GRADES、纸纹）+ `qa/`（含 actions.json 20 cue），可整体拷走改集；复跑见 `references/texture-v2.md`。
- `references/texture-v2.md` — 质感档说明书：六条放宽对照表、fx.js API、合成约定与试片踩过的坑、复跑命令。
- `assets/stagekit/` — v1 六场景样板（宿舍/天台），历史参考。
- `assets/bgm/松弛科普背景音.m4a` — 这个系列的 BGM 源（142.000s / 3,449,036B），每集拷成 `stagekit/bgm.m4a` 用。
- `scripts/` — `preflight.mjs`、`shots.mjs`、`scene_shots.mjs`、`some_shots.mjs`、`diag.mjs`、`gen_ranges.mjs`、`check_static.py` + `check_static.mjs`（无 numpy/PIL 用）、`contact_sheet.py`、`gen_subs.py`、`encode_mix.sh`。
