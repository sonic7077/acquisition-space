# 本机执行端并发调度与小V猫 MCP 高效访问改造方案

## 1. 背景与问题诊断

### 1.1 线上真实痛点
在多账号日常运营场景中，用户需要频繁通过 Web 页面访问本机执行端（`vcat_agent.py`）和小V猫桌面端 MCP（`http://127.0.0.1:3199/mcp`），包括查看评论、查看私信、发送评论回复、发送私信、查看账号/作品状态与发布内容。当前线上暴露出三个突出问题：

1. **交互响应极慢**：打开「评论与私信」页面经常转圈 20 秒以上甚至超时失败；
2. **串行队头阻塞**：同一执行节点在下载视频、提交发布或跑后台同步时，查看评论/私信、回复消息等操作全部被堵在后面；
3. **队列雪崩堆积与不可观测**：前端右上角频繁出现 `执行中 42` 这类高积压数字，页面却看不到具体是哪些指令卡住了。

### 1.2 代码级根因定位
结合现有代码与真机实测，上述问题由以下 6 处具体实现叠加引发：

| 编号 | 代码位置 | 根因说明 | 实际后果 |
|---|---|---|---|
| R1 | `executor/vcat_agent.py:1133, 2274-2278` | `requires_rate_limit` 未透传到 Agent，导致所有读写指令共用 1 把全局 `3.2s` 串行锁，且每次调用前都执行 `probe_local_mcp()`（清空 `Mcp-Session-Id` 并重发 `initialize` + `notifications/initialized` + `tools/list` 共 3 次额外请求） | 原本 `5~15ms` 可并发的只读查询被强行拖慢为 `3.2s/条` |
| R2 | `backend/app/operations/agent_routes.py:110-129`、`executor/vcat_agent.py:3010-3020` | 服务端单队列严格按 `created_at ASC` 出队；Agent 单循环串行 `poll_once()`，媒体下载与 300s 长发布提交全程占用唯一通道 | 任意重任务都会堵死评论、私信和所有读操作 |
| R3 | `backend/app/operations/transport.py:467-472` | 同步等待 `20s` 返回 `TIMEOUT` 后，**不清理** `agent_commands` 中仍为 `queued` 的记录；也无 `expires_at` 过期机制 | 超时后的“尸体指令”滞留队列，叠加 30s 私信心跳 / 5 分钟评论心跳形成堆积雪崩 |
| R4 | `backend/app/operations/service.py:8007-8065, 8734-8748`、`frontend/src/pages/ops/OpsInteractions.tsx:342-363` | 打开一次「评论与私信」并发打 `comments` + `comments/summary` + `messages/sessions`；空结果时 `_query_vcat_interaction_list` 自动多轮降级重试并兜底 `get_unread_messages` | 单次打开页面可放大成 **7~10 次**受限 MCP 调用（小V猫侧硬耗时 `21~30s`，直接打穿 20s 超时） |
| R5 | `backend/app/operations/service.py:9095-9178, 9273-9278` | 后台发言方校准 `_schedule_dm_direction_calibration` 单批最多连续派发 **25 条** `vcat_get_session_messages(refresh=True)`；且 `_has_idle_online_node_for_actor` 误判状态为 `("queued", "running")` 而非 `("queued", "leased")` | 节点正忙时仍触发后台私信心跳，且校准任务一口气塞满队列 |
| R6 | `backend/app/operations/routes.py`、`frontend/src/App.tsx:524` | 仅有节点级汇总计数（`queued_commands + running_commands`），缺少指令队列明细接口与清理入口 | 线上出现 `执行中 42` 时无法从页面定位卡在哪条指令 |

---

## 2. 本机真实小V猫 MCP（`vcat 3.1.0`）实测基线

为避免拍脑袋设计“伪并发”方案，2026-12-13 在本机真实小V猫（`vcat 3.1.0`，`http://127.0.0.1:3199/mcp`，9 个测试账号含抖音/小红书/视频号/公众号）完成了实测，得出决定架构边界的 **4 条硬事实**：

### 2.1 小V猫内置「服务端全局 3 秒排队器」（非 429 报错）
- 受限工具并发到达时，小V猫不会报错拒绝（实测 10 并发 `10/10` 全部 `HTTP 200`），而是在服务端内部按**精确 `3000ms`/条**串行放行（第 1 条瞬返，后续 `~3s / ~6s / ~9s`）。

### 2.2 限流粒度：整机全局 1 把锁（不分账号、不分平台、不分 Session、读写共用）

| 验证维度 | 实测方式 | 实测结果 | 结论 |
|---|---|---|---|
| 同 Session vs 多 Session | 1 个 vs 4 个独立 `Mcp-Session-Id` 并发 4 条请求 | 同 Session：`20ms / 2975ms / 5980ms / 8980ms`<br>多 Session：`7.7ms / 2973ms / 5968ms / 8970ms` | 多建 Session **无法绕开** 3 秒桶；同一 Session 支持安全并发复用 |
| 跨账号 / 跨平台 | 并发对抖音 `uid1` 与小红书 `uid2` 调 `vcat_list_comments` | 抖音 `21.3ms`、小红书 `3019.3ms`（同批 `vcat_list_accounts` 仅 `20.3ms`） | **不分业务账号、不分平台** |
| 跨账号写操作 | 对两个不同 `uid` 连续调无副作用写工具 `vcat_set_account_remark` | `62.4ms` → `2998.2ms` → `3004.3ms` | 写操作同样**整机全局 3 秒** |
| 读写交错 | `list_comments` → `set_remark` → `list_comments` | `13.0ms` → `3046.1ms` → `2954.0ms` | **评论/私信只读工具与写工具共用同一个 3 秒全局桶** |

### 2.3 工具双阵营实测分类

| 阵营 | 单次耗时 | 并发能力 | 实测确认工具清单 |
|---|---|---|---|
| **A 类：不限流（秒返真并发）** | **3 ~ 16 ms** | **真并发**（8 并发墙钟仅 **`44.0ms`**，且在 B 类排队期间插队 `vcat_list_accounts` 仍仅 **`20.3ms`**） | `vcat_list_accounts`、`vcat_list_publish_tasks`、`vcat_get_publish_task_stat`、`vcat_list_drafts`、`vcat_list_posts`、`vcat_get_post_stat`、`vcat_get_post_trend`、`vcat_get_post_sync`、`vcat_list_verify_results`、`vcat_list_punish_feeds`、`vcat_list_groups`、`vcat_list_tags`、`vcat_get_publish_options` |
| **B 类：全局 3 秒串行桶** | 首条 `6~60ms`，后续每条 `+3000ms` | 服务端硬串行（`N` 条墙钟即 `3N` 秒，无法靠并发提速） | `vcat_get_comment_summary`、`vcat_list_comments`、`vcat_list_message_sessions`、`vcat_get_unread_messages`、`vcat_get_overview`、`vcat_get_account_stats`、`vcat_list_monitor_tasks`、`vcat_list_login_links`、`vcat_set_account_remark` 及各类写操作 |

### 2.4 架构设计第一性结论
1. **A 类工具 + 素材下载**必须彻底脱离 3 秒串行锁，实现**真并发与毫秒级响应**；
2. **B 类工具**的小V猫物理上限是**单机每 3 秒 1 次**，优化的核心不是盲目多发并发请求，而是：
   - **砍掉一切冗余/重复/僵尸调用**（把单次互动加载从 7~10 次压到 1~2 次）；
   - **严格按优先级抢占 3 秒配额**（发评论/发私信永远优先于后台心跳、校准与发布）；
   - **读走快照秒开 + 后台增量同步**，把用户打开页面的体感延迟降到 `<100ms`。

---

## 3. 目标架构设计

```mermaid
flowchart LR
    Web["Web 前端（运营各页面）"] --> API["FastAPI /api/ops/*"]
    API --> Cache["服务端快照缓存 + Single-Flight 去重"]
    Cache -->|"快照命中（<50ms）"| Web

    Cache -->|"缓存穿透 / 写操作"| Router["命令分类与优先级路由"]
    Router --> L1["Lane 1: instant_read\n（A 类工具 · 并发 4 · 无 3s 锁）"]
    Router --> L2["Lane 2: throttled\n（B 类高优交互 > 发布提交 > 后台同步）"]
    Router --> L3["Lane 3: heavy_publish\n（先独立下载素材，不占 B 类锁）"]

    L1 -->|"并发长轮询 ?lanes=instant_read"| W1["Agent A 类并发池（4 线程）"]
    L2 -->|"高优长轮询 ?lanes=throttled"| W2["Agent B 类有序通道（1 线程）"]
    L3 -->|"重任务长轮询 ?lanes=heavy_publish"| W3["Agent 下载线程（1 线程）"]
    W3 -->|"素材落盘后提交"| Gate["Agent B 类本地提交闸门（高优优先）"]
    W2 --> Gate

    W1 --> Pool["复用 httpx.Client + 常驻 Mcp-Session-Id"]
    Gate --> Pool
    Pool --> Vcat["本机小V猫 127.0.0.1:3199/mcp"]
```

### 3.1 模块一：服务端命令分道（Lane）、优先级与 TTL 生命周期

#### 1. `agent_commands` 表平滑扩展（`backend/app/db.py`）
在 `AgentCommand` 模型及 SQLite 启动增量迁移列清单中新增 4 列（零停机 `ALTER TABLE` 兼容旧库）：
- `lane: String`（默认 `'throttled'`）：枚举 `instant_read` | `throttled` | `heavy_publish`
- `priority: Integer`（默认 `50`，数值越小优先级越高）
- `expires_at: String | None`（UTC ISO 时间，空表示不过期，仅重发布/自升级类任务可不设短过期）
- `requires_rate_limit: Boolean`（默认 `True`，显式透传给 Agent）

#### 2. 精确的工具 → 通道与优先级映射表（`backend/app/operations/transport.py`）

| 优先级（`priority`） | `lane` | 典型工具 / 场景 | 默认 TTL（`expires_at`） | 说明 |
|---|---|---|---|---|
| **10** | `instant_read` | `vcat_list_accounts`、`vcat_list_posts`、`vcat_list_publish_tasks`、`vcat_list_drafts`、`vcat_get_publish_task_stat`、`vcat_get_post_stat`、`vcat_get_post_trend`、`vcat_get_post_sync`、`vcat_list_verify_results`、`vcat_list_punish_feeds`、`vcat_list_groups`、`vcat_list_tags`、`vcat_get_publish_options`、`internal_*` | `25s` | A 类秒返真并发，独立通道消费 |
| **15** | `throttled` | 用户主动互动写：`vcat_reply_comment`、`vcat_like_comment`、`vcat_set_top_comment`、`vcat_send_message`、`vcat_create_login_link`、`vcat_get_verify_links` | `45s` | **B 类最高优**，永远排在后台心跳/同步/发布之前 |
| **30** | `throttled` | 用户主动打开/手动刷新读：`vcat_get_session_messages`、`vcat_list_comments`（主动）、`vcat_list_message_sessions`（主动）、`vcat_draft_reply` | `25s` | 前台交互优先于后台任务 |
| **50** | `heavy_publish` | `vcat_create_publish_task`、`vcat_create_draft`、`vcat_publish_draft`、`vcat_start_post_sync`、`vcat_verify_account` | `None`（按媒体租约管理） | 单独通道下载素材，下载期间**零阻塞** A/B 通道 |
| **80** | `throttled` | 后台定时心跳：`vcat_list_message_sessions`（心跳）、`vcat_list_comments`（心跳）、`vcat_get_overview`、`vcat_get_account_stats`、`vcat_list_monitor_tasks` | `15s` | 仅当无高优任务时出队，超 15s 自动过期丢弃 |
| **90** | `throttled` | 历史发言方校准：`_schedule_dm_direction_calibration` 触发的 `vcat_get_session_messages` | `15s` | 最低优先级，严禁抢占前台配额 |

#### 3. 出队调度与僵尸指令自动清理（`backend/app/operations/agent_routes.py`、`transport.py`、`service.py`）
- **多通道出队接口（向后兼容）**：
  - `POST /internal/agents/poll?wait=25&lanes=instant_read`（可选 `lanes` 参数，逗号分隔；不传时默认全部通道，完全兼容旧版 v3.2.3 Agent）。
  - 排序规则：`ORDER BY priority ASC, created_at ASC`。
  - 出队前原子清理：`UPDATE agent_commands SET status='expired', finished_at=:now WHERE node_id=:nid AND status='queued' AND expires_at IS NOT NULL AND expires_at < :now`。
- **同步超时即刻撤单**：
  - `AgentRelayMcpTransport.execute()` 等满 `wait_timeout_sec` 返回 `TIMEOUT` 时，若该指令仍为 `status='queued'`（尚未被 Agent 领走）且不是 `heavy_publish`，**立即更新为 `status='expired'`**，不再留在队列里占坑。
- **修复两个隐蔽 Bug**：
  1. `service.py:9276` 的 `_has_idle_online_node_for_actor` 将 `AgentCommand.status.in_(("queued", "running"))` 修正为 `("queued", "leased")`；
  2. 节点列表统计与后台巡检增加 stale `leased` 回收：对于 `status='leased'` 且 `lease_until < now()` 超时未回执的指令，自动收口为 `unknown`（发布类走既有 `reconcile_attempt` 核销，非发布类直接释放计数），彻底防止 `执行中` 计数永久挂死。
- **RelayEventBus 按 `(node_id, lane)` 精准唤醒**：
  - 避免 A 类指令唤醒重发布通道或互相空转，减少无效 SQLite 查表。

---

### 3.2 模块二：`vcat_agent.py` 并发引擎与长会话连接池（升级至 `v3.3.0`）

#### 1. 常驻 `Mcp-Session-Id` + 线程安全 `httpx.Client` 连接池
- `VcatAgentRunner` 初始化一个复用的 `httpx.Client(limits=httpx.Limits(max_connections=16, max_keepalive_connections=8))`；
- **删除 `poll_once()` 执行工具前的强制 `self.probe_local_mcp()`**；
- 改为懒初始化 + 故障自愈：
  - 首次调用或心跳探测时建立 `Mcp-Session-Id`（加 `_session_lock` 防并发重复 `initialize`）；
  - 后续 `tools/call` 直接复用同一 `Mcp-Session-Id` 并发调用（实测 10 并发 `10/10` 稳定）；
  - 仅当响应返回 `HTTP 400/401/404`（会话失效/重启）或 `ConnectError` 时，持锁重新 `initialize` 一次并自动重试当前请求。

#### 2. 移除客户端重复的全局 `3.2s` 死睡，改用“三通道 Worker 架构”
实测已证实小V猫自身对 B 类工具严格每 3000ms 放行，对 A 类工具 0 限流，因此：
- **Worker 组 1：`instant_read` 并发池（默认 4 线程，可通过 `VCAT_FAST_WORKERS` 配置）**
  - 长轮询 `POST /internal/agents/poll?wait=25&lanes=instant_read`；
  - **0ms 限流延迟**，领到即打小V猫，并发完成账号/作品/任务/草稿查询。
- **Worker 组 2：`throttled` 交互通道（1 线程）**
  - 长轮询 `POST /internal/agents/poll?wait=25&lanes=throttled`；
  - 执行前先校验 `expires_at`（已过期直接回报 `EXPIRED`，不浪费小V猫 3 秒配额）；
  - 不再客户端硬睡 `3.2s`（交由小V猫服务端精确节拍排队，节省双倍等待与 0.2s 冗余），通过本地 `threading.Condition` 优先锁确保 B 类提交按高优顺序进入小V猫。
- **Worker 组 3：`heavy_publish` 重任务通道（1 线程）**
  - 长轮询 `POST /internal/agents/poll?wait=25&lanes=heavy_publish`；
  - **阶段 A（素材下载 `_resolve_media_for_mcp`）完全不持有 B 类提交锁**，期间 Worker 1（A 类）与 Worker 2（查/发评论私信）100% 正常并发运行；
  - **阶段 B（调小V猫 MCP 提交）**获取本地 B 类提交锁（让位于正在等待的 `priority <= 20` 交互写请求），提交完毕立刻释放。
- **单条指令超时适配**：
  - 保留 `LONG_RUNNING_MCP_TOOLS` 的 `300s` 超时与 20s 续租心跳；普通 B 类超时保持 `30s`；A 类超时收紧至 `15s`。

---

### 3.3 模块三：服务端 B 类配额保护——按需视图缓存、变化驱动增量刷新与 Single-Flight

针对小V猫 B 类 **单机每 3 秒 1 次** 的物理上限，且必须保证**系统开销不随业务账号数、历史发布视频数线性膨胀**，服务端采用 **「按用户当前视野（View-Scoped）缓存 + 变化驱动（Change-Driven）增量刷新 + 详情懒加载（Lazy On-Demand）」** 策略，严禁后台盲目全量定时扫表：

#### 1. 架构红线：彻底解耦「账号数 / 视频数」与后台开销
- **列表查询按聚合分页而非按视频遍历**：小V猫 `vcat_list_comments` 与 `vcat_list_message_sessions` 本身支持单次分页查询最近一页（`page=1, pageSize=50`），调用次数固定为 **O(1)**，不随已发视频数量增长；
- **严禁后台逐账号 / 逐作品 / 逐会话遍历拉取**：所有详情级数据（单条私信聊天记录 `vcat_get_session_messages`、原帖详情补齐）全部采用**点到才查（Lazy On-Demand）**；
- **彻底取消后台批量扫 25 条历史私信的发言方校准**：
  - 旧 `_schedule_dm_direction_calibration` 每次进入页面后台连发最多 25 条 `vcat_get_session_messages(refresh=True)`，会话一多直接打爆队列；
  - 改为**仅校准有未读消息的会话（单批上限 3 条、`priority=90`、`expires_at=15s`，有高优任务立即让路）**；其余已读历史会话**零后台请求**，仅在用户实际点开聊天弹窗时顺带校准并永久写入方向缓存。

#### 2. 砍掉「评论与私信」的无效请求放大（`backend/app/operations/service.py`、`OpsInteractions.tsx`）
1. **去掉首次加载与心跳多余的 `GET /api/ops/comments/summary` 独立 MCP 调用**：
   - `list_comments` 返回体已完整包含 `summary_counts: {total, unreplied, replied}`，前端直接消费该聚合值（省掉 1 个 3 秒配额）。
2. **修正 `_query_vcat_interaction_list` 的盲目重试逻辑**：
   - 仅当 MCP **明确返回错误**（`not res.ok`，如失效 UID 污染整批查询）时才降级重试；
   - 当 MCP 返回 **`res.ok == True` 且正常空列表 `[]`** 时立即返回，不再循环降级重打 3~6 轮；`list_message_sessions` 正常返回空列表时不再额外兜底打 `vcat_get_unread_messages`。
3. **单账号聚焦过滤**：
   - 当用户在页面筛选了具体某个业务账号时，刷新与心跳仅传该账号 `uid`，绝不连带拉取其他未查看的账号。

#### 3. 按视图缓存（View-Scoped Cache）+ 变化驱动增量刷新
复用现有 `Record` 表按用户已查看的视图键 `(owner_id, node_id, kind, account_id_or_all, period_days)` 缓存结果（仅缓存用户真实打开过的视图，不主动预热未看视图；LRU 保留最近 20 个视图防止膨胀）：

1. **三段式视图新鲜度策略（读已看内容秒开，不盲目重拉）**：
   - **极新鲜期（`≤ 30s`）**：直接 `<50ms` 返回视图缓存，**0 次 MCP 调用**，不触发后台刷新（反复切页/切 Tab 零开销）；
   - **已缓存复用期（`30s ~ 10min`）**：立即 `<50ms` 返回缓存渲染页面并标注「同步于 HH:mm:ss」，**默认不强制全量重拉**；用户需要最新数据时随时点击 **「刷新互动」**（`mode=live`，`priority=30`）立即实时拉取当前视图并刷新缓存；
   - **超期（`> 10min`）或首次查看（无缓存）**：
     - 首次查看直接走 `mode=live` 实时拉取并写入视图缓存；
     - 超过 10 分钟但仍有历史缓存时，先 `<50ms` 展示旧缓存并挂顶部轻量「正在更新…」状态，同时单飞（Single-Flight）拉取一次最新数据回写（失败时保留旧缓存不白屏）。
2. **私信心跳改为「两段式变化探测」（无变化不拉完整列表）**：
   - 页面停留时的私信心跳（及 `notifications.py:626` 顶部未读红点巡检）不再每次直接重拉 30 天全量会话列表；
   - 改为先调 1 次极轻的 `vcat_get_unread_messages`（获取当前未读会话摘要，耗时固定且与历史视频/会话总数无关），对比上次缓存的未读签名（`sessionId + unreadCount`）：
     - **未读签名无变化** → 直接跳过 `vcat_list_message_sessions`，0 额外开销；
     - **检测到新未读或未读数变动** → 仅拉取近 7 天最新一页 `vcat_list_message_sessions(page=1, pageSize=50)` 并按 `sessionId` **增量合并**到已缓存的视图列表中。
3. **评论心跳改为「可见即增量，离页即停」（不随 30/90 天历史周期放大）**：
   - 仅当浏览器标签页可见、用户正停留在「评论与私信」页、且节点空闲时才触发；切走页面或切后台立即暂停，**绝不在后台空转刷评论**；
   - 即使当前选了「近 30 天 / 近 90 天」，定时心跳只拉取**近 3 天最新一页**，按 `commentId` 增量合并到当前视图缓存；只有用户首次切换长周期或主动点击「刷新互动」时才拉取完整选中周期。
4. **写穿透局部更新（Write-Through）**：
   - 用户点击「回复评论」「点赞」「置顶」「发送私信」（`priority=15` 最高优插队）成功后，服务端原地更新对应视图缓存中的该条评论/会话状态（如 `replied=True`、`lastSelfSend=True`、`unreadCount=0`），界面即刻更新，**无需写后再全量重拉列表**。

#### 4. Single-Flight 在途请求合并（`backend/app/operations/service.py`）
- 在 `VcatOperationsService` 内新增 `_inflight_reads: dict[str, tuple[threading.Event, Any]]`，键为 `(node_id, tool_name, canonical_args_json)`；
- 多标签页或心跳并发触发同一查询时，后到达请求直接复用在途请求结果，**绝不重复写入 `agent_commands`**。

---

### 3.4 模块四：队列可观测性与运维排查能力

解决“右上角显示 `执行中 N` 但不知道在跑什么”的盲区：

1. **新增指令明细只读接口**（`backend/app/operations/routes.py`、`service.py`）：
   - `GET /api/ops/nodes/{node_id}/commands?limit=20`（严格校验 `_can_access_node` 权限）
   - 返回当前节点 `active`（`queued` / `leased`）和 `recent`（最近终态）指令清单，字段含：`action_id`、`tool_name`（附中文业务名映射，如 `vcat_list_comments` → `拉取评论列表`）、`lane`、`priority`、`status`、`created_at`、`expires_at`、`duration_ms`、`error_message`（已脱敏，绝不回传敏感参数）。
2. **新增安全清理积压队列接口**：
   - `POST /api/ops/nodes/{node_id}/commands/purge-stale`（仅节点所有者/管理员可调）
   - 一键过期清理该节点所有非 `heavy_publish` 的积压 `queued` 指令及已超租约的僵尸 `leased` 记录。
3. **前端交互增强**（`frontend/src/App.tsx`、`frontend/src/components/ExecutorNodesPanel.tsx`）：
   - 右上角状态胶囊拆清展示或悬停提示，点开弹窗内可直接点击「查看队列明细」展开当前排队/执行中的具体任务名称、通道与等待时长，以及「清理过期积压」按钮。

---

## 4. 完整交付实施计划与文件改动清单（阶段一 + 阶段二一次性完整落地）

已确认本次按 **阶段一（P0）+ 阶段二（P1）完整交付**，按先后顺序一次性实施并逐项验证闭环：

### 第一部分：核心调度、并发引擎与防积压（P0）
目标：A 类秒返真并发、彻底消灭 `执行中 42` 僵尸堆积、冷打开评论私信从 `20~30s` 降到 `≤6s`。

| 文件 | 改动内容 |
|---|---|
| `backend/app/db.py` | `AgentCommand` 增加 `lane`、`priority`、`expires_at`、`requires_rate_limit` 及启动自动 `ALTER TABLE` 迁移 |
| `backend/app/operations/transport.py` | 定义 `INSTANT_READ_TOOLS` / `HEAVY_PUBLISH_TOOLS` / `INTERACTIVE_WRITE_TOOLS` 分类、`VcatActionCommand` 增加 `lane`/`priority`/`ttl_sec`、`RelayEventBus` 支持按 `(node_id, lane)` 唤醒、同步超时自动将 `queued` 标为 `expired` |
| `backend/app/operations/agent_routes.py` | `/internal/agents/poll` 支持 `?lanes=...` 过滤、按 `(priority ASC, created_at ASC)` 出队、出队前清理过期 `queued` 指令；兼容旧版 Agent 不传 `lanes` |
| `backend/app/operations/service.py` | ① 修复 `_has_idle_online_node_for_actor` 中 `"running"` → `"leased"` Bug；② 修正 `_query_vcat_interaction_list` 正常空列表不再降级重试；③ 改造 `_schedule_dm_direction_calibration` 为仅校准未读前 3 条 + 其余历史会话懒校准；④ 节点统计过滤并回收 stale `leased` 指令；⑤ 为全部 `_execute_mcp` 调用标注准确 `priority` 与 `ttl_sec` |
| `executor/vcat_agent.py` + `backend/app/operations/agent_installer.py` | 升级至 `v3.3.0`：① 复用 `httpx.Client` 连接池 + 长驻 `Mcp-Session-Id`（取消每次调用前 `probe_local_mcp()`）；② 移除无差别 `3.2s` 死睡；③ 拆分为 `instant_read`（4 并发）+ `throttled`（1 线程）+ `heavy_publish`（下载与提交解耦，B 类提交支持高优交互写插队）三通道；④ 执行前检查 `expires_at` |

### 第二部分：按需视图缓存、变化驱动增量刷新与队列可观测性（P1）
目标：已看视图 `<100ms` 秒开、彻底消除随账号/视频数膨胀的后台定时扫表、多标签页零重复打 MCP、页面可直查实时队列明细。

| 文件 | 改动内容 |
|---|---|
| `backend/app/operations/service.py` | ① 实现 `Single-Flight` 在途读请求合并；② 实现按视图键 `(owner_id, node_id, kind, account_id, period_days)` 的 LRU 视图缓存（三段式新鲜度 `≤30s` / `30s~10min` / `>10min`）与写穿透原地更新；③ 私信心跳改为「未读签名探测 → 有变化才增量拉取近 7 天最新页并合并」；④ 评论心跳改为「近 3 天增量窗口合并」 |
| `backend/app/operations/routes.py` | `GET /api/ops/comments`、`GET /api/ops/messages/sessions` 支持 `mode=cache_first|live|incremental`；新增 `GET /api/ops/nodes/{node_id}/commands` 与 `POST /api/ops/nodes/{node_id}/commands/purge-stale` |
| `frontend/src/pages/ops/OpsInteractions.tsx` | ① 首次加载走 `cache_first` 秒开并移除独立的 `/ops/comments/summary` 冗余请求；② 点击「刷新互动」传 `mode=live`；③ 心跳请求传 `mode=incremental`（仅页内可见时运行，切页即停）；④ 展示视图缓存同步时间与轻量更新态 |
| `frontend/src/App.tsx` + `frontend/src/components/ExecutorNodesPanel.tsx` | 节点状态弹窗与执行器设置页新增「队列明细」展开视图与「清理积压」按钮 |

### 远期可选演进（不在本次交付范围）
- 若未来单机并发或在线节点数进一步增长（例如 50+ 节点并发高频轮询导致 SQLite 写锁竞争），再将 `/internal/agents/poll` 升级为 **WebSocket 双向长连接**（读/轻写走内存 RPC，仅 `heavy_publish` 落盘 `agent_commands`）。

---

## 5. 风险控制与兼容性保障

1. **旧版客户端平滑过渡**：
   - 未升级到 `v3.3.0` 的老 Agent（`v3.2.3`）继续调用不带 `lanes` 的 `/internal/agents/poll`，服务端仍按 `priority ASC, created_at ASC` 优先下发高优交互指令并正常清理过期僵尸指令，**不会断连或报错**；随后可通过现有「一键热升级」平滑升至 `v3.3.0`。
2. **绝不触碰小V猫风控底线**：
   - 所有 B 类写操作仍保持本地单通道串行进入小V猫，严格服从小V猫 3 秒节拍；
   - 仅对实测确认 0 限流的 A 类工具与素材下载做并发，且 Agent 支持通过环境变量 `VCAT_FAST_WORKERS` 随时动态调低并发度（降级回 `1`）。
3. **发布任务幂等性零回归**：
   - `heavy_publish` 指令不设短 TTL 强制过期，继续完整保留 `action_id` 本地回执去重（`receipts.json`）、SHA-256 校验、20s 租约续期与 `reconcile_attempt` 终态核销。

---

## 6. 验收与测试计划（逐项改动强验证 + 真实页面操作门禁）

**核心验收原则**：每一项代码改动都必须具备明确的验证闭环，特别是**所有涉及前端页面与交互的功能，必须在本地完整联调环境中通过真实浏览器逐项点击操作验证**（启动本地后端 + 本地前端 + 本机真实 `vcat_agent v3.3.0` 连接本机真实小V猫 `127.0.0.1:3199/mcp`），留存界面截图、浏览器 Network 响应数据与耗时证据；未完成真实页面操作验证的改动不得视为完成。

### 6.1 逐项改动 ↔ 验证映射表（1:1 全覆盖）

| 改动编号 | 改动内容 | 自动化单测验证 | 本机真实 MCP / 页面实操验证 | 通过标准 |
|---|---|---|---|---|
| V1 | `agent_commands` 新增 `lane`/`priority`/`expires_at`/`requires_rate_limit` 与旧库自动迁移 | 新建旧版表结构 SQLite 跑迁移单测，校验 4 列自动补齐且历史数据无损 | 启动本地后端连接现有本地库，核验启动日志无 SQL 报错、表结构完整 | 零报错启动、历史数据完整保留 |
| V2 | `/internal/agents/poll` 分道出队、按 `(priority ASC, created_at ASC)` 排序与旧版 Agent 兼容 | 单测同时入队 `instant_read`、`throttled(15)`、`throttled(80)`、`heavy_publish`，验证分道与无 `lanes` 兼容出队 | 本机 `vcat_agent v3.3.0` 接入后检查日志与 Network，确认三通道长轮询并发在线 | A/B/重任务按通道严格隔离，高优插队生效 |
| V3 | TTL 过期自动清理、同步超时立即撤单、stale `leased` 回收与 `_has_idle_online_node_for_actor` 修复 | 单测模拟 20s 超时与租约过期，断言 `queued` 变 `expired`、`leased` 回收、节点计数归零 | 挂机运行「评论与私信」心跳 5~10 分钟，并人为制造一次短超时场景，在页面顶部状态栏与队列明细中核查 | 超时后队列不残留僵尸记录，右上角 `执行中` 计数自动归零 |
| V4 | `vcat_agent.py` 复用 `httpx.Client` + 长驻 `Mcp-Session-Id`（取消每次 `probe_local_mcp()`）与移除客户端 `3.2s` 死睡 | Mock 3199 断言连续调用仅握手 1 次、遇 `400` 自动重握手恢复 | 连接真实 `127.0.0.1:3199`，检查 Agent 日志确认不再逐条重握手，实测 A 类连续/并发调用耗时 | A 类单次 `< 50ms`，8 并发 `< 200ms`，会话自动恢复正常 |
| V5 | `heavy_publish` 素材下载与 MCP 提交解耦 | Mock 慢速视频下载（5s），并发派发 `instant_read` 与 `throttled(15)`，断言下载期间两者均毫秒/即时响应 | 触发重资产下载/草稿提交任务的同时，在真实浏览器连续操作「账号与授权」「作品与数据」「评论与私信」 | 下载期间所有页面操作流畅、零阻塞 |
| V6 | 砍掉空结果降级放大、移除冗余 `/ops/comments/summary`、历史方向校准改为仅未读前 3 条 + 其余懒校准 | Mock `vcat_list_comments` 返回 `[]`，断言仅发 1 次 MCP；验证已读历史会话 0 后台校准请求、未读校准单批 ≤ 3 条且 `priority=90` | 打开「评论与私信」抓浏览器 Network 与 Agent 日志，核对单次冷拉取实际触发的 MCP 工具种类与次数 | 首次打开不发 `/ops/comments/summary`，空结果不触发多轮降级重试，已读会话无后台刷屏，冷拉取 `≤ 6s` |
| V7 | 按视图缓存（View-Scoped LRU）、Single-Flight 合并、变化驱动私信心跳（无变化跳过列表拉取）与近 3 天评论增量合并 | 并发 5 个相同读请求仅写 1 条 `AgentCommand`；30s 内命中缓存 0 次 MCP；未读签名不变时心跳跳过 `list_message_sessions`；写操作原地更新缓存 | 在真实浏览器打开「评论与私信」→ 切页再切回（验 30s 内 0 次 MCP 秒开）→ 切换账号/周期视图 → 点击「刷新互动」（验 `mode=live`）→ 观察心跳未读无变化时不触发全量会话拉取 | 已看视图切回 `< 100ms` 且 0 次 MCP；点击「刷新互动」强制刷新；心跳无新未读时不重拉全量列表 |
| V8 | 队列明细接口 `GET /api/ops/nodes/{id}/commands`、清理积压接口 `POST .../purge-stale` 与前端弹窗 | 单测权限隔离（越权 403）、敏感字段脱敏、清理积压不误删 `heavy_publish` | 在真实浏览器点开右上角节点状态弹窗与「执行器设置」，查看任务明细列表并点击「清理积压」 | 准确展示中文任务名/通道/状态/耗时；清理后积压清零且前端无报错 |

### 6.2 全量前端页面真实浏览器操作验收清单（Mandatory Live UI）

所有页面均在真实浏览器中以登录态逐项点击操作，检查控制台零 `console.error` / 零未捕获接口 5xx，并留存关键步骤截图：

1. **顶部全局状态胶囊与队列明细弹窗（`App.tsx`）**
   - 点击右上角「本机在线」状态胶囊，核验节点名称、在线态、`Agent v3.3.0` 版本与实时队列计数；
   - 点击「查看队列明细」，核验能清晰看到正在执行/排队及最近完成的任务名称、通道（秒返读 / 交互桶 / 重发布）、状态与耗时；
   - 在制造测试积压后点击「清理过期积压」，核验弹窗提示与刷新后计数归零。
2. **运营 → 评论与私信（`#ops-interactions`）**
   - **首次进入（冷拉取）**：核验无 20s 超时报错、Network 中不再发起独立 `/api/ops/comments/summary`、冷拉取耗时 `≤ 6s`；
   - **切页返回（快照秒开）**：切到「作品与数据」再切回「评论与私信」，核验 `< 100ms` 立即展示快照内容及「同步于 HH:mm:ss」提示，无整页卡死转圈；
   - **手动强制刷新**：点击「刷新互动」按钮，核验发出 `mode=live` 请求并刷新数据与时间戳；
   - **筛选与心跳交互**：逐一操作「获取周期」「选择互动账号」「全部 / 待回复 / 已回复」「全部会话 / 仅看未读」以及评论心跳、私信心跳下拉切换（含关闭与恢复），核验 UI 状态与本地存储生效、无多余报错；
   - **私信会话弹窗**：若存在会话记录，点开会话弹窗核验聊天记录加载与关闭；
   - **互动写操作交互验证（回复评论 / 点赞 / 置顶 / 发送私信）**：
     - 只读模式下核验界面正确提示只读态、无误外发；
     - 开启受控互动写开关后，**不向外部真实用户发送垃圾消息**：若提供测试账号/测试帖子则真实执行一次完整闭环操作并核验界面即时更新与 `priority=15` 优先执行；若无安全外发测试靶标，则在本地测试联调环境通过受控测试桩真实点击页面按钮走完完整前端→后端→Agent→快照更新链路，并在验收报告中明确注明。
3. **运营 → 账号与授权（`#ops-accounts`）**
   - 点击「同步业务账号」，核验走 `instant_read` 秒级完成（`< 200ms`）、账号列表正常刷新、节点卡片正确显示 `排队 X · 执行中 Y`。
4. **运营 → 作品与数据（`#ops-posts`）、发布任务（`#ops-tasks`）、发布日历（`#ops-calendar`）**
   - 逐页切换并操作筛选/刷新按钮，核验涉及 A 类 MCP 查询均秒级返回、页面无卡顿与报错；
   - 核验在重资产下载/草稿发布任务进行期间，上述页面切换与查询均可正常并发完成。
5. **设置 → 执行器设置（`ExecutorNodesPanel`）**
   - 进入执行器设置页，核验节点状态、版本显示、队列拆分数（排队 / 执行中）、队列明细查看与清理积压按钮全部交互正常。
6. **并发隔离与防堆积专项实操**
   - 在页面连续停留并开启心跳，同时执行多页面切换与手动刷新，观察右上角状态胶囊计数在任务结束后稳定回到 `0`，无队列堆积复现。

---

## 7. 决策确认状态

1. **交付范围（已确认）**：按 **阶段一（P0）+ 阶段二（P1）完整交付**，一次性落地全部后端调度、Agent `v3.3.0` 并发引擎、按需视图缓存、队列明细界面以及逐项真机与真实浏览器页面操作验收。
2. **B 类发消息优先级（已确认）**：允许「回复评论 / 发送私信」等交互写操作（`priority=15`）插队到排队中的定时/批量发布之前立即执行。
3. **按需视图缓存与变化驱动刷新策略（请最终确认）**：
   - 仅缓存用户实际看过的视图（`≤30s` 零请求直出、`30s~10min` 秒开复用缓存 + 手动点击「刷新互动」随时强制拉最新、`>10min` 先显旧缓存再轻量更新）；
   - 私信心跳改两段式变化探测（未读无变化不拉全量列表）、评论心跳仅页内可见时拉近 3 天增量合并、彻底取消 25 条历史会话后台扫描（仅未读前 3 条 + 点开弹窗懒校准），确保开销不随账号数与视频数膨胀。
   - 请确认上述机制是否满足预期，通过后立即进入完整实施与逐项真机/页面实操验收。
