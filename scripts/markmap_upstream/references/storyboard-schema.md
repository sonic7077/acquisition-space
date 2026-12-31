# storyboard.json 结构与笔迹类型（v5：关键词级 kw + 默认纯人声）

`video/storyboard.json` 是导演表，人工可改。`tools/build_timeline.mjs` 读它 + `layout.json` + `timing.json`，输出绝对时间轴 `video/timeline.json`（含字幕表 `subtitles`、混音配置 `meta.audioCfg`）。

## 顶层

```json
{
  "note": "说明文字，可省",
  "subtitles": { "enabled": true, "size": 42, "bottom": 34 },
  "badge": { "enabled": true },   // 省略即默认：林文韬 · 保险经纪 资质名片常驻左下角
  "audio": { "bgm": false, "sfx": false, "bgmGain": 1.0, "sfxGain": 1.0 },
  "shots": [ ... ],
  "strokes": [ ... ]
}
```

- `subtitles`：省略/`false` 关闭；`true` 或对象开启。`size` 默认 42px，`bottom` 默认 34px。开启后播放器底部显示分句字幕（按 `timing.json` 的 `clauses` 硬切），同时取景框 `view.bottom` 自动加大给字幕留白。
- `badge`（2026-12-29 定稿，**默认开启**）：左下角常驻资质名片。省略时用默认值 `{enabled:true, name:"林文韬", role:"保险经纪", org:"明亚保险经纪有限公司湖南分公司", license_no:"26050043011180062023004176", pos:"bottom-left", left:40, bottom:34}`；`"badge": false` 或 `{"enabled": false}` 关闭；要换人/换机构就写对象覆盖字段（`pos` 仅 `bottom-left`/`bottom-right`）。名片不随镜头移动，底边与字幕条对齐；`build_timeline.mjs` 会把 `view.bottom` 自动补到 `max(字幕留白, bottom + 名片高 + 12)`（默认约 146px），保证焦点节点不被名片压到。
- `audio`：写进 `timeline.meta.audioCfg` 给 `make_mix.py` 读。**默认 `{"bgm": false, "sfx": false}`——纯人声，不加 BGM、不加笔迹音效**（用户 2026-12-28 定稿，以后都这样；build_timeline / make_mix 缺省都按关闭）。只有用户明确要时才显式写 `true`；`bgmGain`/`sfxGain` 调音量（默认 1.0）。

## 时间锚点 `at`

| 写法 | 含义 |
|---|---|
| `{ "s": 4, "c": 1, "frac": 0.5 }` | 第 4 句（从 0 数）第 1 个 clause 内 50% 位置 |
| `{ "s": 4, "c": 1, "frac": 0, "off": -0.2 }` | 再加偏移 -0.2s（提前起笔） |
| `{ "t": 37.42 }` | 绝对秒 |
| `{ "endMinus": 1.6 }` | 配音总长减去 1.6s（片尾回全景） |

`frac` 默认 0；`off` 单位秒，正数延后、负数提前。句子/分句时间在 `video/timing.json`。

## shots 镜头

```json
{ "at": {...}, "fit": "all", "dur": 0.95 }
```

| 字段 | 说明 |
|---|---|
| `at` | 镜头开始时间。第一个镜头固定 `{"t":0}`，`dur:0` 直接到位 |
| `fit` | `"all"` = 全图；或节点 index 数组（0 起，按 outline 顺序）= 把这批节点的卡片矩形并集装进取景框 |
| `dur` | 镜头推拉时长（秒），0.85~1.25 常用；切镜提前 0.2~0.3s 起手（at 里 `off:-0.2`） |

取景算法：可用区 `view`（有字幕/资质名片时 `top:40, left/right:130`、`bottom` 取「字幕留白 ≈129」与「名片底距 + 名片高 + 12 ≈146」的较大值；两者都关时上下 40）→ `AVAIL_W=W-left-right`、`AVAIL_H=H-top-bottom`、`zoom=min(AVAIL_W/bw, AVAIL_H/bh, 2.5)`，非全景 pad 26、全景 pad 8；镜头中心 = 取景框中心，播放器把该中心投到可用区中心（不是屏幕中心）。**label / sticky / brace / arrow 的估算框会自动并入所属镜头取景框**。

## strokes 笔迹

公共字段：`kind`、`at`、`seed`（可选，形状随机种子）、`dur`（可选，覆盖自动时长）、`color`（可选）、`width`（可选）、`kw`（可选，关键词级落点，见下）。`targets`（节点 index 数组）：除 `arrow` 外都必填，通常 1 个，`brace` 可多个。

### `kw` 关键词级落点（v5 首选写法）

`circle` / `underline` / `highlight` / `strike` 四种可以带 `"kw": "重点字"`：笔迹不再整卡画，只落在这几个字的逐字包围盒上。

- `kw` 必须是 `targets[0]` 节点 `text` 的连续子串（`indexOf` 匹配），找不到 `build_timeline.mjs` 直接 throw；只能配 1 个 target。其他 kind（mark/num/label/brace/arrow/sticky）不接受 `kw`。
- 坐标来自 `measure.mjs` 导出的 `layout.json` `nodes[].glyphs`（`[[char,x,y,w,h],...]` 世界坐标，字盒高 18、16px 字）。改了 outline 或字体必须重跑 `measure.mjs`。
- 几何：`circle` 只圈这几个字（padX 4.2~5.7、padY 1.8~2.7，圈落在卡片内）；`underline` x 两端 ±2、y 落在字下约 2px（卡片内）；`highlight` 色带（宽 18）只刷这几个字；`strike` 只划这几个字。
- 自动时长按关键词矩形算，因此更短：circle 0.55~1.07s、underline 0.45~0.84s、highlight 固定 0.42s。
- **用法口径**：圈只圈重点字（数字、专有名词、核心短词 2~6 字），别整张卡都圈；全片 `circle` 数量克制（约每 3~4 句 1 个）；普通关键词用 `underline` / `highlight` + `kw`。

| kind | 画什么 | 专属字段 | 默认几何 | 自动时长（屏幕像素） |
|---|---|---|---|---|
| `circle` | 手绘红圈；**带 `kw` 只圈那几个字**（不带时贴卡片外沿） | `kw`（可选） | 整卡：padX 6.5~8.5、padY 1.5~2.3，1.09~1.14 圈；kw：padX 4.2~5.7、padY 1.8~2.7 | 按笔迹周长：`clamp(0.22 + 周长×zoom/800, 0.55, 1.9)`；kw 时周长小 → 0.55~1.07s |
| `underline` | 双道波浪下划线；带 `kw` 只划关键词 | `kw`（可选） | 整卡：底边下 5.5；kw：x±2、字下约 2px（卡片内），首道全长、次道 84% | `clamp(0.18 + 宽×zoom/700, 0.45, 1.2)`；kw 约 0.45~0.84s |
| `highlight` | 荧光笔高亮；带 `kw` 只刷关键词 | `kw`（可选）、`strokeOpacity`(默认 0.78) | 条宽 18、色 `#FFDD3C`，ink 层 multiply 压字不挡字；kw 时 x±1 | `clamp(0.12 + 宽×zoom/1100, 0.42, 0.9)`；kw 固定 0.42s |
| `mark` | 手绘符号，贴卡片右上角 | `shape:"cross"|"check"|"star"`、`size`、`dx`/`dy` | cross 红 `#E0413A` 9.5；check 绿 `#1E9E5A` 9.5；star 金 `#EFA51C` 10.5；中心 `(卡片右边+10, 卡片顶+2)` | `clamp(0.16 + 线长×zoom/760, 0.32, 0.85)` |
| `num` | 手绘小圈 + 手写数字 | `digit:"1"|"2"|"3"`、`size`(17.5)、`dx`/`dy` | 小圈半径 12.6，中心 `(卡片右边+11, 卡片顶)`；数字用 Hannotate SC 写出（先画圈后写字） | `clamp(0.22 + 圈长×zoom/650, 0.55, 0.95)` |
| `label` | 手写文字（clip 逐字显出，白描边打底） | `text`、`place:"right"|"below"`、`size`(20~22)、`rotate`(默认 -2) | right：卡片右边 +22、垂直居中基线；below：卡片左边 +4、底边 +34 | `clamp(0.25 + 0.28×字数, 0.6, 1.9)` |
| `brace` | 大括号归并 `targets` 的并集框 | `side:"right"|"left"`（默认 right）、`text`（可选标签）、`size`(默认 20) | 括号臂贴并集框外侧 9px，脊线再 9px，尖角再 9px；标签在尖角外侧 8px（side=left 自动右对齐、anchor=end）；红字白描边 | 画括号 `clamp(0.18 + 路径×zoom/760, 0.45, 1.6)` + 写字 `clamp(0.18+0.28×字数, 0.4, 1.6)` |
| `arrow` | 两节点间手绘弯箭头（杆 + 两笔箭头） | `from`、`to`（节点 index）、`fromSide`/`toSide`：`"left"|"right"|"top"|"bottom"`（省略按相对位置自动）、`bow`（弯曲量，世界像素，正=行进方向顺时针 90° 一侧鼓；默认 `min(36, 距离×0.16)`）、`head`(14)、`headAngle`(0.48rad) | 起止点贴卡片边外侧 5/8px，箭头停在目标卡片外 | `clamp(0.2 + 总路径×zoom/760, 0.45, 1.35)` |
| `strike` | 删除线；带 `kw` 只划掉关键词 | `kw`（可选） | 整卡：左-7 到右+8、y 过卡片中线；kw：x±2、y 过字盒中线；斜率 ±1.5%、带手抖；线宽 3.2 | `clamp(0.18 + 宽×zoom/700, 0.45, 1.1)` |
| `sticky` | 便签气泡：黄纸 + 微旋转 + 指向尾巴 + 手写字 | `text`（`\n` 强制分行）、`place:"right"|"left"|"above"|"below"`（默认 right）、`size`(22)、`maxChars`(8，超出自动折行)、`gap`(24)、`dx`/`dy`、`rotate`(默认 -2)、`paperColor`、`plusColor`、`inkColor` | 纸宽 `maxLen×size×1.04+28`、高 `2×11+行数×lineH`（lineH≈size×1.36）；尾巴三角形指向目标卡片边；不透明，画在 UI 层（在 ink 层之上） | 弹出 0.16s（回弹缩放，不淡入）+ 写字 `clamp(0.18+0.28×总字数, 0.5, 1.9)` |

> 提示：`brace` 的 `targets` 取并集框，所以**只把要归类的卡片放进去**，顺序任意；`side:"left"` 适合括同一层级的多个章节（如 [6,22,32]「三层」），`side:"right"` 适合括叶子卡片（如 [37,38]「都免责」）或同一父节点下的两条对照（如 [14,15]「账≠时间」）。
> 提示：`arrow` 相邻同宽卡片（垂直间隙只有 5px）时用 `fromSide:"right", toSide:"right", bow:42` 从右侧绕；左右相邻列间用 `fromSide:"left", toSide:"left", bow:-34` 从左侧绕。

### 语义搭配建议

| 口播语义 | 首选笔迹 |
|---|---|
| 金句 / 公式 / 核心结论 | `highlight`（可再叠一个 `circle`） |
| 核心锚点（要背下来的） | `mark star` ★（常配 `underline`） |
| “第一、第二、第三”并列项 | `num` 1/2/3 贴每项卡片右上角 |
| 否定 / 不赔 / 排除项 | `mark cross` ✗ 贴每项卡片右上角 |
| 肯定 / 正确做法 | `mark check` ✓ 绿色贴卡片右上角 |
| 多张卡片要归类归纳 | `brace` + `text`（左括章节、右括叶子） |
| 因果 / 推导 / 递进 | `arrow`（A→B） |
| 要划掉的错误认知 | `strike` |
| 提醒、口诀、小结论 | `sticky` 便签（比 label 更醒目） |
| 核心数字、专有名词、核心短词 | `circle` + `kw`（只圈重点字） |
| 关键词、对照短句 | `underline` + `kw` |
| 轻量短语标注 | `label`（right 或 below） |

## 校验与约束（build_timeline 会打印 WARN）

1. **不重叠**：同一时刻前一条笔迹还没画完，下一条已开始 → `WARN 重叠`。
2. **不跨镜头**：`t1` 晚于下一镜头开始时间 → `WARN 跨镜头`（镜头已动还在画，会飘）。目标：`warnings 0`。
3. 笔迹不淡出、全部保留到片尾（`hide` 恒为 null）。
4. `targets` 是 outline 的节点序号（0 起），可打开 `video/layout.json` 用 `text` 字段核对；`arrow` 用 `from`/`to`。
5. 带字笔迹（`brace`+text、`sticky`、`label`、`num`）时长按字数（0.28s/字）；字多时注意提前起笔或精简文案。
6. **便签/大括号/箭头会撑开取景框**（extraBox），使镜头略缩小；这是有意的，避免标注写到画外。

## 最小示例

```json
{
  "subtitles": { "enabled": true },
  "audio": { "bgm": false, "sfx": false },
  "shots": [
    { "at": { "t": 0 }, "fit": "all", "dur": 0 },
    { "at": { "s": 0, "c": 1, "frac": 0, "off": -0.8 }, "fit": [1,2,3], "dur": 0.95 },
    { "at": { "endMinus": 1.6 }, "fit": "all", "dur": 1.25 }
  ],
  "strokes": [
    { "kind": "circle", "targets": [3], "kw": "三层", "at": { "s": 0, "c": 1, "frac": 0.12 }, "seed": 11 },
    { "kind": "mark", "shape": "check", "targets": [3], "at": { "s": 0, "c": 1, "frac": 0.3 } },
    { "kind": "brace", "targets": [1,2,3], "side": "right", "text": "三层", "size": 22, "at": { "s": 0, "c": 1, "frac": 0.5 } },
    { "kind": "arrow", "from": 2, "to": 3, "bow": 30, "at": { "s": 0, "c": 1, "frac": 0.6 } },
    { "kind": "strike", "targets": [1], "at": { "s": 0, "c": 1, "frac": 0.7 } },
    { "kind": "sticky", "targets": [3], "text": "缺一不可", "place": "right", "at": { "s": 0, "c": 1, "frac": 0.8 } },
    { "kind": "label", "targets": [3], "text": "重点", "place": "right", "size": 20, "at": { "s": 0, "c": 1, "frac": 0.9 } }
  ]
}
```