# style-spec · 画面硬规格（王嘉恒 Jaycen 像素金融科普 · 纯代码复刻）

样板：ep01《保险公司拿你的钱去干什么了？》（3 分 12 秒 / 10 镜 / 67 句 / 5 章）。数值全部与 `scripts/film_kit.py` 一致，改底座前先对照本页。
2026-12-22 v2：拆完王嘉恒四条后新增 §3 大字标注、§8 密度与转场五式、§11 知识装置组件表；硬规格（画布/字幕/章节条/名片/镜头固定死）未动。
2026-12-22 v3：新增 §12 场景皮肤库、§13 动画预设层、§14 数据图表面板、§15 预检、§16 发布套件、§17 角色扩充预览（预览版未并入默认造型）；硬规格一条未动，ep01 旧画面零回归。

## 1. 画布与字体

| 项 | 规格 |
| --- | --- |
| 逻辑画布 | 480×270（`LW, LH`），场景/人物/道具/图标全在这个坐标系里画 |
| 放大 | `Image.NEAREST` ×4 → 1920×1080（`W, H`；`ZM = 4`） |
| 帧率 / 时长 | 30 fps；`n = round(DUR * FPS)` 帧 |
| 字体 | Zpix.ttf（`film_kit.py` 同级 `fonts/`，或 `FILM_KIT_FONT`）；`F(sz)` 带缓存、`FK.tw(d, text, size)` 量宽 |
| 逻辑字级 | 12 / 24 最脆；8 用于极小招牌字（如「九十八收」）；`P(d, xy, text, size, fill, anchor="la")` |
| 1080p 叠加层 | 大字标注 / 字幕 / 章节条 / 名片直接在 1080p 画布上画（**不做小画布放大**） |

## 2. 调色板

| 名 | 值 | 用途 |
| --- | --- | --- |
| INK | `#0b0e14` | 最深底 |
| GOLD / GOLD_D / GOLD_L | `#ffd23e` / `#b08a3a` / `#fff3b0` | 主强调金（金币、数字、高亮） |
| CREAM / CREAM_D | `#f6f1e6` / `#cfc6b2` | 浅底文字 / 次级 |
| RED / RED_D | `#d4553e` / `#8f2c1e` | 警示、红章、K 线 |
| TEAL | `#59c2d6` | 银行/冷色点缀 |
| WOOD_D / WOOD / WOOD_L | `#3a2616` / `#6b4526` / `#9a6a3c` | 木桌、牌匾、木架 |

角色专用色（`film_kit` 常量，别改）：
- 主角：`H_OUT #150e0b` `H_HAIR #4e4747` `H_HAIR_HI #524b4b` `H_HAIR_DK #423a43` `H_FACE #ad7c53` `H_FACE_DK #985b3e` `H_CHEEK #9b5d42` `H_FACE_DARK #202524`（竖缝眼+下巴阴影）`H_SCARF_G #5c824e` `H_SCARF_Y #b49f28`
- 黑团：`BLOB_HEAD #1a2a3a` `BLOB_BODY #0b1220` `BLOB_RIM #f0dcae` `BLOB_EYE #3f7388` `BLOB_EYE_HI #a9d9e8`
- 表演别名：`HERO_OUT / HERO_SKIN / HERO_SKIN_D / HERO_SL / HERO_SL_D / HERO_CUFF`

## 3. 1080p 叠加层（每帧都叠；顺序：大字标注 → 字幕 → 章节条 → 名片）

### 大字标注 `draw_big_label`（v2，opt-in）
- 挂在 `Episode(labels=[{t0,t1,text,hl,style,pos}])` 或直接调用；**一句一条、≤14–16 字**，不堆叠、不做浮空字墙
- 字号 92px（`BIG_FONT_SIZE`），超宽自动缩到 ≥64px（左右各留 60px）；0.14s 上滑 12px 入场
- `style="ink"`：黑字 `#141414` + 白描边 4px + 关键词橙 `#F08A2C`（浅底/纸面/白天场景）
- `style="light"`：白字 `#FBF7EE` + 深描边 4px + 关键词黄 `#F6B62C`（深底/夜景）
- `pos="low"` y≈800（字幕上方 100px）/ `"mid"` y=480 / `"top"` y=150；**默认 low，别压左上名片（0..135×0..50）**
- `text` 也可传分段 `[("免费从来不是","w"),("没人付钱","y")]` 精确控制每段颜色

### 字幕 `draw_subtitle`
- Zpix 72px，顶部 y = 948（`SUB_Y_POS`），整行水平居中
- 白字 `#FBF7EE`（w）/ 黄字 `#F6B62C`（y）；**16 向黑描边**，偏移 ±4.6px（`_SUB_OFFS`）
- 入场：0.12s 内从下方 10px 上滑（`eout`）
- 停留：`cue_end(i) = min(C(i+1) − 0.06, ends[i] + 0.32)`；最后一句 +0.9s
- 一句 ≤ 20–22 字，一屏 2–3 个黄词（ep01 旧基线 16 字 / 1–2 词）

### 章节条 `draw_chapter_bar`
- 顶部黑底 `(5,7,10)`，高 54px；Zpix 36px；**3–6 个 tab**
- 章节名区 x0=110 → x1=W−110 均分；当前章白 `(250,250,248)` + 黄下划线 `(246,182,44)` y=46..50（左右各缩 26px）；已过章灰 `(138,142,150)`；章间 2px 竖分隔 `(70,74,82)` x=各章起点
- 长章名（「第一章·解锁年数」式）超宽自动逐级缩字号 36→22，别硬撑出框
- 切换时刻 `chap_t` = 每章第一句 `C(first) − 0.16`（第 0 章 0）

### 左上角名片 `draw_namecard`（常驻，合规展示）
- 位置 x=36, y=66，尺寸 **484×122**；0.35s 从左滑入（`eout`，起始 −520px）
- 金色切角边 `(240,194,92)`，深底 `(12,16,24)`，顶部高光 `(255,236,180)`
- 头像 72×72 @ (x0+16, y0+22)（`draw_avatar`：同款主角配色）
- 行1：`林文韬` 32px 白 + ` · 保险经纪` 24px `(196,202,214)`
- 行2：`明亚保险经纪有限公司湖南分公司` 22px `(176,184,200)`
- 行3：`执业证号 26050043011180062023004176` 20px `(142,150,168)`
- 口播自我介绍 / 片尾落版用「林见鹿」——名片不改（鹿哥 2026-12-15 明确）
- 默认 `Namecard()` 就是这套；换人只改 `FK.Namecard(...)` 参数

### 右上角栏目角标
- **不要**（鹿哥 2026-12-22 明确去掉「保险Online · 玩家图鉴」）。`draw_logo()` 留在 kit 里，`Episode(show_logo=False)` 默认不调用。别再建议加回来。

## 4. 夜市 A 壳（`film_kit` 第 5–6 节）

- `init_shell()` 幂等；`street_bg(t)` 返回 `(img, d)`：夜市街景 + 三盏绿罩吊灯（`LAMPS`）+ 9 个灯笼（`LANTERNS`，轻摆）+ 星星闪烁 + 灯光明暗 `flick`；含鱼铺/面包房/两层小楼/铁匠铺/九十八收摊/砖地/长桌/两把木椅（全部逐像素对齐参考片 29s 定帧）
- `dust(d, t, n=28, seed=5, col="#ffe6a8")`：常驻飘尘（唯一允许的"无脑常驻微动"）
- `hanging_board(d, x0, y0, x1, y1, t)` 翻牌屏木棚（ep01：196,30,340,118）
- `premium_box(d, cx, y_bottom, lid_open, t)` 保费木箱（ep01：cx=240, y_bottom=174）
- `draw_policy(d, cx, y_bottom, t, glow=0, seal=False, seal_u=0)` 保单卷轴（ep01：cx=296, y_bottom=174）
- `draw_coin_stack(d, x0, x1, y_bottom, n)` 金条摞
- `draw_hero_left(d)` 左椅主角侧脸（阶梯侧脸，**不许简化**；鹿哥 2026-12-22 批过"既然要画就好好画"）

## 5. 角色表演（每镜都得出戏）

| API | 说明 |
| --- | --- |
| `hero_perform(d, t, acts)` | 眨眼常驻（3.1s 周期眨 0.13s）+ 按 `acts=[(t0, t1, "point"/"raise"), ...]` 出手 |
| `"point"` | 手臂伸出指向右边（指牌/指桌/指木架） |
| `"raise"` | 举手挥动（`sin(t*7.5)` 摆 ±2px） |
| `draw_blob2(d, t, pop=1, squash=0, eyes="open"/"squint"/"closed")` | 右椅黑团：`pop` 弹出、`squash` 压扁（0..1，金板拍下）、`eyes` 挤眼/闭眼 |

ep01 用法参考：主角指牌 `C(2)..C(3)+1.3`、指吊牌 `C(5)`、摊手、挥手；黑团 `C(8)+0.6` squint、`C(64)` 金板拍下压扁闭眼 + `C(65)` 回弹 `(1-eout(v))*cos(v*5.2)`。

## 6. 逻辑画布原语

| API | 用途 |
| --- | --- |
| `P(d, xy, text, size, fill, anchor, stroke, stroke_fill)` | 逻辑字 |
| `panel(d, x0, y0, x1, y1, fill, border, hi, cut=2)` | 切角面板（深底+金边+顶高光） |
| `tag_plate(d, cx, cy, text, size=12, fill, ink, pad=7, h=16, border)` | 实心吊牌（按字宽自适应），返回宽度 |
| `coin(d, cx, cy, r=3, c1, c2, c3)` | 单枚金币 |
| `flow_coins(d, pts, t, t0, t1, n=5, speed=95, r=3, gap=0.13)` | 折线上流动金币（两端 0.14s 淡入淡出） |
| `along(pts, u)` / `pipe(d, pts, outer, mid, hi, w=3)` | 折线取点 / 带厚度管道 |
| `big_num(d, cx, cy, text, size=24, fill=GOLD, ink, stroke=1)` | 带 1px 深色描边的逻辑大数 |
| `roll_value(u, target, fmt)` | 滚动数字文本 |
| `dust(d, t, n, seed, area, col)` | 常驻飘尘 |
| `mini_icon(d, cx, cy, fn, size=13, dim=False)` | 把图标画在 44×44 再 NEAREST 缩 13px（列表行用；dim 压暗 0.42） |
| `vignette(arr, k, floor)` / `light_cone(arr, cx=266, ...)` | 背景压暗 / 冷光光柱（float32 H×W×3） |

缓动：`clamp / eout / eio / lerp / mix(c1,c2,u) / pop(t,t0,dur) / flash(t,t0,dur)`。

## 7. 图标库（`icon_*(d, cx, cy)`，中心点）

`icon_bank` 银行 · `icon_bond` 债券 · `icon_stock` 股票 · `icon_fund` 基金 · `icon_house` 不动产 · `icon_scroll_gear` 股权 · `icon_lawbook` 法条书 · `icon_shop` 门店 · `icon_envelope` 保单 · `icon_megaphone` 广告 · `icon_receipt` 费用单 · `icon_gear` 齿轮 · `icon_safe_mini` 保险柜
→ 列表行一律 `mini_icon(d, cx, cy, fn)`，**不用整块大图标占版面**。

## 8. 镜头语法（固定死镜头）

- **镜头不推不摇不呼吸**：整屏位移、缩放、漂移全禁；动效只做**物件动作**（金币流、数字滚动、翻页、盖章、指针、摇动/眨眼/挥手、黑团表情）。
- **切点写死在 `T_S*_END`**；`Episode(cuts, stage_fns, wipe_kind, wipe=0.42)` 自动处理转场窗口 `切点 ±0.21s`。
- **转场五式轮换**（`WIPE_KIND`）：
  - `push`：横向推屏（新画面从右推入）
  - `vpush`：纵向推屏（新画面从下推入）
  - `checker`：15px 棋盘格按伪随机顺序逐块揭开（`_wipe_checker`）
  - `cut`：硬切，不占窗口（`t >= tb` 直接切 B）；v2
  - `dissolve`：交叉叠化 0.42s 窗口；v2
  - 不要压黑、不要淡入淡出黑场。
- **v2 密度**：平均 ≤6s/镜（3 分钟片 ≥30–40 镜，参考 3.7–5.2s/镜）；每镜每 1–1.5s 一次可见变化；每集 ≥3 张新地图/场景皮肤（夜市 A 壳只做开场/收尾）。**不加 zoom / 整屏位移**。
- **ep01 的 10 镜结构**（v1 旧基线：19s/镜，别再照这个密度排；可参考场景与装置）：
  | # | 镜头 | 时间 | 场景要点 |
  | --- | --- | --- | --- |
  | 0 | stage_open | 0–28.95 | 夜市 A 壳：主角指翻牌屏讲两个大数，黑团冒出 |
  | 1 | stage_ledger | 28.95–39.66 | 账房宽景：牌匾 + 三只口袋分流（算盘、金币流） |
  | 2 | stage_safe_close | 39.66–52.88 | 准备金特写：176×150 大保险柜（转盘、借条、时间轴） |
  | 3 | stage_ledger | 52.88–67.00 | 回账房：第三只口袋（开销）+ 四张单子 + 打勾 |
  | 4 | stage_nap | 67.00–76.72 | 打盹近景：缩水金币、Zzz、齿轮、法律书 |
  | 5 | stage_lawbook | 76.72–80.00 | 翻法条书：《保险法》第一百零六条高亮行 + 放大镜 |
  | 6 | stage_stele | 80.00–97.92 | 法条碑：石青冷光光柱 + 四类去处卡 |
  | 7 | stage_alloc | 97.92–128.60 | 分配盘：6 行横向条 + 百分数（38.48 万亿） |
  | 8 | stage_ctrl | 128.60–155.68 | 监管室：仪表、红线 100%、绿弧「高出红线」、折线 5.4% |
  | 9 | stage_return | 155.68–191.9 | 回夜市：三格木架、金条横幅、黑团被金板压扁、落版 |
- 镜头内一切出现/变化都挂在 `C(i)` 上（"一句一个动作"）；每句之间必须有可测帧差（QA 静置阈值 0.02）。

## 9. 自建背景套路（ep01 各镜共用）

```python
BG = None
def build_xxx_bg():
    img = Image.new("RGB", (LW, LH), "#0f1a26"); d = ImageDraw.Draw(img)
    ... 画静态底 ...
    arr = np.asarray(img).astype(np.float32)
    arr = FK.light_cone(arr, cx=266)        # 需要冷光柱时
    arr = FK.vignette(arr, 0.36, 0.6)       # 四周压暗
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))

def init_xxx():
    global BG
    if BG is None: BG = build_xxx_bg()
```
逐帧：`init_xxx(); img = BG.copy(); d = ImageDraw.Draw(img); ...动起来...; return img`（底图只造一次，别每帧重算 numpy）。

## 10. 文字减负（对照 ep01 v2 的教训）

- 字只写在**实物**上（牌匾、纸、书页、标签、屏幕）；不做右侧多行浮空字墙。
- 列表行：`mini_icon` 13px + 12px 字 + 条/数字，行高 ≥ 16px。
- 逻辑画布上一屏最多 3 处文字块；大数字用 `big_num`（24px 带描边），不要用 12px 小字凑数。
- 一张卡/一块牌只讲一件事；看不清的字宁可挪到下一拍再出。
- 左上 0..135×0..50 是名片逻辑区（1080p 484×122@36,66）：弹窗/装置/大字标注别摆进去。

## 11. 知识装置组件表（v2，逻辑画布；全部 opt-in，不调就是 ep01 旧画面）

| 组件 | 签名要点 | 用在什么知识点 |
| --- | --- | --- |
| `popup_card` | `(d,cx,cy,w=156,h=72,date,body,title="系统提示",tag="! 弹窗",kind="info/notice/warn",u)` | 日期/事件弹窗（快讯、通知、警告） |
| `choice_ab` | `(d,cx,cy,left,right,picked,cursor,wrong,w=88,h=54,gap=12,tag="选项")` | A/B 二选一、选错打红叉+手型指针 |
| `layer_plaque` | `(d,cx,y,n,name,u,locked)` | 新一层解锁匾额（第 N 层） |
| `lock_vault` | `(d,cx,cy,locked=True,label,u)` | 保险柜上锁/解锁（钱被锁住） |
| `rule_reveal` | `(d,cx,cy,w,text,u,h=24)` | 隐藏规则翻牌（先说现象再翻出规则） |
| `fast_forward_chip` | `(d,cx,cy,year="2025.10",u,label="快进")` | ▶▶ 快进+年份，换年代/时间跳跃 |
| `timeline_calendar` | `(d,cx,cy,days=30,hi=0,label="每天 2 小时",u,cols=6,cell=11,gap=2)` | 时间账日历（30 天格子高亮若干） |
| `question_cards` | `(d,cx,cy,items,lit=0,u,w=116,h=46,gap=8)` | 片尾三问清单（逐张点亮） |
| `hud_checklist` | `(d,x,y,title,items,checked,w=132,u)` | 角落清单打勾（找谁/谈价/盯人） |
| `stamp` | `(d,cx,cy,text="停工",color=RED,size=22,angle=-10,u)` | 红章盖下（停工/套牢/暴雷） |
| `draw_crowd` | `(d,x0,x1,y,n,seed=0,kind="heads/stand",palette,t)` | 群演：一排脑壳或站立小人（代表一群人） |
| `resource_bar`（v3 补件） | `(d,x,y,items,lit=None,title=None,cell_w=112,h=28,gap=4,u)` | 顶部三格资源条：`items=[("利润","100"),("价格","10000"),("年数","?")]`；`lit` 每格 bool/0..1 逐格点亮；避开左上名片区，放顶部右侧 y≈54–100 |
| `concept_card`（v3 补件） | `(d,cx,cy,concept,kicker="今天，你的金融世界观又亮了一块",w=232,h=96,u,tone="dark/paper")` | 概念金句收藏卡：底部「已点亮」小标，可截图传播；片尾收束或章节揭晓用 |
| `next_episode_card`（v3 补件） | `(d,cx,cy,next_text,kicker="下一局",w=300,h=44,u,tone="dark/paper")` | 下局预告卡：金色「下一局」吊牌 + 像素箭头 + 文案；文案过长自动缩略加「…」 |

配套新转场：`cut`（硬切）、`dissolve`（叠化 0.42s），写进 `Episode(wipe_kind=[...])` 与 `stage_fns` 等长即可。组件图板见 `examples/v2_component_sheet.py`。
## 12. 场景皮肤库 `scene_kit.py`（v3，6 套壳）

统一接口 `(img, d)`（和 `street_bg(t)` 一样），**背景只画地方不写本集台词**；`numpy` 只算一次、进 `_BG_CACHE`，逐帧 `img = BG.copy()`。

| API | 画面 | 底色 / 配套 |
| --- | --- | --- |
| `paper_bg(t, tone="cream")` | 浅奶油方格纸：细格线 + 纸张颗粒 + 暗角 + 浮尘 | 浅底；配 `ink` 大字标注、`chart_kit(theme="light")`、纸面装置；`tone` 可选 `cream / cool / kraft` |
| `desk_bg(t)` | 账房桌面：墙板 + 书架 + 吊灯暖光锥 + 木桌（暖深底） | 深底；配 `light` 大字标注、`chart_kit(theme="dark")`；账本/保单道具 |
| `trading_bg(t)` | 交易所大屏：深蓝墙 + 折线/柱状大屏 + 扫描线 + 滚动行情块 + 控制台 LED 呼吸 | 深蓝；行情/涨跌/利率镜头 |
| `city_bg(t)` | 城市黄昏剪影：紫→橙渐变、太阳在楼群上方、亮窗呼吸、航标灯 | 宏观/公司/行业题材；大字用 `light` |
| `boardroom_bg(t)` | 会议室：左侧白板、右侧百叶窗、长桌 + 3 个椅背剪影 + 浮尘 | 谈判/条款/公司决策镜头；可叠 `draw_boss` |
| `phone_bg(t)` | 桌面上一台竖屏手机：App 骨架屏（无文字）、通知红点呼吸、细反光带 | 手机操作/App/线上投保镜头；屏幕内容自己叠 |

规则：
- 左上 `0..135×0..50` 逻辑区是名片，各壳已把主体避开这个角；新叠的装置/大字同样避开。
- 顶部 `0..14` 逻辑高会被章节条（1080p 54px）压住，别把关键物放那里。
- 常驻微动只允许附着在实物上的（尘点、亮窗、LED、扫描线、通知红点、反光带），**不整屏漂移**。
- 每集 ≥3 张新地图；夜市 A 壳只做开场/收尾。组件图板：`examples/v3_scene_sheet.py`。

## 13. 动画预设层 `motion_kit.py`（v3）

只动物件、不提供整屏位移/缩放。所有 `u` 是 0..1 进度，传 `seg(t, t0, dur)` 或 `eout(seg(...))`。

| 组 | API | 说明 |
| --- | --- | --- |
| 缓动 | `ease_out_back(u,s=1.70158)` / `ease_out_bounce(u)` / `ease_out_elastic(u,period=0.35)` / `ease_in_cubic(u)` / `ease_out_expo(u)` / `smoothstep(u)` | 弹入、落地、抖动、急出、平滑 |
| 时间 | `seg(t,t0,dur=.24)` / `pulse(t,t0,dur=.28)` / `stagger(t,t0,i,gap=.08,dur=.24)` / `shake(t,t0,dur=.28,amp=2,hz=16)` / `bob(t,amp=1.5,hz=.5,phase=0)` | 分段进度、呼吸脉冲、第 i 项错峰、震动、上下浮 |
| 画笔 | `text_typewriter(d,xy,text,u,size=12,fill,anchor="la",cursor=True)` / `draw_line_reveal(d,p0,p1,u,...)` / `draw_arrow(d,pts,u,fill,width=2,head=5)` / `draw_underline(d,x0,x1,y,u,fill,h=3)` / `draw_focus_box(d,x0,y0,x1,y1,u,fill,w=1,corner=7)` / `draw_burst(d,cx,cy,u,n=10,r0=6,r1=20,col,width=1)` / `draw_sparkle(d,cx,cy,u,col,size=4)` / `draw_progress(d,x0,y0,x1,y1,u,fill,back,border)` / `draw_ring_tap(d,cx,cy,u,col,r0=5,r1=14)` | 逐字打字、拉线、折线箭头、重点下划线、四角聚焦框、爆点、闪光、进度条、点按水波圈 |
| 精灵贴图 | `blit_tile(img,tile_fn,cx,cy,scale=1,angle=0,alpha=1,size=(48,48),anchor="center")` / `blit_pop(img,tile_fn,cx,cy,t,t0,dur=.28,size,rise=6,overshoot=1.7)` / `blit_drop(img,tile_fn,cx,cy,t,t0,dur=.34,size,drop=22,anchor="bottom")` / `blit_slide(img,tile_fn,cx,cy,t,t0,dur=.26,size,dx=0,dy=0,alpha=True)` | `tile_fn(td,w,h)` 在给定小画布上画一张 RGBA 精灵；**第一个参数是 `img`（PIL Image），不是 `d`**；带缩放/旋转/透明合成，用来做标签/卡片/道具弹入落地滑入（**绝不整屏**） |

`text_typewriter` 用 12 / 24 逻辑字号（Zpix 小字号最脆的区段已避开）；`blit_*` 合成后要再 `ImageDraw.Draw(img)` 取新的 `d`。

## 14. 数据图表面板 `chart_kit.py`（v3）

主题：`THEMES["dark"]` / `THEMES["light"]`（可传 dict 覆盖）；颜色名 `gold/blue/green/red/purple` 或任意 `#hex`。全部 `u=0` 不画、`u=1` 完成；列表项 `items` 自动错峰生长。

| API | 签名要点 | 数据形态 / 说明 |
| --- | --- | --- |
| `hbar` | `(d,x0,y0,x1,items,u=1,row_h=22,label_w=82,val_w=54,theme="dark",unit="%",fmt="{:.1f}",hl=None,max_v=None,bar_h=11)` | 横向条，`items=[(标签, 数值[, 颜色])]`，`hl` 高亮行索引集合；返回总高 |
| `vbar` | `(d,x0,y_bot,x1,y_top,items,u=1,theme="dark",fmt="{:.0f}",gap=8,hl=None,val_size=12,label_size=12,color="gold")` | 竖向柱，柱子自下而上长出；`items=[(底标签, 数值[, 颜色])]` |
| `line_chart` | `(d,x0,y0,x1,y1,values,u=1,theme,color="gold",grid=True,dot=True,marker=True,vmin,vmax,fmt="{:.0f}",pad=6)` | 折线逐段画出 + 终点闪一下；区域左上/右下定位 |
| `stack_bar` | `(d,x0,x1,y,h,parts,u=1,theme="dark",legend=True,legend_y=None,...)` | 堆叠条 + 图例，`parts=[(标签, 占比[, 颜色])]` |
| `donut` | `(d,cx,cy,r_out,parts,u=1,theme="dark",r_in=None,bg=None,center_text="",center_size=24)` | 环形图，扇形按顺序扫出，中空可放中心大字 |
| `gauge` | `(d,cx,cy,r,frac,u=1,theme="dark",color="gold",value_text="",label="")` | 180° 半圆仪表盘，指针+弧扫到 `frac`；`value_text/label` 已放在圆心下方，不会压字 |
| `formula_strip` | `(d,cx,cy,w,tokens,u=1,theme="dark",h=28,gap=4,hl=None)` | 公式条，`tokens` 为字符串或 `(文本, 颜色)`；逐段弹出，`hl` 索引集合 |
| `delta_badge` | `(d,cx,cy,text,u=1,theme="dark",color="red",up=False,size=12,pad=6)` | 涨跌小标 `▲/▼ + 文案`，`u` 弹入（放折线终点旁注意别压数字） |

摆放：图表区域避开左上名片逻辑区（`0..135×0..50`）；一屏只放 1–2 个图；浅纸场景必须 `theme="light"`，深底必须 `"dark"`，否则对比度掉。图板：`examples/v3_chart_sheet.py`。

## 15. 预检 `preflight.py`（v3，渲染前必跑）

```bash
cd <本集工程目录> && python3 preflight.py            # PASS 退出 0 / 有 ERROR 退出 1
python3 preflight.py --strict                        # WARN 也算 FAIL
python3 preflight.py --no-sample --max-shot 6 --max-chars 22 --json out/preflight.json
```

六节：
1. **接线**：切点数 = 镜头数−1；`stage_fns` / `wipe_kind` 等长；转场式合法（`push/vpush/checker/cut/dissolve`）；章节/句数/时间范围。
2. **字幕**：单句 ≤22 字（超了 warning，超过 1080p 安全行宽直接 error）；每句黄词 2–3 个 warning；按实际 `tw()` 量宽。
3. **大字标注**：`t0<t1`、style/pos 合法；不压左上名片 `(36,66,520,188)` → error；不遮字幕带 `y>912` → error；不压章节条 `y<54` → error；超宽/同时段互相重叠 → warning/error；有 labels 时按时间对齐提示。
4. **镜头时长**：>6s 列 warning + 每镜时长表（v2 密度），<1s warning。
5. **变化点**：每镜抽 4 帧算逻辑帧差，抓「整镜几乎不动」的静态镜头 warning；ep01 10 镜都有变化。
6. **基线提醒**：未调用 v2/v3 新字段的旧集只给 warning，不拦渲染。

ep01 实跑结果（2026-12-22）：`PASS 0 error / 8 warn`（2 句 23 字、38 句黄词不在 2–3、未配 labels、9 镜超 6s；0.44s 跑完）。新集应把字幕字数/黄词/镜长 warning 清零到合理范围。

## 16. 发布套件 `cover_kit.py` / `caption_kit.py`（v3，离线工具）

### 封面三版提示词 `cover_kit.py`
- 依 Obsidian《像素封面三版提示词模板》（`保险经纪人素材库/文案库/像素风项目/保险/_共用/封面合集/像素封面三版提示词模板.md`）拼 **3:4 → 4:3 → 16:9** 三版 `image_edit` prompt；锚点顺序：竖版参考上一期已交付竖版，4:3 参考本期竖版，16:9 参考本期 4:3。生成用 `image_edit`（`seedream_5.0_flash` 或按模板当时口径），三版都出。
- `CoverSpec(top, bottoms, scene, num, topic, version, prev_vertical_ref, notes)`；`validate()` 红线：
  - 顶部概念词 3–6 字（warning）；底部文案 1–2 行；
  - **零阿拉伯数字**（只有 19xx / 20xx 年份专名例外）；
  - 禁用承诺词（稳赚/保本高收益/刚性兑付/收益保证/100%赔/确诊即赔/最赚钱/第一…）；
  - 身份写「保险经纪**从业人员**」，不写「保险经纪人」；
  - 场景描述不得出现数字、引号内可读文字（warning 提示确认）；
  - 中部场景必须写。
- 署名固定左下「林见鹿 / 保险经纪」，**无执业证号、无免责语**；文件名 `NN 选题 v1.jpg` / `NN 选题 4比3 v1.jpg` / `NN 选题 16比9 v1.jpg`，归档本集 `04-封面/`。
- CLI：`python3 cover_kit.py --top "…" --bottom "…" [--bottom "…"] --scene "…" --num 01 --topic 选题 --out x.md`。

### 发布配文 `caption_kit.py`
- 接 `kepu-caption-formula`：A 体概念提问型主推「第X集｜概念是什么？一口气讲清楚」+ 第二钩子 + 口语合规句；输出主推 + 备选 + 封面文字 + 四层标签 + 评论区置顶 + 发布前自检。
- `CaptionSpec(concept, ep, series, action="一口气讲清楚", hook2, compliance, tags, alts, cover_top, cover_bottom, pinned, first_person)`；`check()` 校验：禁用承诺词、生硬免责声明（「以合同为准」「不构成任何投资建议」等 → 改口语合规）、标签 4–6 个且 `#` 开头、需带系列话题、身份写「保险经纪从业人员」。
- CLI：`python3 caption_kit.py --json spec.json --out 发布配文.md`。

## 17. 角色扩充预览 `character_kit.py`（v3，**预览版待鹿哥确认**）

**未改 `film_kit.py` 任何默认造型**；确认后才决定是否并入正式底座。预览图板：`examples/v3_character_preview.py`。

| API | 说明 |
| --- | --- |
| `hero_face(d,t,mood)` | 在 `draw_hero_left` 之后叠表情：`surprised`（瞪眼白仁）/`think`（眯眼皱眉）/`suspicious`（半睁+斜眉）/`happy`（弯眼）/`angry`（压眉窄眼） |
| `hero_arm_extra(d,t,kind)` | 新手势：`think`（托腮）/`stop`（伸手叫停，手掌轻摆 1px） |
| `hero_act(d,t,acts,moods)` | 一体化：眨眼 + 手臂（含原 `point/raise`）+ 按时段表情 `moods=[(t0,t1,mood)]` |
| `draw_blob3(d,t,pop=1,squash=0,eyes=...)` | 黑团新眼神：`happy`（^笑眼+腮红）/`angry`（压眉窄眼）/`dizzy`（XX眼+头顶小星）/`sweat`（担心眉+汗滴）；原 `open/squint/closed` 同像素兼容 |
| `draw_customer(d,x,y,t=0)` | 客户（女，开衫、围巾、保单夹，眨眼常驻），脚底中心定位，约 36×58 逻辑像素 |
| `draw_boss(d,x,y,t=0)` | 老板/企业主（深蓝西装、红领带、金丝眼镜、文件） |
| `draw_staff(d,x,y,t=0)` | 机构柜员（白衬衫+深蓝马甲、制服帽、金工牌、记录板） |

配角定位：`(x, y)` 是脚底中心，直接站在场景地面（例：`boardroom_bg` 里 `CH.draw_boss(d, 240, 214, t)`）；先 `still`/图板看比例，再在本集 stage 调用。
