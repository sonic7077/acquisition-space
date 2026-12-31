# pitfalls · 踩过的坑（按踩中频率 / 严重度排）

## 画面 / 内容

1. **人物不许简化。** 主角侧脸是逐行对齐参考片的阶梯块（`_HAIR_TOP / _HAIR_TEETH / _FACE_STEPS`），黑团要有表情（open/squint/closed）和压扁回弹。鹿哥 2026-12-22 看到简化版原话："既然要画，就好好画，不要简化，我又没催你。" 改人物造型先出静帧给鹿哥看。
2. **右上角不要栏目角标。** 鹿哥 2026-12-22 明确去掉「保险Online · 玩家图鉴」。`draw_logo()` 留在 kit 但 `Episode(show_logo=False)` 默认不调；别再建议加回来。只留顶部章节条 + 左上角名片。
3. **左上角名片不许改回「林见鹿」。** 名片固定本名「林文韬 · 保险经纪」+ 执业证号（合规展示，鹿哥 2026-12-15 明确"刻意保留"）。林见鹿只用于口播自我介绍和片尾落版。
4. **镜头固定死。** 不做整屏位移/推拉/呼吸漂移；动效只做物件动作。幕间用 `push / vpush / checker`，v2 可加 `cut`（硬切）/ `dissolve`（叠化）；不要压黑、不要淡入淡出黑场（QA 黑帧检测会抓）。
5. **禁止 `alive.sweep` 式柔光扫框**（旧像素片 64 集教训：亮带飘出纸面像异物）。常驻微动只留附着在实物上的（`dust` 飘尘、火焰、水面、LED、扫描线）。
6. **不做浮空字墙。** 字只写在实物上（牌匾/纸/书页/标签/屏幕）；列表行用 `mini_icon` 13px + 12px 字。v2 教训：`stage_alloc` 6 行把标签挪到 x=40、条起点 130、图标 x=119 才不挤。
7. **近景 stage 的顶灯会压名片**：`stage_safe_close / stage_nap` 共用 `SAFE_BG` 时不要画顶灯（名片 y=66 起、高 122）。
8. **每拍都要有事发生。** QA 静置检测 10fps 帧差 < 0.02 且 ≥ 0.5s 直接 FAIL。光靠 `dust` 不够：每句至少一个物件动作（弹出/滚数/金币流/翻页/眨眼挥手）。
9. **转场窗口 ±0.21s**：`still` 抽查要专门看 `tb−0.15 / tb / tb+0.15` 三帧，防止转场中露黑或半张旧画面。

## 音频 / 母带

10. **loudnorm 第二遍写 `target_offset` 会报 `Option not found`。** 输入项叫 `offset`（值来自第一遍 JSON 的 `target_offset` 字段）。`audio_kit.loudnorm_master` 已封装正确写法；ep01 的 `audio/ln_args.txt` 是踩坑遗留。
11. **TTS 整稿送审可能被 content review 拦。** 拆 8 段（25–35s/段）分别调 `text_to_audio_plus`。
12. **插/删一句后所有 `C(i)` 后移**：`film.py`、`make_audio.py` 里引用 `C(>n)` 的每一处都要改索引（ep01 插第 51 句时全片 C 值重算）。`CHUNK_COUNTS` 也要 ±1。
13. **重配一段 TTS 后必须重跑 `build_narration` → 改 span → `align_cues` → `make_audio`**，否则音效/字幕跟旁白错位（QA 第三检会报偏差 > 0.12s）。
14. **`build_narration.py` 只认 44.1k 16bit wav**；TTS 下载的若采样率不同先 ffmpeg 转。`make_audio.py` 的 `read_wav` 也要求 44.1k。
15. **母带后一定复测**：`audio_kit.py lufs` 看 I / Peak（验收 −16±0.3 LUFS、Peak ≤ −1 dBFS）。BGM 固定 sweet-september、bed RMS −32.1dB、人声闪避别关。

## 工程 / 流程

16. **底座与每集分工别混**：通用能力（新原语/新图标/新转场）放 `film_kit.py`，改完同步 skill 的 `scripts/film_kit.py` 并跑 41 静帧 md5 比对（见下条）；本集剧情/坐标/文案只放 `film.py`。
17. **重构底座要对着旧版逐字节验**：改 `film_kit.py` 后先 `python3 - <<'PY' ... still ... md5 比对` 至少 30–40 个时间点（含切点），再 `python3 film.py render` 比 `out/*_silent.mp4` md5 + `qa_check.py` PASS。（ep01 抽底座时抓到 2 处手抄误差：`hero_arm` raise 一条线 y 差 1px、`mini_icon` 的 dim 底色写成 bg —— 只有逐字节比 md5 才看得出来。）
18. **字体**：Zpix 缺字会显示空白（QA 第二检会列字）。新字号先用 `font.getmask(ch).size` 检查。
19. **路径**：`ffmpeg/ffprobe` 在 `/opt/homebrew/bin`（脚本里 `shutil.which` 回退到它）；成片与工程产物都落在 MacBook Air 本机项目目录，别写到别的机器。
20. **文件名**：不加「一图流」后缀；成片 `out/<片名>_1080p.mp4`。
21. **交付只递一次**：成片/接触表用 `<RichMediaCard>`，文档用 `present_files`；迭代后的最新版才递，旧版不重复递。
22. **skill 名字别混**：这套叫 `jaycen-pixel-finance`（王嘉恒 Jaycen A 壳 · 纯代码像素金融科普）；旧 `pixel-explainer-video`（一只索尔/8-bit 游戏 UI）与 `flat-vector-explainer`（平涂矢量）是别的风格，别套它们的规格。
23. **大字标注别压名片、别遮字幕**：左上 0..135×0..50 是名片逻辑区（1080p 484×122@36,66）；默认 `pos="low"`（y≈800）在字幕上方，不传 `pos="top"` 除非画面顶/中部是空的。一句一条 ≤14–16 字，超宽自动缩字号到 ≥64px；字号别小于 88。
24. **知识装置别挤左上、别出框**：`popup_card / choice_ab / timeline_calendar / question_cards` 的 `cx` 取画面中心区（约 150–400 逻辑 px），`w` 加左右边距 ≤ 画面宽；`timeline_calendar` 的 `card_w` 已按 label 宽度自适应，别手改回固定值。装置摆完 `still` 看一眼四边。
25. **`cut` 不占窗口，`dissolve` 用 0.42s 窗口**：`cut` 在 `t >= tb` 直接切 B；`dissolve` 在 `tb±0.21s` 混合两镜，切点附近别安排只在那 0.4s 出现的字/道具。转场抽查同旧规矩：`tb−0.15 / tb / tb+0.15`。
26. **字幕 20–22 字是上限**：72px 居中、左右各留 60px，超 22 字会顶边；长句拆两句、黄词 2–3 个均分。ep01 旧基线 16 字不用回改。
27. **模板新字段只影响新集**：`script_data.py` 的 `HOOK/LAYERS/QUIZ/ACTION/PREV/NEXT`、`film.py` 的 `labels`、`WIPE_KIND` 里的 `cut/dissolve` 全是 opt-in；ep01 不调用，改完 film_kit 已验 49 个静帧 md5 与旧版全等 + QA 四检 PASS。以后改底座仍按 #17 逐字节比。

## v3 新增（2026-12-22）

28. **`preflight.py` 必须在集工程目录跑**（它 `import film` / `script_data`，从当前目录找）；新集起手命令要把它一起拷进去，渲染前必跑，有 ERROR（退出码 1）不许开渲。`--strict` 把 WARNING 也算失败，交付前可用来清零；`--no-sample` 跳过第 5 节抽帧（更快）。ep01 旧基线实跑 PASS 0 error / 8 warn，别为了消 warning 去改已验收的 ep01。
29. **`scene_kit.py` / `motion_kit.py` / `chart_kit.py` 内部都 `import film_kit as FK`**：必须和 `film_kit.py` 放同一集目录（或同 `sys.path`）；没拷进工程就 `ModuleNotFoundError`。背景底图已缓存（`_BG_CACHE`），逐帧 `img = BG.copy()` 上叠动画，别每帧重造。
30. **场景壳左上角别叠东西**：`paper_bg/desk_bg/...` 已避开左上 `0..135×0..50` 名片逻辑区，但新叠的装置、图表、大字还得自己让开（预检第 3 节会抓 1080p 名片框）。浅纸场景配 `ink` 大字+`chart_kit(theme="light")`；深底配 `light` 大字+`"dark"` 图表，混用会掉对比度。
31. **`motion_kit.blit_*` 第一个参数是 `img`（PIL Image）不是 `d`**，因为要合成缩放/旋转/透明的局部小画后再贴回；合成后若要继续画线，重新 `d = ImageDraw.Draw(img)`。`tile_fn(td,w,h)` 里用传入的 `td`。`text_typewriter` 用 12/24 字号（Zpix 小字脆弱区已避开）。**这些预设只动物件，别用它们做整屏位移/缩放**。
32. **`chart_kit` 数据形态别传错**：`hbar` 是 `[(标签, 数值, 可选颜色)]`，`vbar` 是 `[(底标签, 数值, 可选颜色)]`，`donut/stack_bar` 的 `parts` 是占比 0..1（不是百分数 53）；`hl={0}` 高亮行。`u=pop(t,C(i))` 随句生长；一屏 1–2 个图，放画面中区避开左上名片。`gauge` 的 `value_text/label` 已下移到圆心下方（v3 修过一次，别改回去）。
33. **`cover_kit` 封面红线**：底部文案**零阿拉伯数字**（只有 19xx/20xx 年份例外）；禁用承诺词；身份写「保险经纪**从业人员**」不写「保险经纪人」；场景描述里不写数字、不写引号内可读文字（模板场景内禁止任何可辨认文字/logo/产品名/公司名）；顶部 3–6 字、底部 1–2 行。出图顺序竖版 3:4 → 参考本期竖版做 4:3 → 参考本期 4:3 做 16:9，锚点别乱；文件名 `NN 选题 v1.jpg` / `NN 选题 4比3 v1.jpg` / `NN 选题 16比9 v1.jpg`，归档 `04-封面/`。署名只写「林见鹿 / 保险经纪」，无执业证号、无免责语。
34. **`caption_kit` 配文公式别写生硬免责**：「以合同为准 / 不构成任何投资建议」会被 check 标 error，要换成口语合规句；标签 4–6 个、`#` 开头、带系列话题；禁用承诺词；身份写「保险经纪从业人员」。主推 A 体 `第X集｜概念是什么？一口气讲清楚` + 第二钩子。
35. **`character_kit.py` 目前是预览版，不是正式底座**：主角新表情手势、黑团新眼神、三类配角只在预览里；**没改 `film_kit.py` 默认造型**。按鹿哥规矩人物改造型先出预览图（`examples/v3_character_preview.py` → `图板_角色扩充_预览.png`）等确认；确认后才并入 `film_kit.py`，并入后再跑 `regress_check.py` 保 ep01 不改。
36. **改底座/新模块后跑一键回归**：`python3 <SKILL>/scripts/regress_check.py --ep <ep01工程> --baseline <SKILL>/examples/ep01_regression_baseline.json --check-video` → 必须 `PASS (stills 49 ...)`。baseline 存 49 个静帧 md5 + silent mp4 md5（`6a2af5203156e3ab5e0beebea5ee30b9`）。新增纯 opt-in 模块不影响 ep01；一旦动 `film_kit.py` 任何默认路径，回归不过不许收工。
37. **预设不是偷懒许可证**（鹿哥 2026-12-22）：有 `scene_kit / motion_kit / chart_kit / character_kit` 也要先读文稿、再为本集内容设计专属画面。**每集至少 2–3 个只属于这集的新素材**（场景细节/道具/角色动作/图表/装置），不能整集只换文字套同一个壳；同一套组件也别跨集原样连用。能把知识点做成会演的动作就新画，预设只兜底和提速。
38. **节目壳补件的摆放**：`resource_bar` 整条宽（默认 3×112+标题 64≈416 逻辑 px）放顶部右侧 y≈54–100，别压左上名片和章节条（预检第 3 节只查大字标注，自己 still 看一眼）；`concept_card` 是 232×96，`next_episode_card` 文案超宽会加省略号；深底 `tone="dark"`、浅纸 `tone="paper"`。片尾「林见鹿像素立牌」属于新人物造型，**必须按人物规矩先出预览给鹿哥确认**，不要直接往 `film_kit` 里塞。