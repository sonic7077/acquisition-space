# Skill 失败复用、快慢双队列与异步预配发布优化方案

> **文档定位**：针对当前创作与发布链路的四项核心改造（Skill 失败复用、快慢双队列、预计时长建模与防迟到抢占调度、结果区对象化与唯一发布引擎预配发布）及下线入口收敛进行细化方案设计，作为后续分阶段实施的技术蓝本。

---

## 一、总体架构与模块协同

四项改造共同构成「异步内容生产 + 确定性按时发布」的闭环体系：

1. **Skill 失败断点与跨任务缓存**：消除失败重跑导致的 AI 分镜、TTS 配音、视觉解析重复计费与重复耗时，并为端侧抢占暂停提供可恢复的断点基座。
2. **快慢双队列与礼让调度**：隔离交互式快任务（图文/视频 Demo/短正片）与后台慢任务（高清长视频），消除长片阻塞前台预览的问题。
3. **预计时长建模与发布防迟到抢占（独立模块）**：为视频任务持久化预计生成时长，既用于快慢队列分流，也驱动基于发布时间（`planned_at`）的动态优先级排序与「提前 20 分钟」防迟到抢占。
4. **结果区对象化与唯一发布引擎收口**：全系统统一收口至独立发布服务（`PublishTarget` / `publish_service`），支持在正片渲染期间即完成发布预配置（默认推草稿箱，勾选后自动发布），并隐藏计划下线的「内容创作（试用）」与「Skill 准入中心 / Skills 导入流程」菜单入口。

```mermaid
flowchart LR
    A["用户确认小样 Demo"] --> B["提交正式成品任务\n计算并存储 estimated_render_sec"]
    B --> C{"队列分流与截止时间调度"}
    C -->|"图文 / 视频 Demo / 极短正片"| D["快队列 skill_fast\n交互优先 · 秒级/十秒级"]
    C -->|"高清长视频正片"| E["慢队列 skill_slow\n按发布时间 EDD 动态排序"]
    B --> F["结果区立即呈现任务对象\n（执行中看任务详情 / 已完成看效果）"]
    F --> G["预配发布（唯一发布引擎）\nWAITING_MEDIA · 默认推草稿箱"]
    G -->|"同步 publish_deadline_at"| C
    C -->|"预计完工晚于 planned_at - 20min"| P["触发防迟到抢占\n分片边界暂停低优任务 → 优先跑紧急任务"]
    P --> E
    E -->|"成功 + 自动质检通过"| H["自动回写 Asset 并激活\nPublishTarget (SCHEDULED/QUEUED)"]
    E -->|"中途失败"| I["发布单联动挂起\nBLOCKED_MEDIA_FAILED"]
    I -->|"一键断点重试"| J["命中云端指纹缓存 + 端侧断点\n跳过已成功 AI 与配音"]
    J --> E
```

---

## 二、模块 1：Skill 失败断点复用与跨任务 AI 阶段缓存

### 2.1 当前代码现状与缺口

| 链路模块 | 已有能力 | 现有缺口 |
|---|---|---|
| 独立视频引擎 `backend/app/pixel_media.py` | 已有 `_saved_narration_valid`、`_has_resume_checkpoint`、`reuse_audio`、`reused_covers` 及蝉镜异步任务 `task_id` 恢复 | 仅局限于旧 `pixel_media` 链路，未下沉为公共机制 |
| 时间轴视频准备 `backend/app/local_workshop/timeline_bundler.py` | 单工作目录内有 `narration.wav` / `flat_plan.json` / `markmap_outline.md` / `storyboard.json` 存在性跳过逻辑 | 每次新建/重试均分配全新 `job_id` 与全新目录，无法跨任务或跨重试继承中间产物 |
| 统一媒体工作台 `backend/app/local_workshop/media_tree.py` | 已成功节点导出正片时可 0 AI 复用 `existing_timeline_bundle`；语义微调时会复制父节点的 `narration.wav` 与 `captions.json` | 节点处于 `preparing` 阶段或本机渲染失败时，缺少断点续跑入口 |
| 其他 AI Skill（视觉仿版 VLM、知识库改写等） | 无独立阶段落盘 | 下游出图/渲染失败重跑时，上游 LLM/VLM 调用重复执行 |
| 本机执行端 `executor/skill_runtime.py` | 已下载插件包与 `media_refs` 缓存可复用 | `SkillRunner.run_plan` 的 `finally` 块无条件 `shutil.rmtree(scratch_dir)`，后半段失败会直接销毁端侧预处理与已完成分片 |

### 2.2 详细设计方案

#### 1. 云端：支持跨任务的“阶段产物表 + 内容指纹（Stage Input Hash）”缓存
- **已确认策略**：默认开启**跨任务内容指纹命中**（即使删除失败任务后用相同文案/参数重新发起，也能自动跳过已成功的 AI/配音阶段），并在发起/重试入口提供 **「忽略缓存，强制重做」** 勾选框。
- 每个阶段在通过完整性门禁校验后写入持久化缓存目录并登记索引（LRU/TTL 默认 7 天）：

| 阶段类型 | 典型产物 | 内容指纹（Input Hash）组成 | 完整性校验门禁 |
|---|---|---|---|
| `semantic_refine` | 调整后的 `content_manifest` | `hash(原manifest, feedback_text, 模型配置)` | JSON 结构合法且非空 |
| `tts_narration` | `narration.wav` + `captions.json` | `hash(口播正文, 音色/语速配置, TTS引擎)` | WAV 可读、时长 ≥ 0.2s、字幕非空列表 |
| `ai_storyboard` | `flat_plan.json` / `markmap_outline.md` / `storyboard.json` | `hash(标题, 正文, captions_sha256, scheme, prompt, 模板版本)` | 通过对应 `sanitize_*` 校验 |
| `vlm_style_parse` | 提取的色板与版式 tokens | `hash(参考图sha256, 解析模式, 模型版本)` | 输出符合 `style_tokens` schema |
| `kb_enrich` | 知识库补全后的文案 | `hash(输入正文, 知识库版本/范围, 目标渠道, 改写目标)` | 非空且字数合法 |
| `timeline_bundle` | `timeline-bundle.tar.gz` + `mix.m4a` | `hash(上述阶段产物sha256, client_preprocess标记, 引擎版本)` | 压缩包与音频可读且非零 |

#### 2. 端侧：失败与抢占暂停保留 `scratch_dir` + 步骤/分片级续跑
- **成功或用户显式取消**：立即删除 `scratch_dir`。
- **异常失败或被高优任务抢占暂停**：保留 `scratch_dir` 并写入 `checkpoint.json`（记录已完成 `step_id`、客户端预处理产物如 `whisper_words.json` / `mixed_audio.m4a`，以及 `render.timeline_video` 已完成编码的 `chunk_i.mp4` 清单）；由 `PluginManager.prune_cache` 按 48 小时 TTL 自动清理过期失败现场。
- 续跑或恢复时携带 `resume_from_job_id` 与阶段指纹，核对一致后跳过已完成步骤与分片，直接从未完成分片继续。

#### 3. 脏缓存防死循环与计费幂等
- **双重试入口**：默认 **「断点续跑（复用已完成的 AI/配音）」** 并展示复用清单与预计节省时长；二级操作提供 **「强制从头重做」**。
- **连续失败自保护**：记录同一内容指纹在渲染阶段的连续失败次数，连续失败 ≥ 2 次时前端自动高亮提示建议勾选「重新生成分镜/忽略缓存」重跑。
- **计费与幂等**：命中云端阶段缓存时标记 `reused_stages`，**严禁重复扣减 AI Token / TTS 积分**；第三方异步计费任务（如蝉镜音频/数字人）沿用 `external_task_id` 反查，杜绝状态未明时盲目重提。

---

## 三、模块 2：本机快慢双队列与礼让调度

### 3.1 当前代码现状与瓶颈
- `backend/app/operations/transport.py` 将所有本地创作与插件包任务挤在单一 `skill_exec` lane、统一优先级 `60`。
- `executor/vcat_agent.py`（单实例与 `MultiProfileWorkerHost`）每个 Profile 仅开 **1 个 `vcat-skill-exec` 串行线程**，长视频正片会彻底卡死后续图文卡片和视频 Demo。
- `backend/app/operations/agent_routes.py` 的 `_try_lease_command` 已原生支持多 `lanes` 与 `priority` 排序，底座扩展成本低。

### 3.2 双队列划分规则

| 队列通道 | 定位 | 归属任务范围（已确认） | 默认优先级 | 典型耗时 |
|---|---|---|---|---|
| **快队列 `skill_fast`** | 交互优先、所见即所得 | • **所有图片/卡片类任务（含 Demo 与多规格图片正片）**<br>• **所有视频 Demo 小样**<br>• **预计生成时长 `estimated_render_sec ≤ 60s` 的短平快视频正片**（由模块 3 评估驱动）<br>• 轻量探查 `media.probe`、插件包按需安装 `plugin_install` | 图片 `20` / Demo `30` / 短正片 `40` | 1s ~ 60s |
| **慢队列 `skill_slow`** | 后台吞吐、支持截止时间动态重排 | • **常规及长时长视频正式成品**（`estimated_render_sec > 60s`）<br>• 耗时本地音频转写 `asr.transcribe` | 动态优先级（见模块 3，默认基准 `70`） | 1min ~ 15min |

### 3.3 端侧资源隔离、礼让机制与跨端兼容

#### 1. 分级并发 + 慢任务分片边界礼让（已确认策略）

```mermaid
flowchart TD
    Q["快队列收到新任务"] --> T{"任务资源类型?"}
    T -->|"轻量（图片/Pillow/probe）"| P1["直接并行执行\n不打断慢队列"]
    T -->|"重浏览器/编码（视频 Demo / 短正片）"| M{"本机内存 >= 24GB 且核数 >= 10?"}
    M -->|"是（高配机）"| P2["受控并行\n慢任务降为单分片 + 低进程优先级"]
    M -->|"否（常规办公本）"| P3["向慢队列发送 yield_event\n慢任务在当前分片边界暂停并写 checkpoint\n释放 Chrome/FFmpeg 让快任务独占出片后自动续跑"]
```

- 慢队列子进程统一启用低进程优先级（macOS `nice` / Windows `BELOW_NORMAL_PRIORITY_CLASS`）。
- 礼让暂停期间，慢队列心跳保持租约续期（`extend_lease`），进度文案显示 `“已礼让前台预览/紧急任务，稍后自动续跑”`，防止被服务端超时收口。

#### 2. 多 Profile 跨槽位算力闸门 & 插件包安装锁
- **全局硬件算力闸门**：在 `MultiProfileWorkerHost` 及共享运行态目录级引入跨 Profile 共享的并发闸门，整机限制重视频并发数（常规机 = 1，高配机 ≤ 2）与图片并发数（≤ 2），避免多账号槽位放大并发把机器打爆。
- **插件包并发互斥**：`PluginManager.install_pack` 增加按 `pack_id` 维度的线程锁 + 跨进程文件锁，防止快慢双队列同时安装同一插件包导致重复下载或解压写坏。

#### 3. 新旧客户端平滑兼容
- 新客户端心跳上报 `capabilities.supported_lanes = ["instant_read", "throttled", "heavy_publish", "skill_fast", "skill_slow", "skill_exec"]`。
- 服务端按节点能力动态路由：新端走 `skill_fast` / `skill_slow`；未升级的旧端自动回落到 `skill_exec`，并依赖 `priority` 排序实现排队期插队（快任务、紧迫截止任务排在普通慢任务前面）。

#### 4. 队列看板与弹窗布局优化（按批注要求）
针对当前顶栏 `.exec-popover`（目前仅 `width: min(480px, 92vw)`，每条任务纵向堆叠 4 行）及队列明细弹窗进行紧凑宽屏改版：
- **弹窗整体拉宽**：桌面端将 `.exec-popover` 拉宽至 `min(820px, 92vw)`（队列明细弹窗同步适配宽屏），彻底消除信息挤压与频繁折行；
- **2 组过滤条件同行并排**：将现有的 2 组过滤条件（例如「设备范围：我的设备 / 全部团队」与新增的「队列/状态筛选：全部 / 快队列 / 慢队列 · 在途 / 已完成」）压缩至**同一工具栏单行左右排布**，不额外占用多行高度；
- **任务列表单行紧凑展示**：每条任务采用单行定宽 Grid 列展示，从左到右一字排开：
  `[队列徽章(快/慢)]` | `[任务标题 · 规格]` | `[进度条 + 阶段%]` | `[开始 / 已耗 / 预计完工]` | `[发布截止与预警(如有)]` | `[取消 / 重试 / 直达稿件]`
  仅在出错或被礼让/抢占时以紧凑 tooltip 或单行副文本提示原因，大幅压缩弹窗总高度、一次可总览更多任务。

---

## 四、模块 3（独立功能点）：视频预计耗时建模、发布截止时间动态排序与防迟到抢占

> 本模块作为**独立可配置、可单独自动化验证的核心调度功能点**设计，连接「模块 2 队列调度」与「模块 4 预配发布」。

### 4.1 预计生成时长评估与持久化（`estimated_render_sec`）
在视频任务完成云端准备（或已知音频时长、分辨率、帧率、引擎类型）入队前，实时评估其预计耗时并**持久化落盘**（同时记录在 `workshop_jobs.payload.estimated_render_sec` 与 `AgentCommand.arguments` / 调度元字段中）：

1. **计算模型**：
   - 总帧数：$N_{\text{frames}} = \text{duration\_sec} \times \text{fps}$；
   - 节点历史速率 $R_{\text{fps}}$：优先取目标 `node_id` 在相同 `(engine, width×height)` 下最近 10 次成功任务的指数加权平均速率（EWMA `avg_fps`，`skill_runtime.py` 执行结果已上报该指标）；无历史样本时，按节点硬件能力（CPU 核数、内存、是否支持硬件编码）查保守基准表；
   - 预计耗时：
     $$\text{estimated\_render\_sec} = \left\lceil \left( T_{\text{preprocess}} + \frac{N_{\text{frames}}}{R_{\text{fps}}} + T_{\text{encode\_overhead}} \right) \times 1.2 \right\rceil$$
     其中 $1.2$ 为保守安全系数，避免乐观低估导致误判不抢占。
2. **双用途**：
   - **快队列准入依据**：当某视频正片满足 `estimated_render_sec ≤ FAST_QUEUE_THRESHOLD_SEC`（默认 `60s`，可配置）时，自动归入 `skill_fast` 快队列；
   - **截止时间推算依据**：作为后续队列累计完工时间预测与抢占判定的核心输入。

### 4.2 基于发布时间的动态优先级排序（EDD）
- 当一个正片任务绑定了确定发布时间 `planned_at`（通过模块 4 预配发布创建或修改）时，系统将最近的有效截止时间 `publish_deadline_at`（取该任务关联的所有未取消发布单中最早的 `planned_at` / `prepublish_at`）同步写入任务与指令记录。
- 慢队列 `skill_slow` 取任务排序规则升级为：
  1. **紧急抢占态**（标记为 `deadline_urgent=True` 的疑似延迟任务）最高优；
  2. **已确定发布时间的任务**：严格按 `publish_deadline_at ASC`（发布时间越早优先级越高）排序；
  3. **未绑定发布时间的任务**：按 `created_at ASC` 排在有发布时间的任务之后。
- 用户在排队期间新增、修改或取消发布时间时，立即重算并刷新队列优先级与顺序。

### 4.3 「提前 20 分钟」疑似延迟检测与抢占机制

设定默认安全缓冲期 `DEADLINE_BUFFER_SEC = 1200`（提前 20 分钟），每个绑定发布时间的任务的目标完工红线为：
$$T_{\text{target\_finish}} = \text{publish\_deadline\_at} - 20\text{min}$$

#### 1. 滚动完工时间仿真（Schedule Simulation）
每当出现以下事件之一（新任务入队、任务绑定/修改 `planned_at`、任意任务完工或进度刷新）时，服务端针对该节点运行一次轻量仿真：
- 计算当前正在执行任务 $T_{\text{running}}$ 的剩余预计时长：
  $$T_{\text{rem}} = \max\left(0,\ \text{estimated\_render\_sec} \times \left(1 - \frac{\text{percent}}{100}\right)\right)$$
  （若已有端侧实时 `eta_seconds`，优先采用实测平滑值）。
- 按当前队列顺序累加所有排在前面任务的 `estimated_render_sec`，得出每个排队任务 $T_i$ 的预计完工时间 $\hat{F}(T_i)$。

#### 2. 抢占触发条件与防抖动护栏
若存在排队任务 $T_{\text{urgent}}$ 满足 $\hat{F}(T_{\text{urgent}}) > T_{\text{target\_finish}}(T_{\text{urgent}})$（即**疑似延迟**），依次检查以下 4 条护栏：

| 护栏条件 | 判定逻辑 | 目的 |
|---|---|---|
| **护栏 1：临近完工不打断** | 若 $T_{\text{running}}$ 剩余耗时 $\le 60\text{s}$ 或进度 $\ge 90\%$，**不抢占** | 避免做无意义的切换损耗 |
| **护栏 2：不可抢占更紧急任务** | 若 $T_{\text{running}}$ 本身也有发布时间且 `deadline(running) <= deadline(urgent) + 15min`，**不抢占** | 防止两个紧急任务互相踩踏、反复切换 |
| **护栏 3：单任务防饿死/防抖动** | 单个任务累计被抢占次数已达上限（默认 `max_preemptions = 2`）时，仅在 $T_{\text{urgent}}$ 极端临期时允许再抢占 | 防止低优任务永久饿死 |
| **护栏 4：已注定违约也显式预警** | 即使立即抢占仍有 $\text{now} + \text{est}(T_{\text{urgent}}) > T_{\text{target\_finish}}$，仍优先执行但**立即推送橙/红色超时预警**提醒用户改期 | 避免系统默默“努力却赶不上”而不告知用户 |

#### 3. 抢占执行闭环（端云协同）
1. 服务端向节点下发轻量即时指令（走 `instant_read` 通道）`skill_plan_pause`（携带 `job_id = T_running`、`reason = "deadline_preempt"`）；
2. 客户端 `SkillRunner` 置位该任务的 `pause_event`，等待当前正在处理的单个分片编码完毕（通常数秒内），将已完成分片写入 `checkpoint.json` 后安全退出进程，回传状态 `paused_preempted`（**不删除 `scratch_dir`**）；
3. 服务端将 $T_{\text{running}}$ 自动放回队列（保留其进度与 `resume_from_job_id`），优先租出 $T_{\text{urgent}}$；
4. $T_{\text{urgent}}$ 完工后，节点自动拉回 $T_{\text{running}}$ 并从 `checkpoint.json` 无缝续跑剩余分片。

### 4.4 独立验证方案（单独验收）
为模块 3 建立独立的自动化测试套件（后端单元/仿真测试 + 端云联动集成测试），不与其他模块混测：

| 验证编号 | 验证场景 | 预期断言 |
|---|---|---|
| **V3-1** | 视频预计耗时估算与历史自校准 | 1) 无历史数据时按硬件基准产出合理 `estimated_render_sec` 并落盘；<br>2) 完成若干任务上报 `avg_fps` 后，同类新任务估时按 EWMA 自动收敛；<br>3) `estimated_render_sec <= 60s` 的短视频正片自动路由至 `skill_fast` |
| **V3-2** | 发布时间 EDD 动态排序 | 3 个慢队列任务分别设置 `planned_at` 为 18:00、15:00、无发布时间 → 实际出队顺序严格为 `15:00 → 18:00 → 无发布时间`；动态将原 18:00 改早为 14:00 后立刻重排到队首 |
| **V3-3** | 提前 20 分钟缓冲红线触发抢占 | 节点正在运行无发布时间的 10 分钟长任务 $A$（进度 20%），插入 5 分钟任务 $B$ 且发布时间在 24 分钟后 → 仿真计算 $\hat{F}(B)$ 晚于 `planned_at - 20min` → 自动触发 `skill_plan_pause(A)` → $B$ 优先执行并按时完成 → $A$ 自动从断点续跑完工 |
| **V3-4** | 四重护栏边界验证 | 1) $A$ 剩余 40s（或进度 92%）时不触发暂停；<br>2) $A$ 发布时间比 $B$ 更早时不触发暂停；<br>3) $A$ 已被抢占 2 次时触发防饿死规则；<br>4) 即使抢占也晚于发布时间时，产出 `DEADLINE_AT_RISK` 预警事件 |
| **V3-5** | 端侧暂停-恢复产物完整性验收 | 被抢占暂停的真实时间轴视频任务恢复后，已完成分片不重跑（`reused_chunks > 0`），最终合并视频的帧数、总时长、音画同步与不间断渲染一致 |

---

## 五、模块 4：结果区统一对象展示、唯一发布引擎收口与菜单下线

### 5.1 核查结论：发布体系现状与入口收敛

经过对全仓库代码与本地全部数据库（`.data/system.db`、`.data/test-publish-env/system.db` 及验证库）的只读核查，确认如下事实：
1. **真实发布数据 100% 在唯一正式发布引擎中**：
   - 所有真实排期与执行记录均位于 `records.kind='schedules'` + `publish_targets` + `publish_attempts` + `publish_events`（由独立服务 `backend/app/publish_service/scheduler.py` 驱动）；例如本地测试发布库中 `publish_targets=11`、`publish_attempts=14`、`publish_events=40`、`schedules=11`。
2. **`workshop_scheduled_publishes` 为历史遗留空壳，零执行数据**：
   - 所有数据库中 `records.kind='workshop_scheduled_publishes'` 均为 **0 条记录**，代码库中仅被旧试用页 `WorkshopCreatePage.tsx` 调用，没有任何后台调度器消费它。
3. **入口现状核查**：
   - `frontend/src/App.tsx` 已将 `#local-workshop`、`#workshop-create` 重定向回 `assets`（待发布任务）；
   - 侧边栏「管理」分组中仍保留 `["skill-studio", "Skill 准入中心", BrainCircuit]`（对应 `SkillStudioPage.tsx`，承载 Skills 导入流程）。

**已确认收口决策**：
- **唯一发布逻辑**：全系统彻底统一只走独立发布服务（`PublishTarget` / `/api/schedules`），停用并下线 `workshop_scheduled_publishes` 写入路径；
- **隐藏计划下线入口（不删代码，仅隐藏菜单）**：
  - 保持「内容创作（试用）」入口移除/重定向状态；
  - 隐藏侧边栏「Skill 准入中心（Skills 导入流程）」菜单项（保留原有页面与后端代码，仅从导航菜单与默认可见入口中隐藏）。

### 5.2 结果区统一对象模型（聚焦「待发布任务 → 统一媒体工作台」）

在 `UnifiedMediaStudioPanel.tsx` 结果区中，**只要创建了任务（无论 Demo 还是各渠道规格正片），一律立即以对象卡片/标签形态呈现**：

| 对象状态 | 列表/标签展示 | 点击查看详情展示内容 | 允许的快捷动作 |
|---|---|---|---|
| `preparing` / `queued` / `running` / `paused_preempted` | 状态徽章 + 进度 `%` + 快/慢队列标记 + 预配发布角标（草稿箱/自动发布） | **任务执行详情面板**：阶段进度条、所在队列与排队位次、已耗/预计总时长（`estimated_render_sec`）/预计完工时间、复用阶段明细、是否处于礼让/被抢占状态；**若为正片对象，直接展示可编辑的「发布配置面板」** | 取消任务、配置/修改发布计划（仅正片） |
| `succeeded` | 绿色就绪 + 规格/渠道 + 发布状态角标 | **效果预览面板**：图片灯箱 / 视频播放器 + 分辨率/时长/体积/本机文件检测 + 已关联发布单状态 | 预览确认、配置/修改发布、收藏模板、重新导出 |
| `failed` / `cancelled` | 红色失败 / 灰色取消 + 发布阻塞提醒 | **诊断与恢复面板**：失败阶段与错误原因、已保存可复用的 AI/配音阶段清单、关联发布单阻塞状态 | **断点续跑（复用 AI）**、强制重做、调整/取消关联发布 |

> **Demo 禁发红线（已确认）**：Demo 对象绝不允许直接配置发布。在 Demo 对象上提供的快捷入口明确命名为 **「生成正片并配置发布」**，点击后先创建对应规格的正式成品任务，再将发布配置绑定到该正片任务上。

### 5.3 唯一发布引擎的 `WAITING_MEDIA` 预配置发布闭环

在正式发布体系（`schedules` + `PublishTarget` + `publish_service/scheduler.py`）中扩展前置状态 **`WAITING_MEDIA`（等待成片就绪）** 与 **`BLOCKED_MEDIA_FAILED`（成片异常阻塞）**：

```mermaid
stateDiagram-v2
    [*] --> WAITING_MEDIA: 正片渲染期间提交发布配置\n(默认: 推草稿箱 / 可勾选: 自动发布)
    WAITING_MEDIA --> WAITING_MEDIA: 随时修改发布时间/账号/推稿或自动发模式
    WAITING_MEDIA --> CANCELLED: 用户取消发布
    WAITING_MEDIA --> BLOCKED_MEDIA_FAILED: 正片失败 / 取消 / 自动质检不通过
    BLOCKED_MEDIA_FAILED --> WAITING_MEDIA: 用户触发正片断点重试
    WAITING_MEDIA --> SCHEDULED_OR_QUEUED: 正片完工 + 自动质检通过\n自动注册 Asset 并回填 PublishTarget
    WAITING_MEDIA --> MISSED: 到点仍未完成且超过 30 分钟追发窗口
    SCHEDULED_OR_QUEUED --> PUBLISHED: 独立 publish_service 按原三段式链路执行
```

#### 核心规则与安全护栏（均已确认）
1. **默认安全模式：默认推送草稿箱，勾选后才自动发布**
   - 预配发布表单默认模式为 `mode = "draft"`（成片就绪后自动推送至目标平台草稿箱，待人工二次确认）；
   - 提供显式勾选框 **「成片质检通过后自动按计划发布」**，勾选后切换为 `mode = "publish"`（`auto_publish`）。
2. **自动质检闸门（防盲发）**
   - 正片完成后自动回填 `PublishTarget` 前，强制执行自动化质检：`media.probe` 校验文件存在且非零、时长与配音误差在阈值内、含有效音轨、首/中/尾抽帧非纯黑屏。任一项不通过则拦截流转并置为 `BLOCKED_MEDIA_FAILED`，推送通知请人工核查。
3. **定时发布到点未完成策略（30 分钟追发窗口）**
   - 定时发布到达 `planned_at` 时若成片仍在渲染，允许在系统追发窗口（`catchup_minutes = 30` 分钟）内完成后自动补发/补推草稿；超过 30 分钟仍未就绪则置为 `MISSED` 并通知用户改期，**绝不发出空媒体**。
   - 立即发布/立即推草稿模式定义为「成片质检通过后立即执行」（配超时保护，如超 6 小时才完工则降级为仅入草稿箱并提醒确认）。
4. **公众号等特殊渠道自动托管上传**
   - 预配目标平台为「公众号」时（后端规则禁止 `local_path`），自动为该正片任务标记 `require_server_upload = True`，成片完成时由端侧自动上传至服务端资产库后再激活发布单。
5. **稿件版本漂移与本机离线提示**
   - 后台渲染期间若用户改稿导致 `draft_version` 递增，预配发布单保留发起时的内容快照并展示“原稿已有新版本”提醒；
   - 本机路径成品在详情页提示“请保持对应本机执行端在线”，离线时无缝复用现有 `WAITING_CLIENT_ONLINE` 唤醒机制。

---

## 六、分阶段实施与独立验收计划

| 阶段 | 包含范围 | 核心交付与验收点 |
|---|---|---|
| **Phase 1：快慢双队列 + 宽版单行队列看板 + 菜单隐藏** | • 服务端 `skill_fast` / `skill_slow` 双 lane + 旧端 `priority` 兼容<br>• 客户端双轮询线程 + 常规机分片边界礼让 + 高配机受控并行 + 跨 Profile 算力闸门 + `pack_id` 锁<br>• 顶栏队列弹窗拉宽、2 组过滤条件同行、单条任务单行紧凑展示<br>• 隐藏侧边栏「Skill 准入中心」菜单并停用 `workshop_scheduled_publishes` 写入 | 1) 长视频正片渲染时，图文/Demo 不被阻塞；<br>2) 宽版队列弹窗信息密度达标、无错位；<br>3) 旧版客户端兼容降级正常 |
| **Phase 2：阶段指纹缓存与失败断点续跑** | • 云端统一 Stage Artifact 跨任务指纹缓存（TTS / AI 导演 / 语义微调 / VLM / 知识库补全）<br>• 端侧失败与暂停保留 `scratch_dir`（48h TTL）+ `checkpoint.json` 分片续跑<br>• 「断点续跑」与「强制重做」双入口 + 积分防重扣 | 1) 失败重跑及同文案跨任务重跑 0 重复 AI/TTS 调用；<br>2) 端侧分片级断点恢复正常；<br>3) 连续失败触发脏缓存提醒 |
| **Phase 3：预计耗时建模 + 防迟到抢占（独立功能与独立验证）** | • 视频 `estimated_render_sec` 建模落盘与历史 `avg_fps` 自校准<br>• 短正片（≤60s）自动进快队列<br>• 基于 `publish_deadline_at` 的 EDD 排序 + 提前 20 分钟缓冲红线仿真与 `skill_plan_pause` 抢占闭环 | 独立通过 **V3-1 ~ V3-5** 全部 5 组自动化验证用例（见 4.4 节） |
| **Phase 4：结果区统一对象化 + 唯一发布引擎 `WAITING_MEDIA` 闭环** | • 统一媒体工作台结果区展示全部任务对象（Demo + 进行中/失败/已完成正片）<br>• 正式 `PublishTarget` / `schedules` 支持 `WAITING_MEDIA` 与 `BLOCKED_MEDIA_FAILED`（默认推草稿箱，勾选自动发布）<br>• 自动质检闸门 + 30 分钟追发窗口 + 公众号自动托管上传 + Demo「生成正片并配置发布」快捷入口 | 1) 确认 Demo 后一次提交正片渲染与预配发布，成片后自动推草稿箱或自动发布；<br>2) 质检失败/成片失败准确阻断并联动断点重试恢复；<br>3) 全系统仅保留一套唯一发布引擎 |
