# examples · ep01 全量范例 + v2/v3 组件图板

《保险公司拿你的钱去干什么了？》· 191.9s / 67 句 / 5 章 / 10 镜 / 9 切点。

| 文件 | 用途 |
| --- | --- |
| `ep01_film.py` | 线上工程 `~/Doubao/chats/2026-12-22/new-chat-2/baoxian_money_film/` 的 `film.py` 副本 —— `film_kit` 写的 10 个 `stage_xxx(t)`：stage_open(夜市) / stage_ledger(账房×2) / stage_safe_close(大保险柜) / stage_nap(打盹) / stage_lawbook(翻法条书) / stage_stele(法条碑) / stage_alloc(分配盘) / stage_ctrl(监管室) / stage_return(回夜市落版) |
| `ep01_script_data.py` | `script_data.py` —— 67 句口播分句 + 5 个章节名 |
| `ep01_make_audio.py` | `audio/make_audio.py` —— v2 事件表（约 120 个 put，含算盘/翻页/石头/盖章/金币流/滚数） |
| `ep01_regression_baseline.json` | **v3 零回归基线**：49 个时间点静帧 md5 + silent mp4 md5（`6a2af5203156e3ab5e0beebea5ee30b9`）；改 `film_kit.py` / 模板后配合 `scripts/regress_check.py` 逐字节比对 |
| `v2_component_sheet.py` | v2 知识装置 9 件套图板（弹窗卡/A-B/层匾/锁柜/规则翻牌/快进/日历/三问/HUD/红章/群演） |
| `v3_scene_sheet.py` | v3 场景皮肤 6 联图板：`python3 v3_scene_sheet.py <outdir>` → `图板_场景皮肤.png`（paper/desk/trading/city/boardroom/phone） |
| `v3_chart_sheet.py` | v3 数据图表 6 联图板：`python3 v3_chart_sheet.py <outdir>` → `图板_数据图表.png`（hbar/line+vbar/stack/donut/gauge+formula） |
| `v3_motion_sheet.py` | v3 动画预设 4 联图板：`python3 v3_motion_sheet.py <outdir>` → `图板_动画预设.png`（打字机/聚焦框/箭头爆点/精灵入场/stagger） |
| `v3_program_shell_sheet.py` | v3 节目壳补件 4 联图板：`python3 v3_program_shell_sheet.py <outdir>` → `图板_节目壳三件套.png`（resource_bar / concept_card / next_episode_card + 片尾组合） |
| `v3_character_preview.py` | v3 角色扩充**预览版**图板（待鹿哥确认）：`python3 v3_character_preview.py <outdir>` → `图板_角色扩充_预览.png`（主角 5 种表情/手势 + 黑团 4 种新眼神 + 客户/老板/柜员） |

注意：
- `ep01_film.py` 里 `sys.path.insert(0, HERE)` 直接 `import film_kit` / `import script_data`，拷进新工程改名 `film.py` 即可；`ep01_make_audio.py` 是**内联版**（音色函数都写在文件里，数值与 `scripts/audio_kit.py` 逐函数一致），新集请用 `scripts/templates/episode/audio/make_audio.py`（从 `audio_kit` 导入）+ `scripts/audio_kit.py`。
- 所有 v3 图板/预览脚本都把 `<skill>/scripts` 加入 `sys.path`，不需要把脚本拷进工程；它们在输出目录生成 PNG。
- 线上工程里还带 `01-文稿.md`、`README.md`、`_v1_backup/`、`out/` 接触表等，需查完整上下文去该目录看。
- 样张（发布套件）：`~/Doubao/chats/2026-12-22/new-chat-3/jaycen_v3_图板/封面提示词_分红不保证_v1.md`、`发布配文_分红不保证_样张.md`。