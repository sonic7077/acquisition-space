# 视频直传 Agent 模式与多节点热备架构设计

> 本文档面向 `acquisition-space`（获客空间）现有媒体上传与渠道推广器（小V猫）发布链路，设计可配置的「默认服务器模式 + Agent 直传模式」双轨架构，覆盖**按类型/大小分流路由、长期 HTTPS 局域网直传兼容、零特权纯用户态 Agent 部署与 Agent ↔ Agent 直连多节点热备（服务器零视频带宽压力）、极速网络指纹选路缓存、以及下游发布/推草稿箱优先本地副本执行与本地路径直传**的端到端方案。
>
> **术语与去品牌化说明**：本文档作为内部技术设计稿，在涉及底层驱动与现状对照处保留「小V猫 / `vcat`」表述；所有面向用户的 Web 页面文案、错误提示与 Agent 状态页，继续严格遵守项目既有规范，统一使用中立术语「渠道推广器 / 执行节点（Agent）」。

---

## 1. 背景、现状痛点与双模式定位

### 1.1 现状链路与痛点

结合当前代码实现（`backend/app/main.py`、`backend/app/operations/service.py`、`backend/app/operations/transport.py`、`backend/app/operations/agent_routes.py`、`executor/vcat_agent.py`、`frontend/src/pages/Assets.tsx`），当前媒体流转路径为服务器中心中转模式：

1. **上传阶段**：浏览器通过 `POST /api/assets` 将视频/封面完整上传至获客空间服务器内存（当前上限 100 MB），落盘至服务器 `.data/assets/<asset_id>`，并写入 `Record(kind="assets")`。
2. **发布 / 推草稿箱阶段**：`VcatOperationsService.execute_attempt` 构造带占位符 `"videoPath": "$ASSET:<asset_id>"` 的指令与 `MediaRef`；`AgentRelayMcpTransport` 下发给目标账号所在的 `vcat_agent.py`。
3. **Agent 拉取阶段**：`vcat_agent.py._stage_media()` 从服务端下载 URL `GET /internal/agents/assets/{asset_id}?action_id=...` 将视频再次拉取到小V猫所在机器的 `~/.acquisition-vcat-agent/media_cache/`，校验 SHA-256 后替换占位符为本机路径，再传给 `http://127.0.0.1:3199/mcp` 执行 `vcat_create_draft` 或 `vcat_create_publish_task`。

**核心痛点**：
- **双倍传输与服务器带宽压力**：大视频必须先传上服务器，发布时再由小V猫机器从服务器下载下来；当上传者与小V猫同在局域网时白白绕行服务器两趟，多节点分发更会成倍放大服务器带宽开销。
- **服务器磁盘与内存压力**：服务器需长期存储大体积视频文件，且现有接口一次性 `read(100MB)` 进内存，难以支撑更大码率视频。
- **发布启动延迟**：发布或到点自动发布时，还要等待目标 Agent 临时从服务器把视频完整下载完，才真正开始向平台上传。

### 1.2 双模式定位与核心对比

系统保留当前模式作为**默认模式（`server`）**，新增可配置的 **Agent 直传模式（`agent`）**，并在 Agent 模式下支持**按文件类型（图片走服务器、视频走 Agent）与按文件大小阈值（大于阈值走 Agent、小文件走服务器）灵活分流**；新老资产按各自固化的 `storage_mode` 无缝共存：

| 对比维度 | 默认模式（`server`，现状默认） | Agent 模式（`agent`，本次新增） |
|---|---|---|
| **上传目标与分流** | 所有视频与封面均上传至服务器 `.data/assets/` | 支持配置分流规则：默认**图片走服务器、视频走 Agent 直传**，亦支持**按大小阈值（如 > 20 MB 走 Agent）**动态判定 |
| **服务器视频流量与存储** | 服务器持久化保存完整文件并承担上下行流量 | **视频大文件全程不落服务器盘、不经服务器中转**，服务器仅承担控制面（KB 级信令与台账）及小体积图片/小文件 |
| **HTTPS 与选址速度** | 走同源 `/api/assets` | **Phase 1 原生兼容长期 HTTPS 访问**；采用 **Agent 静态预画像 + 用户网络指纹极速识别与缓存**，常规上传 < 100 ms 秒开直传，局域网优先、同层最快 |
| **多机热备** | 单份存在服务器，各 Agent 临时缓存（7 天淘汰） | 可配热备副本数 `K`（1..10），**纯用户态 Agent ↔ Agent 直连互传（Push/Pull 双向自适应）**，零额外第三方组网依赖、零管理员权限要求 |
| **发布 / 推草稿箱与媒体操作** | Agent 按**服务端下载 URL** 拉取后再转本机路径 | **数据本地性优先**：① 媒体预处理/核对等操作直接路由到本地已存副本的 Agent 执行；② 发布/推草稿箱在可执行节点中优先选择本地已存副本的 Agent，**直接下发该机本机绝对路径**（0 传输）；未命中时由该节点向热备 Agent 直连补拉 |
| **文件大小能力** | 受服务器带宽与单次读入限制（100 MB） | Agent 流式写盘 + 分片续传，可放宽上限（默认 500 MB 可配置） |

### 1.3 局域网多小V猫部署形态与存储演进策略

#### 决策一：局域网内多个小V猫，配 1 个 Agent 还是每台配 1 个 Agent？

**定稿结论：采用「1 台小V猫运行实例 = 1 个本机伴生 Agent（1:1 部署）」。**

1. **小V猫 MCP 仅绑定回环地址 `127.0.0.1:3199/mcp`**：跨机共享单个 Agent 需要额外在每台小V猫机上维护端口转发并暴露高权限 `VCAT_MCP_TOKEN`，得不偿失。
2. **本机只读探测与防切号依赖同机磁盘**：`vcat_agent.py` 只读 `~/.vcat/local.config` 与 `vcat.db` 识别当前渠道推广器账号（`PromoterAccount`）并拦截切号串号，必须与小V猫同机运行。
3. **本机路径校验与故障隔离**：Agent 进程极轻量（约 25 MB 内存、已有各 OS 一键安装守护），1:1 伴生可消除单点故障，每台小V猫各自独立 3.2 秒写限流与本机路径核验。

> 若同物理机通过虚拟机/容器/独立端口运行多个小V猫，各实例同样按独立 `VCAT_STATE_DIR` 1:1 配对 Agent。

#### 决策二：视频保存在各 Agent 独立本地盘，还是局域网共享目录（NAS / SMB）？

鉴于当前无法假定用户局域网内是否部署了 NAS 或文件共享服务器，且共享盘涉及 Windows 后台计划任务盘符不可见、SMB 闪断、多机挂载探活与单 Leader GC 等额外运维复杂度，采用 **“Phase 1–2 专注独立本地盘 + 数据模型零成本预留共享存储池扩展位”** 的务实架构：

- **一期与二期默认形态（零外部基础设施依赖）**：每台 Agent 将直传视频保存在各自本地持久化目录（`managed_assets/`），无需用户配置 NAS/共享权限，小V猫读取纯本地 SSD 最稳定，且多机之间通过 `K` 份热备天然防单机宕机。
- **低成本预留扩展空间（不引发后续重构）**：数据库与协议层在 Phase 1 直接使用 `storage_pool_id`（独立本地盘自动默认为 `local:<node_id>`）与 `relative_path`（配合节点 `mount_root` 拼接绝对路径），与按 `node_id` 建模代码量几乎一致；待未来明确客户现场有局域网共享 NAS 需求时，仅需在 Phase 3 增量启用共享池配置（`VCAT_SHARED_POOL_ID`、挂载探活与按池 Leader GC），**无需改表或重构核心发布链路**。

---

## 2. 总体架构：控制面与数据面彻底分离

在 Agent 模式下，获客空间服务端严格收敛为**纯控制面（Control Plane）**，仅负责权限与稿件校验、按类型/大小分流判定、静态拓扑档案维护、网络指纹匹配、短时效 HMAC 票据签发、副本台账记录与执行调度；所有大体积视频数据流量全部在 **浏览器 ↔ Agent** 与 **Agent ↔ Agent** 之间直连闭环。

```mermaid
flowchart TB
    subgraph Client["提交者浏览器 (HTTPS / HTTP Web 前端)"]
        UI["拍摄上传页 Assets.tsx"]
        FINGER["网络环境指纹 & 本地路由缓存\n(按网络指纹分桶, 切网自动失效)"]
        UP["流式 / 分片直传客户端\n(支持 HTTPS 节点域名直连 / 本机 127.0.0.1 跳板)"]
    end

    subgraph Control["获客空间服务端 (控制面 + 图片/小文件存储)"]
        PLAN["POST /api/assets/upload-plan\n分流判定 (server vs agent) + 指纹查表 + 签发票据"]
        SRV_UP["POST /api/assets\n(默认模式 / 封面图片 / 小于阈值文件)"]
        COMMIT["POST /api/assets/commit\n验证 Agent 签名回执 + 写副本台账 + 派发热备"]
        TOPO["静态拓扑与互联档案\n(Agent 启动/网卡变更/低频巡检更新)"]
        OPS["VcatOperationsService\n优先调度本地已有副本的 Agent\n直接下发本机绝对路径"]
        DB[("SQLite DB\nexecutor_nodes / node_link_metrics\nnetwork_route_cache / asset_replicas\nasset_replication_jobs")]
    end

    subgraph Agents["多台小V猫执行机 (1:1 纯用户态 Agent · 独立本地盘)"]
        A1["Agent-A (同局域网 · 主节点 :18900)\nmanaged_assets/ + 本机小V猫 A :3199"]
        A2["Agent-B (同局域网热备节点 :18900)\nmanaged_assets/ + 本机小V猫 B :3199"]
        A3["Agent-C (跨网热备节点 :18900)\nmanaged_assets/ + 本机小V猫 C :3199"]
    end

    UI -->|"1. 申请上传计划 (携带类型/大小/本地网络信号)"| PLAN
    TOPO --> DB
    PLAN --> DB
    PLAN -->|"2a. 图片/小文件 -> resolved_mode=server"| SRV_UP
    PLAN -->|"2b. 大视频 -> resolved_mode=agent + 推荐序列 + 票据"| FINGER
    FINGER -->|"3. 快路径仅 1 次轻量 ping (~30-100ms)"| A1
    UP -->|"4. 满速直传视频 (流式落盘 + SHA-256)"| A1
    A1 -->|"5. 返回 Agent 签名回执"| UP
    UP -->|"6. 提交回执 + 回写本次真实上传速度"| COMMIT
    COMMIT --> DB

    COMMIT -->|"7a. 查 node_link_metrics 下发直连热备指令"| A1
    A1 -->|"7b. 局域网直连 Push / Pull"| A2
    A1 -.->|"7c. 单边可达 Push/Pull (Phase 3 可选用户态 P2P 打洞)"| A3

    OPS -->|"8. 发布/推草稿: 优先路由到本地有副本的 Agent\n直接传本机绝对路径给小V猫 MCP"| A1
```

### 2.1 端到端时序（分流判定 + 极速选路 + 直传 + Agent 间热备 + 本地优先发布）

```mermaid
sequenceDiagram
    autonumber
    participant Browser as 提交者浏览器 (HTTPS)
    participant Server as 获客空间服务端 (控制面)
    participant AgentA as Agent-A (同局域网最快)
    participant AgentB as Agent-B (热备节点)
    participant Vcat as 本机小V猫 :3199

    Note over Server,AgentB: 后台低频预建档 (启动/网卡变更/每6h): 固化各 Agent 静态网络位置与 A<->B 直连方向表
    Browser->>Server: POST /api/assets/upload-plan (draft_id, filename, type, size, local_node_id, net_sig)
    Note over Server: 1) 按类型/大小阈值判定 resolved_mode (图片或小文件直接走 server)\n2) 若为 agent: 用 client_ip + 预存 Agent 档案 + 历史路由表 O(1) 生成首选序列
    Server-->>Browser: resolved_mode=agent + asset_id + 推荐序列 [Agent-A, Agent-B] + net_fingerprint + tickets

    alt 快路径命中 (同网络指纹缓存或服务端群体默认命中)
        Browser->>AgentA: 单次轻量 GET /agent-media/ping (超时 300ms)
        AgentA-->>Browser: 200 OK (在线 · 磁盘空间充足 · 并发空闲)
        Note over Browser: 耗时 < 50ms 直接开传, 跳过带宽测速包
    else 冷启动 / 切网失效 / 首选 ping 失败 (慢路径兜底)
        Browser->>AgentA: 并行 ping + (同层多机无历史速率时) 256KB 测速
        Browser->>AgentB: 并行 ping + 测速
    end

    Browser->>AgentA: POST /agent-media/upload (HTTPS 节点域名直传或经 127.0.0.1 跳板)
    Note over AgentA: 校验票据/魔数/大小, 流式原子落盘 managed_assets/<id>_<sha12>.mp4
    AgentA-->>Browser: commit_receipt (storage_pool_id, relative_path, sha256, bytes, agent_hmac_sig)

    Browser->>Server: POST /api/assets/commit (asset_id, commit_receipt, observed_mbps, net_fingerprint)
    Note over Server: 验签落库 Record + AssetReplica(Agent-A=ready)\n回写网络指纹路由缓存\n查 node_link_metrics 决定 A->B 走 Push 还是 B<-A 走 Pull
    Server-->>Browser: 200 OK (主节点已就绪 1/2, Agent 间热备同步中)

    par 后台异步热备 (纯用户态 Agent <-> Agent 直连, 服务器 0 视频流量)
        alt 拓扑判定 A 可直达 B (LAN / B 有可达入口) -> Push
            Server->>AgentA: 下发 internal_push_replica (target=Agent-B URL + upload_ticket_B)
            AgentA->>AgentB: POST /agent-media/replicate (流式推送本地文件)
            AgentB-->>AgentA: 返回 Agent-B 签名回执
            AgentA->>Server: POST /internal/agents/replicas/report (Agent-B=ready)
        else 拓扑判定 B 可直达 A (A 有可达入口 / LAN) -> Pull
            Server->>AgentB: 下发 internal_pull_replica (source=Agent-A URL + read_ticket_A)
            AgentB->>AgentA: GET /agent-media/assets/<id> (校验 read_ticket_A)
            AgentA-->>AgentB: 流式输出视频
            AgentB->>Server: POST /internal/agents/replicas/report (Agent-B=ready)
        end
    end

    Note over Browser,Vcat: 后续发起「推草稿箱 / 正式发布 / 媒体预处理」
    Browser->>Server: 触发发布或草稿派发
    Server->>Server: 优先从「具备执行资格 ∩ 本地已有副本」的在线 Agent 中选定 Agent-A
    Server->>AgentA: AgentCommand (resolution_mode=local_direct, local_path=<原生绝对路径>)
    AgentA->>Vcat: tools/call vcat_create_draft / vcat_create_publish_task (videoPath=<原生绝对路径>)
    Vcat-->>AgentA: 返回 draftId / localId
    AgentA-->>Server: 上报执行结果
```

---

## 3. 可配置策略模型（双模式、类型/大小分流与热备参数）

### 3.1 服务端全局配置（`system-settings.media_storage`）

在现有 `system-settings` 文档（`backend/app/main.py`）中新增 `media_storage` 配置分组，并在前端「系统设置 → 发布执行器」页签下新增「媒体上传与存储策略」配置区块，由管理员统一配置：

| 配置字段 | 类型 | 默认值 | 可选值 / 范围 | 业务语义 |
|---|---|---|---|---|
| `upload_mode` | `string` | `"server"` | `"server"` / `"agent"` | **总模式开关**：`server` 为默认服务器存储模式（100% 兼容现状）；`agent` 为启用 Agent 直传分流模式 |
| `routing_policy` | `string` | `"by_type"` | `"by_type"` / `"by_size"` / `"type_and_size"` | **资产分流策略（`upload_mode="agent"` 时生效）**：① `by_type`（默认）：图片走 `server`、视频走 `agent`；② `by_size`：凡文件大小超过阈值走 `agent`，小于等于阈值走 `server`；③ `type_and_size`：图片强制走 `server`，视频仅在超过大小阈值时走 `agent` |
| `image_storage_mode` | `string` | `"server"` | `"server"` / `"agent"` | `by_type` / `type_and_size` 模式下图片类资产（封面 PNG/JPG/JPEG）的落点；默认 `"server"` 以原生兼容公众号官方草稿箱 API（`wechat_draft.py`）与列表快速预览 |
| `video_storage_mode` | `string` | `"agent"` | `"agent"` / `"server"` | `by_type` / `type_and_size` 模式下视频类资产（MP4/MOV）的落点；默认 `"agent"` |
| `agent_size_threshold_mb` | `float` | `10` | `0 ~ 500` | `by_size` / `type_and_size` 模式下触发 Agent 直传的大小阈值（MB）；设为 `0` 表示全部视频无条件走 Agent，设为 `10` 表示 `> 10 MB` 走 Agent、`<= 10 MB` 走服务器 |
| `prefer_lan` | `bool` | `true` | `true` / `false` | 开启后，提交者同机或同局域网可达的 Agent 严格优先于跨网 Agent |
| `hot_standby_replicas` | `int` | `2` | `1 ~ 10` | **热备副本数 `K`**：多台 Agent+小V猫在线时目标保存的总物理份数；`1` 为单副本不热备，`2` 为 1 主 + 1 热备，以此类推（按独立 `storage_pool_id` 去重计数） |
| `replication_mode` | `string` | `"async_primary_first"` | `"async_primary_first"` / `"sync_all"` | `async_primary_first`：主节点直传成功即返回可用，其余 `K-1` 份后台由 Agent 间直连异步热备；`sync_all`：全部目标副本写完才确认上传完成 |
| `min_success_replicas` | `int` | `1` | `1 ~ hot_standby_replicas` | 单次上传被判定为成功的最小落盘份数 |
| `prefer_local_replica_executor` | `bool` | `true` | `true` / `false` | **本地副本优先执行**：发布、推草稿箱及非账号绑定操作（预检、核对、下载源）优先调度到已保存本地视频副本的在线 Agent 执行 |
| `account_affinity` | `bool` | `true` | `true` / `false` | 上传选主（速度相近时）与选热备节点时，优先覆盖当前稿件所属 IP 已绑定账号所在的在线节点 |
| `unreachable_upload_policy` | `string` | `"fallback_server_mode"` | `"fallback_server_mode"` / `"reject"` | 当提交者浏览器处于特殊外网环境无法直连任何在线 Agent 时：`fallback_server_mode`（明确提示并降级为服务器存储模式，受服务器大小限制保护）或 `reject`（严格阻断并引导切换网络/配置入口） |
| `route_cache_ttl_minutes` | `int` | `60` | `5 ~ 1440` | 同网络指纹下的快速路由缓存软有效期（分钟）；切网（指纹变化）立即失效 |
| `agent_max_file_mb` | `int` | `500` | `50 ~ 2048` | Agent 直传模式单文件上限 |
| `agent_asset_retention_days` | `int` | `30` | `7 ~ 365` | 关联排期全部终态后的保留天数，到期由服务端驱动安全回收 |

**单文件分流决策逻辑（统一收口在 `POST /api/assets/upload-plan`）**：
- `upload_mode == "server"` → 固定返回 `resolved_mode = "server"`；
- `upload_mode == "agent"`：
  - `routing_policy == "by_type"` → 图片返回 `image_storage_mode`（默认 `server`），视频返回 `video_storage_mode`（默认 `agent`）；
  - `routing_policy == "by_size"` → 若 `file_bytes > agent_size_threshold_mb * 1024 * 1024` 返回 `"agent"`，否则 `"server"`（可选叠加“公众号封面强制走 `server`”）；
  - `routing_policy == "type_and_size"` → 图片按 `image_storage_mode`（默认 `server`），视频当 `file_bytes > threshold` 走 `"agent"`，否则走 `"server"`。
- **前端透明、发布解耦**：浏览器上传前先调用 `upload-plan`，按 `resolved_mode` 自动走 `POST /api/assets` 或 Agent 直传；每条资产记录固化自身 `storage_mode`，历史资产与新资产在所有下游流程无缝共存。

### 3.2 Agent 侧配置项（`executor/vcat_agent.env`，全用户态零特权）

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `VCAT_UPLOAD_ENABLED` | `1` | 是否开启 Agent 媒体直传与互联接收服务（普通非特权用户即可运行） |
| `VCAT_UPLOAD_BIND` / `VCAT_UPLOAD_PORT` | `0.0.0.0` / `18900` | 媒体服务监听地址与非特权高端口 |
| `VCAT_ASSET_STORAGE_DIR` | `<state_dir>/managed_assets` | 本机受管持久化资产目录（可指向大容量本地盘） |
| `VCAT_UPLOAD_TLS_CERT` / `VCAT_UPLOAD_TLS_KEY` | 自动托管或留空 | HTTPS 证书路径；支持自动接收服务端下发的单机域名证书（见 4.4 节）或手工指定 |
| `VCAT_LAN_ZONE` | 留空 | 可选机房/办公区标签（如 `office-bj-3f`） |
| `VCAT_UPLOAD_ADVERTISE_URLS` | 留空（自动探测） | 可选显式宣告的局域网/公网可达地址（逗号分隔） |
| `VCAT_SHARED_POOL_ID` *(Phase 3 预留)* | 留空（自动 `local:<node_id>`） | 预留的局域网共享存储池标识；一期二期留空默认独立本地盘 |

---

## 4. 极速多节点选址与长期 HTTPS 直传兼容

Agent 节点与提交者浏览器具有明显的**网络稳定性不对称**：
- **Agent 节点相对静态**：装有小V猫的办公机/迷你主机/执行机，其所在局域网、固定 IP 段、出口 IP、是否具备公网/穿透入口、带宽等级长期基本固定，不会频繁变更。
- **用户提交机器相对动态**：操作者笔记本可能上午在公司内网，晚上回家变成外网，或临时切了 Wi-Fi / 热点 / VPN。

因此采用 **“Agent 侧低频预建档 + 每次上传仅极速识别用户当前网络环境 + 保留成功路由并按网络指纹安全失效”** 的设计，将上传前检测耗时压缩到 **30 ~ 100 ms**，同时在 Phase 1 即原生解决长期 **HTTPS 部署下的局域网直传** 问题。

### 4.1 Agent 侧静态预画像持久化（告别每次重复测 Agent）

Agent 仅在 **① 启动时、② 网卡/IP 变更时、③ 低频后台巡检（每 6 小时）或管理员点击「重新测绘」时**，采集静态网络档案并持久化到 `executor_nodes`：

```json
{
  "upload_enabled": true,
  "upload_port": 18900,
  "supports_tls": true,
  "lan_zone": "office-bj-3f",
  "storage_pool_id": "local:node_abc",
  "storage_pool_type": "local",
  "mount_root": "/Users/ops/.acquisition-vcat-agent/managed_assets",
  "mount_healthy": true,
  "endpoints": [
    { "kind": "loopback", "url": "http://127.0.0.1:18900" },
    { "kind": "lan_https", "url": "https://node-abc.agent.acq.example.com:18900", "resolved_ip": "192.168.10.25", "cidr": "192.168.10.0/24" },
    { "kind": "lan_http", "url": "http://192.168.10.25:18900", "cidr": "192.168.10.0/24" },
    { "kind": "wan", "url": "https://agent-a.example.com" }
  ],
  "default_speed_mbps": 85.0,
  "disk_free_bytes": 128849018880,
  "active_uploads": 0,
  "max_concurrent_uploads": 4,
  "profile_updated_at": "2026-12-01T10:00:00Z"
}
```

- **网卡过滤与自动识别**：排除 `127.0.0.0/8`（单独标 `loopback`）、`169.254.0.0/16` 与 `docker*`/`veth*`/`vmnet*`/`br-*` 虚拟网卡，通过默认路由出接口确定首选局域网 IP；支持 `VCAT_UPLOAD_ADVERTISE_URLS` 显式配置。
- **服务端固化出口 IP**：从注册/心跳源地址提取 `egress_ip`；常规 15 秒心跳仅同步轻量动态指标（`disk_free_bytes`、`active_uploads`），不做重探测。
- **基线速度自学习**：`default_speed_mbps` 由每次真实上传吞吐量通过指数滑动平均（EMA）自动更新。

### 4.2 用户提交端「网络环境指纹」极速识别（查用户比查 Agent 快 10 倍）

前端发送 `POST /api/assets/upload-plan` 时，系统只需在毫秒级回答：**“提交者当前处在哪个网络环境？”**

1. **零额外往返的网络指纹合成（`net_fingerprint`）**
   - **服务端侧强信号（0 ms）**：本次请求的 `client_ip` 与归属网段 `client_subnet`（内网取 `/24`，公网取出口 IP）。
   - **浏览器侧轻量信号（0 ~ 50 ms）**：
     - `local_agent_node_id`：页面加载或切网时异步探测一次 `http://127.0.0.1:18899/health`（超时 80 ms）并缓存，秒判是否与某 Agent 同机（即使在 HTTPS 页面下，`127.0.0.1` 也被浏览器视为安全上下文）；
     - `browser_net_epoch`：监听 `window.ononline`、`window.onoffline` 及 `navigator.connection.onchange`，一旦切网/唤醒立刻递增计数器并失效旧内存缓存。
   - **指纹定义**：`net_fingerprint = sha256(client_subnet_or_egress_ip | local_agent_node_id | browser_net_epoch)[:16]`。
   - **切网必隔离**：笔记本从公司带回家或切热点时，`client_ip` 与浏览器切网事件立刻变动 → `net_fingerprint` 变化 → 自动与公司内网缓存隔离，按外网重新路由。

2. **服务端 O(1) 预匹配与群体共享路由表（`network_route_cache`）**
   - 服务端过滤出当前用户有权使用（`server_relay` 公共节点 + 本人 `client_local` 节点）、在线且磁盘空间充足（`disk_free >= max(file_size * 2 + 500MB, 2GB)`）的节点；
   - 根据 `client_ip` 命中节点 `lan.cidr` 或 `egress_ip` 做 O(1) 静态层级预判（`Tier 0 本机 > Tier 1 同局域网 > Tier 2 跨网直连`）；
   - 结合 `network_route_cache(client_network_key, node_id)` 中的群体实测吞吐均值（EMA）直接下发排序结果——同办公室同事刚测出的最快节点，其他同事可直接复用，省掉重复冷测速。

### 4.3 快路径秒开直传 + 成功结果留存与失效机制

| 执行路径 | 触发条件 | 前端耗时与动作 |
|---|---|---|
| **快路径（Fast Path · 95%+ 日常场景）** | 本机 `localStorage` 命中同一 `net_fingerprint` 有效缓存，**或**服务端 `network_route_cache` 已有该网段历史成功记录且首选节点在线 | **仅向排名第 1 的首选节点发 1 次轻量 `GET /agent-media/ping`（超时 250~300 ms）**；返回 `200 OK` 即刻开传！跳过测速包与全节点扫描；上传完毕用真实吞吐量滚动刷新缓存 |
| **慢路径（Cold / Failover Path）** | ① 全新 `net_fingerprint` 且无群体历史记录；② 快路径 `ping` 失败/超时（如换了隔离访客 Wi-Fi 或首选机掉线）；③ 上次真实上传速率突降超 50% 或超软 TTL | 并行对最高预判层级候选节点发 `ping`（600 ms）；若同层有 ≥ 2 台可达节点，并发发 **256 KB 测速块**（或直接用待上传视频**第 1 个分片竞速**），按 `effective_score = measured_mbps / (1 + 0.35 * active_uploads)` 择优上传并写回缓存 |

**综合优先级（严格落实需求 1 & 2）**：
1. **同局域网绝对优先**（`prefer_lan=true`）：`Tier 0 (本机) > Tier 1 (同局域网) > Tier 2 (跨网直连)`（仅当 Tier 1 实测慢于极端故障阈值如 `< 0.5 MB/s` 且存在快 5 倍以上的 Tier 2 节点时允许告警降级）；
2. **同层级内传输最快 + 负载均衡**：按 `effective_score` 降序；
3. **账号亲和性微调**：前两名速度差距在 15% 以内时，优先选 `account_affinity = true`（该 IP 发布账号所在节点）。

### 4.4 长期 HTTPS 部署下的局域网直传专项方案（Phase 1 原生落地）

由于获客空间 Web 长期将通过 `https://` 提供服务，浏览器安全策略（Mixed Content Level 2）会直接拦截 `https://` 页面请求非回环的 `http://192.168.x.x:18900`。因此 **Phase 1 直接内置三层递进式 HTTPS 局域网直传机制**，用户电脑无需管理员权限、无需手动安装自签根证书：

| 优先级 | 直传通道 | 适用场景 | 实现机制与零权限优势 |
|---|---|---|---|
| **通道 1（零证书 · 本机跳板）** | `https://Web` → `http://127.0.0.1:18900` →（若本机非最快则局域网内转推至最快 `192.168.x.y:18900`） | 提交者电脑本身装有 Agent（含同机小V猫或本机轻量代理） | Chrome/Edge/Firefox 均将 `127.0.0.1` 视为安全上下文（配合 `Access-Control-Allow-Private-Network: true` 头直接放行）；**完全无需 TLS 证书**，本机 Agent 作为高速局域网跳板，0 公网流量直达最快局域网执行机 |
| **通道 2（纯浏览器局域网 HTTPS 直传 · 长期标配）** | `https://Web` → `https://node-<id>.agent.<domain>:18900`（DNS 解析为该 Agent 局域网私网 IP `192.168.x.y`） | 提交者电脑**仅开浏览器（没装 Agent）**，但与小V猫机器在同一局域网 | 获客空间服务端配合 **ACME DNS-01** 自动为每个注册节点签发并托管独立子域合法 CA 证书（`node-<id>.agent.<domain>`，私钥按节点隔离、吊销即作废），并通过心跳安全同步给对应 Agent（标准库 `ssl.SSLContext` 加载，**零第三方依赖、零管理员权限**）；同时动态更新该子域 A 记录为节点上报的局域网 IP。浏览器发起标准 HTTPS 直连，数据 100% 走局域网、浏览器 100% 原生信任、零安全弹窗！ *(也兼容管理员手工配置 `VCAT_UPLOAD_TLS_CERT/KEY` 或内网 DNS 泛解析以规避个别路由器的 DNS Rebinding 保护)* |
| **通道 3（过渡兜底）** | 退回 `POST /api/assets`（或按配置提示） | 尚未配置域名 ACME 证书、且提交机既无本机 Agent 又走公网 HTTPS | 前端探活自动识别 Mixed Content 阻断，按 `unreachable_upload_policy` 明确提示并降级，保证业务不中断 |

---

## 5. 多节点在线热备：纯用户态、最小影响的 Agent ↔ Agent 直连架构

> **核心约束与设计原则**：我们能往用户机器上安装的只有 **普通用户态 Agent**，无法假定拥有管理员/root 权限或复杂系统环境；同时绝不能让热备大视频流经获客空间服务器压垮服务端网络。因此**不要求用户安装 Tailscale / WireGuard 等需要管理员权限和虚拟网卡驱动的第三方组网软件**，完全在普通用户态 Agent 内通过“极简分层策略”解决直连热备。

### 5.1 按“实施最简、环境影响最小”分层的 Agent ↔ Agent 直连方案

| 层级与阶段 | 适用拓扑场景 | 实现机制（100% 普通用户态、零特权、零系统侵入） | 实施复杂度与环境影响 | 服务器视频流量 |
|---|---|---|---|---|
| **Level 1（Phase 1–2 主力，最简单最稳）** | ① 同局域网 / 同企业内网多台小V猫；② 单边可达（任意一台 Agent 具备公网 IP / 路由器端口映射 / 反代或穿透入口） | **HTTP Push / Pull 双向自适应**：Agent 仅监听普通非特权端口 `:18900`（零依赖标准库）：若 B 可达则由 **A 主动 `POST /agent-media/replicate`（Push）**；若 A 可达则由 **B 主动 `GET /agent-media/assets/{id}`（Pull）**；只要 A、B 任意一方可达即 100% 直连 | **极简、影响最小**：零新增二进制、零新依赖、零管理员权限 | **0 字节** |
| **Level 1 补充（浏览器辅助多传）** | 主节点 A 与热备节点 B 互不可达，但提交者浏览器同时能直连 A 和 B | 浏览器传完主节点 A 后，后台静默直传 1 份给 B | **极简**：复用前端直传代码 | **0 字节** |
| **Level 2（Phase 3 按需扩展 · 应对异地双端 NAT）** | 两台 Agent 分处不同局域网 NAT 后，且**均无任何公网入口**，又只能装普通用户态 Agent | **随包附带纯用户态单文件 P2P 传输器（WebRTC DataChannel / QUIC+ICE）**：利用项目 `agent_installer.py` 既有的 4 OS 架构打包机制（`macos_arm64` / `macos_x64` / `windows_x64` / `linux_x64`），附带一个 < 8 MB 静态编译的纯用户态单文件二进制（避开 Python C 扩展编译坑）；获客空间服务端仅交换几 KB ICE 信令，双方 UDP 打洞建立加密直连通道（覆盖 ~80–85% 家宽/常规办公 NAT，**无需虚拟网卡与管理员权限**） | **中等、局部可控**：仍为纯用户态、无系统驱动侵入、仅按需拉起 | **0 字节** |
| **Level 3（~15% 双端对称 NAT 物理边界）** | 双端均为严格对称型 NAT 或企业防火墙完全禁止 UDP（物理上任何打洞均不可穿透） | **绝不压垮获客空间主服务器**：① 优先从 `node_link_metrics` 挑选与 A 可直连的其他在线热备节点；② 若确实只有这两台且必须跨网同步，可选配置**外部独立短期对象存储（如已有 OSS/S3 桶，1 小时自动过期清理）或独立 TURN 节点**隔离大流量；未配置时明确标为 `unreachable_peer` 并提示运维 | **可控兜底**：主服务器带宽绝对安全 | **主服务器 0 字节** |

### 5.2 节点间互联拓扑预探测（`node_link_metrics`）

利用 Agent 网络环境相对固定的特性，服务端维护有向互联表 `node_link_metrics(src_node_id, dst_node_id)`：
- **低频探测**：仅在新 Agent 上线、节点 `network_profile` 变更、每 6 小时低频巡检或管理员手动点「探测节点互联」时，由 Agent 向其他在线节点各端点发毫秒级 `GET /agent-media/ping`。
- **自动固化方向**：
  - `A → B` 与 `B → A` 均通 → 优先 `lan` 链路及更高历史吞吐方向；
  - 仅 `A → B` 通 → 自动固化 `push`（A 推给 B）；
  - 仅 `B → A` 通 → 自动固化 `pull`（B 从 A 拉）；
  - 均不通 → 标 `reachable = false`（Phase 3 启用 P2P 打洞组件后自动探测 `p2p_ice` 可行性）。
- 每次真实复制完成后，用真实传输速率更新 `node_link_metrics.est_mbps`。

### 5.3 热备选址与两类复制策略

假设配置 `hot_standby_replicas = K`，当前有 `P` 个物理独立在线存储池（一期二期即 `P` 台在线 Agent）：
1. **目标热备节点选择（选出除主节点外其余 `min(K, P) - 1` 台）**：
   - **去重与连通性过滤**：按独立 `storage_pool_id` 去重，只选在线、有权限、磁盘充足、且在 `node_link_metrics` 中与主节点直连可达的节点；
   - **优先级 1**：覆盖当前 `draft.ip_id` 下已绑定平台账号所在的**其他在线执行节点**（`account_affinity = true`）；
   - **优先级 2**：优先选与主节点同局域网（`lan` 直连最快），再选 `wan` 吞吐最高者。
2. **复制模式**：
   - **`async_primary_first`（推荐默认）**：浏览器全速传完主节点 A → 立刻 `commit` 返回可用（`1/K`）→ 服务端查 `node_link_metrics` 立即下发 `internal_push_replica` 或 `internal_pull_replica` 异步补齐其余 `K-1` 份；`K >= 3` 时支持级联树状分发（A→B 完成后，A 和 B 并行分发 C、D）。
   - **`sync_all`（可选强一致）**：等待前 `K` 份全部落盘验签才结束上传。
3. **不足副本自愈（Auto-Heal）**：在线节点不足 `K` 时资产标为 `under_replicated`（如 `1/2`），新节点恢复上线后由 `publish_worker` 巡检自动触发 Agent 间直连补齐。

---

## 6. 下游发布、推草稿箱与全链路影响改造（本地副本优先执行 + 本地路径直传）

> 对应核心要求第 4 点与评审确认：**发布、推草稿箱及非账号绑定媒体操作均优先路由到本地已保存该视频的 Agent 执行，并直接下发该执行机本机绝对路径，替代旧版“服务端下载 URL”。**

### 6.1 两类操作的「本地副本优先」执行调度策略

对于任意 `storage_mode == "agent"` 的资产，先查 `asset_replicas(status="ready")` 对应的就绪存储池集合 `ReadyPools`，再筛出所有在线且 `mount_healthy == true` 且归属池在 `ReadyPools` 内的 Agent，构成 **本地命中节点集 `R`**。

#### A. 非特定账号绑定的媒体操作 → 100% 路由至 `R` 就地执行
- 视频发布前完整性/时长/分辨率/码率预检、提取首帧；
- 资产页面「下载核对」（优先签发直连票据从 `R` 中距用户最近的在线 Agent 下载）；
- 作为热备复制或按需补拉的源节点。

#### B. 发布（`vcat_create_publish_task`）与推草稿箱（`vcat_create_draft`）→ 「可执行节点 ∩ 本地命中节点」交集优先
构建目标业务账号的**可执行在线节点池 `E`**（含直接绑定节点 `acc.node_id`，以及数据库中同一 `(platform, vendor_uid)` 在其他在线未切号小V猫节点上已激活且登录有效的等价 `PlatformAccount` 节点）：

```mermaid
flowchart TD
    START["发布 / 推草稿箱调度\n收集可执行在线节点池 E & 本地已存副本节点池 R"] --> MODE{"资产 storage_mode\n(视频与封面各自独立判定)"}
    MODE -->|"server (默认 / 图片 / 小文件)"| LEGACY["沿用原逻辑:\nserver_direct 读 .data/assets\nagent_relay 从服务端 URL 下载到 media_cache"]
    MODE -->|"agent (大视频直传资产)"| INTER{"交集 E ∩ R 是否非空?\n(账号就绪 且 本机已有视频)"}

    INTER -->|"非空 (最优命中!)"| PICK_LOCAL["优先选择 E ∩ R 中的节点\n(顺序: 原绑定节点 > 负载最低节点)\nresolution_mode = local_direct\n按节点 mount_root + relative_path 生成本机绝对路径"]
    PICK_LOCAL --> AGENT_CHK["Agent 校验路径在 managed_assets 内\n且文件完整 (0 字节网络传输)"]
    AGENT_CHK -->|"通过"| MCP["直接传本机绝对路径给小V猫 MCP\nvideoPath = <原生绝对路径>"]
    AGENT_CHK -->|"文件意外丢失/损坏"| PULL_CHECK

    INTER -->|"为空 (目标账号仅在无副本节点 E 上登录)"| PULL_CHECK{"检查 R 中是否存在与目标节点 E\n在 node_link_metrics 中直连可达的源 Agent?"}
    PULL_CHECK -->|"存在直连源 (LAN / Push / Pull / P2P)"| PEER_PULL["Agent <-> Agent 直连补拉\n(自动选 Push 或 Pull, 服务器 0 视频流量)\n落盘至 E 的 managed_assets/ 并登记新副本"]
    PEER_PULL --> MCP
    PULL_CHECK -->|"无在线副本源 或 不可直连"| WAIT["任务转入 WAITING_MEDIA_SOURCE_ONLINE\n明确提示视频所在离线/不可达节点名\n任一副本节点上线后支持自动/一键续发"]
```

- **图片与视频混搭发布无缝兼容**：按默认分流规则，同一排期的视频为 `storage_mode="agent"`（命中 `local_direct` 零下载直接传本机路径），封面图为 `storage_mode="server"`（几十至几百 KB，沿用服务端下载缓存或保留在服务端供公众号使用），两者在 `MediaRef` 列表中各自按自身 `resolution_mode` 独立解析，互不耦合。
- **草稿转正式发布（`vcat_publish_draft`）完全保活**：Agent 模式受管资产存入独立持久化目录 `managed_assets/`，与原有 7 天淘汰的 `media_cache/` 物理隔离，仅听从服务端生命周期 GC 指令回收，彻底避免草稿搁置超 7 天转发布丢文件。

### 6.2 `MediaRef` 与命令协议升级（`transport.py` + `service.py` + `vcat_agent.py`）

```python
@dataclass(frozen=True)
class PeerMediaSource:
    node_id: str
    direction: Literal["pull", "push"]
    url: str
    ticket: str  # 一次性短时效读/写票据

@dataclass(frozen=True)
class MediaRef:
    asset_id: str
    sha256: str
    filename: str
    storage_mode: Literal["server", "agent"] = "server"
    resolution_mode: Literal["local_direct", "peer_pull", "server_pull"] = "server_pull"
    storage_pool_id: str | None = None
    relative_path: str | None = None       # 存储池内规范相对路径 (<asset_id>_<sha12><ext>)
    local_path: str | None = None          # 按目标节点 mount_root + relative_path 解析的本机绝对路径
    local_server_path: str | None = None   # 保留供 server_direct 同机直连使用
    peer_sources: list[PeerMediaSource] = field(default_factory=list)
```

### 6.3 必须同步改造的 6 处现有代码落点（防回归清单）

| # | 现有代码位置 | 当前假设 / 风险 | 改造方案 |
|---|---|---|---|
| 1 | `backend/app/operations/service.py:3623, 3644`（`republish_attempt`） | 硬编码判断 `(self.app.state.data_dir / "assets" / cand.id).is_file()` | 抽离 `has_available_asset_file(db, asset)`：`server` 模式检查服务器文件，`agent` 模式检查存在至少 1 条 `status in ("ready", "syncing")` 的 `AssetReplica` |
| 2 | `backend/app/operations/service.py:3083` & `wechat_draft.py`（公众号草稿箱） | 服务端直接读 `.data/assets/<cover_asset_id>` 调微信官方 API 上传封面 | 按默认分流规则图片走 `server` 天然兼容；若管理员主动将图片也改为 `agent`，则按需从在线副本拉取封面后上传微信 |
| 3 | `backend/app/main.py:1053`（`GET /api/assets/{key}/download`）与 `Assets.tsx` | 直接 `FileResponse(folder / "assets" / key)` | `server` 资产不变；`agent` 资产优先通过 `GET /api/assets/{key}/download-ticket` 返回浏览器直连最快在线副本 Agent 的一次性下载链接（服务器 0 流量）；无直连副本时明确提示节点与网络状态 |
| 4 | `backend/app/main.py:1039`（`DELETE /api/assets/{key}`） | 仅逻辑标记 `deleted_at`，不清理 Agent 物理文件 | 软删后将关联 `AssetReplica` 标为 `pending_delete`（确认无其他活跃资产引用同 SHA-256 物理文件后），由 Agent 心跳领取 `gc_tasks` 清理磁盘并回写 `deleted` |
| 5 | `executor/vcat_agent.py:928`（`cleanup_media_cache`） | 每 6 小时自动删除 `media_cache` 超 7 天文件 | **物理分目录**：`media_cache/` 仅服务默认模式/小文件临时缓存（保留 7 天清理）；`managed_assets/` 仅听从服务端 GC 指令删除 |
| 6 | `backend/app/operations/service.py:3121` & `publish_worker.py` | 未覆盖“执行节点在线但视频源副本节点离线/不可达” | 新增 `WAITING_MEDIA_SOURCE_ONLINE` 状态（或 `RETRYABLE_FAILED` + `error_class="MEDIA_SOURCE_OFFLINE"`），副本节点上线后支持自动/一键恢复 |

---

## 7. 数据模型与接口契约设计

### 7.1 数据库表结构变更（`backend/app/db.py`）

沿用现有 `Base.metadata.create_all` + `PRAGMA table_info` / `ALTER TABLE` 增量迁移方式：

#### 1）扩展 `executor_nodes` 表
| 新增列 | 类型与默认值 | 说明 |
|---|---|---|
| `upload_key_encrypted` | `TEXT` (nullable) | 每节点独立 32 字节对称 HMAC 密钥（经 `SecretStore` 加密存储），专用于签发/验签上传票据、读票据与回执，与 `secret_hash` 彻底隔离 |
| `storage_pool_id` | `TEXT` (default `local:<id>`, index) | 节点归属存储池标识；Phase 1–2 自动为 `local:<node_id>`，预留 Phase 3 局域网共享存储池扩展 |
| `storage_pool_type` | `TEXT` (default `'local'`) | `local`（独立本地盘） \| `shared`（Phase 3 预留共享目录池） |
| `mount_root` | `TEXT` (nullable) | 该节点本机视角下的受管存储根路径 |
| `mount_healthy` | `BOOLEAN` (default `1`) | 存储目录健康状态 |
| `network_profile_json` | `JSON` (default `{}`) | Agent 预画像：媒体端点（含 HTTPS 节点域名/局域网 IP）、剩余磁盘、并发数、基线速度、TLS 状态 |
| `egress_ip` | `TEXT` (nullable) | 服务端观测到的节点源 IP |
| `lan_zone` | `TEXT` (nullable) | 可选人工机房/办公区标签 |

#### 2）新增 `node_link_metrics` 表（ORM `NodeLinkMetric` — Agent 间预探测拓扑图）
唯一约束：`UniqueConstraint("src_node_id", "dst_node_id", name="uq_node_link_src_dst")`

| 字段名 | 类型与约束 | 说明 |
|---|---|---|
| `id` | `String` PK (`uid`) | 记录 ID |
| `src_node_id` | `String`, index | 发起连接测试的 Agent ID |
| `dst_node_id` | `String`, index | 目标 Agent ID |
| `reachable` | `Boolean` | `src -> dst` 是否可直连 |
| `link_type` | `String` | `lan` \| `wan` \| `p2p_ice` \| `none` |
| `best_url` | `Text`, nullable | 实测最优直连目标 URL |
| `rtt_ms` | `Float`, nullable | 探测 RTT（ms） |
| `est_mbps` | `Float`, nullable | 真实复制吞吐 EMA（MB/s） |
| `probed_at` | `String` | 最近探测时间（UTC ISO） |

#### 3）新增 `network_route_cache` 表（ORM `NetworkRouteCache` — 用户网络指纹路由缓存）
唯一约束：`UniqueConstraint("client_network_key", "node_id", name="uq_net_route_key_node")`

| 字段名 | 类型与约束 | 说明 |
|---|---|---|
| `id` | `String` PK (`uid`) | 记录 ID |
| `client_network_key` | `String`, index | 脱敏/哈希后的客户端网段或出口 IP 标识 |
| `node_id` | `String`, index | 目标 Agent ID |
| `endpoint_kind` | `String` | `loopback` \| `lan_https` \| `lan_http` \| `wan` |
| `endpoint_url` | `Text` | 最近成功直传的端点 URL |
| `ema_mbps` | `Float` | 该网络环境到此节点的真实上传吞吐滑动均值（MB/s） |
| `success_count` | `Integer` | 累计成功次数 |
| `last_success_at` | `String` | 最近一次成功时间（UTC ISO） |

#### 4）新增 `asset_replicas` 表（ORM `AssetReplica` — 按物理存储池唯一）
唯一约束：`UniqueConstraint("asset_id", "storage_pool_id", name="uq_asset_replica_asset_pool")`

| 字段名 | 类型与约束 | 说明 |
|---|---|---|
| `id` | `String` PK (`uid`) | 副本 ID |
| `asset_id` | `String`, index | 关联 `Record(kind="assets").id` |
| `storage_pool_id` | `String`, index | 物理存储池 ID（Phase 1–2 为 `local:<node_id>`；Phase 3 兼容共享池 ID） |
| `writer_node_id` | `String`, index | 写入该副本的 Agent ID |
| `role` | `String` | `primary`（主上传） \| `standby`（热备复制） \| `on_demand`（发布按需补拉） |
| `relative_path` | `Text` | 受管目录内规范相对路径（如 `<asset_id>_<sha12>.mp4`），配合目标节点 `mount_root` 生成原生绝对路径 |
| `sha256` | `String` | 落盘校验后的完整 SHA-256 |
| `bytes` | `Integer` | 文件字节数 |
| `status` | `String`, index | `uploading` \| `ready` \| `syncing` \| `missing` \| `pending_delete` \| `deleted` \| `failed` |
| `verified_at` | `String`, nullable | 最近一次完整性校验时间 |
| `last_error` | `Text`, nullable | 最近错误详情 |
| `created_at` / `updated_at` | `String` | 标准时间戳 |

#### 5）新增 `asset_replication_jobs` 表（ORM `AssetReplicationJob`）
| 字段名 | 类型与约束 | 说明 |
|---|---|---|
| `id` | `String` PK (`uid`) | 复制任务 ID |
| `asset_id` | `String`, index | 目标资产 ID |
| `source_pool_id` | `String`, index | 源存储池 ID |
| `target_pool_id` | `String`, index | 目标存储池 ID（必与 `source_pool_id` 不同） |
| `source_node_id` | `String`, index | 源 Agent ID |
| `target_node_id` | `String`, index | 目标 Agent ID |
| `direction` | `String` | `push`（源推给目标） \| `pull`（目标从源拉） \| `p2p`（Phase 3 打洞） |
| `link_type` | `String` | `lan` \| `wan` \| `p2p_ice` |
| `status` | `String`, index | `queued` \| `running` \| `succeeded` \| `failed` \| `unreachable_peer` |
| `attempts` | `Integer`, default `0` | 重试次数（指数退避） |
| `next_retry_at` | `String`, nullable | 下次重试时间 |
| `error_message` | `Text`, nullable | 失败或不可直连原因 |
| `created_at` / `updated_at` | `String` | 标准时间戳 |

#### 6）`Record(kind="assets").payload` 扩展字段（向后兼容）
```json
{
  "draft_id": "...",
  "draft_version": 2,
  "filename": "口播成片.mp4",
  "type": "video",
  "hash": "<sha256>",
  "bytes": 68157440,
  "storage_mode": "agent",
  "primary_pool_id": "local:node_abc",
  "primary_node_id": "node_abc",
  "desired_replicas": 2,
  "ready_replicas": 1,
  "replication_status": "syncing"
}
```

### 7.2 API 与 Agent 通信协议

#### A. 前端业务接口（`backend/app/main.py` & `operations/routes.py`）
| 方法与路径 | 说明 |
|---|---|
| `POST /api/assets/upload-plan` | 校验权限、已批准稿件版本与文件类型/大小；**先按 `media_storage` 分流策略返回 `resolved_mode: "server" \| "agent"`**；若为 `"agent"`，则结合请求 `client_ip`、浏览器网络信号、预存 Agent 档案与 `network_route_cache`，O(1) 返回 `net_fingerprint`、推荐候选节点序列（优先提供 HTTPS 可直连端点或本机跳板信息）与独立票据 |
| `POST /api/assets/commit` | 接收 Agent 签名的 `commit_receipt` 及前端实测吞吐 `observed_mbps`；服务端验签落库 `Record` + `AssetReplica`，回写 `network_route_cache`，并按 `node_link_metrics` 异步触发 Agent ↔ Agent 直连热备 |
| `GET /api/assets` | 返回资产列表及 `storage_mode`、`desired_replicas`、`ready_replicas`、`replication_status` 与副本节点在线概要 |
| `GET /api/assets/{key}/download-ticket` | `agent` 模式资产下载入口：按 `net_fingerprint` 从在线副本节点中选最快节点，签发 5 分钟一次性直连下载 URL 与 `read_ticket`（服务器 0 流量） |
| `POST /api/assets/{key}/sync-replicas` | 手动一键补齐缺失热备副本 |
| `POST /api/ops/nodes/probe-links` | 管理员手动触发刷新 `node_link_metrics` 节点间互联拓扑表 |
| `GET/PUT /api/settings` | 扩展支持 `media_storage` 配置分组 |

#### B. Agent 内部控制接口（`/internal/agents/*`，`Bearer <node_secret>`）
| 方法与路径 | 说明 |
|---|---|
| `POST /internal/agents/register` / `heartbeat` | 携带 `storage_pool_id`、`mount_root`、`mount_healthy`、变更时的 `network_profile` 及已完成 GC 回执；响应下发本节点 `upload_key`、可选托管单机 TLS 证书更新包（供长期 HTTPS 直连）及待清理 `gc_tasks` |
| `POST /internal/agents/replicas/report` | Agent 完成 Push/Pull 热备复制、发布期按需补拉或损坏检测后立即上报副本记录（`asset_id`, `storage_pool_id`, `relative_path`, `sha256`, `bytes`, `status`, `transfer_mbps`） |
| `POST /internal/agents/link-metrics/report` | Agent 完成低频对端节点互联探测后回写 `node_link_metrics` |

#### C. Agent 本地媒体服务接口（`executor/vcat_agent.py`，默认端口 `18900`，纯用户态零新增依赖）
保留 `127.0.0.1:18899` 仅做本机健康探针；新增独立媒体服务（`VCAT_UPLOAD_ENABLED=1` 启用，监听非特权端口 `18900`，原生支持标准库 `ssl.SSLContext` HTTPS 监听 + `127.0.0.1` HTTP 本地跳板）：

| 方法与路径 | 鉴权与行为 |
|---|---|
| `OPTIONS /agent-media/*` | 返回精确 CORS 头（仅放行 `VCAT_SERVER_URL` Origin）及 `Access-Control-Allow-Private-Network: true` |
| `GET /agent-media/ping` | 校验 `probe_ticket`，毫秒级返回 `{ ok, node_id, storage_pool_id, mount_healthy, disk_free_bytes, active_uploads, max_concurrent_uploads }` |
| `POST /agent-media/probe` | 校验 `probe_ticket`，限流接收 ≤ 1 MB 测速流直接丢弃不落盘（仅冷启动无历史数据时触发） |
| `POST /agent-media/upload` | 承接**浏览器直传**；校验 `upload_ticket`、魔数与大小上限；支持整文件流式与分片断点续传；支持同 SHA-256 硬链接秒传；按临时名原子落盘到 `<mount_root>/<asset_id>_<sha12><ext>`；返回本节点 `upload_key` 签名的 `commit_receipt` |
| `POST /agent-media/replicate` | 承接 **Agent → Agent 主动直推（Push）**；校验目标节点 `upload_ticket`、流式写盘与 SHA-256 校验，落盘并返回签名 `commit_receipt` |
| `GET /agent-media/assets/{asset_id}` | 承接 **Agent ← Agent 主动直拉（Pull）** 与 **浏览器直连下载核对**；校验一次性 `read_ticket` 与目录白名单，支持 `Range` 头流式输出 |
| `POST /agent-media/lan-forward` | **仅绑定 `127.0.0.1:18900`（Phase 1 标配）**：当 Web 为 `https://` 且提交者本机装有 Agent 时，承接本机浏览器上传并在局域网内零公网带宽高速流式转发给最快的局域网目标 Agent |

---

## 8. 安全与可靠性设计

1. **防伪造本地路径与路径穿越**：
   - 前端无法自造 `relative_path` 或 `local_path` 写入数据库，服务端仅认由目标 Agent 使用独立 `upload_key` 签名的 `commit_receipt`；
   - `relative_path` 严格限制为单层规范文件名（禁止 `/`、`\`、`..`），Agent 读写与传小V猫前三重校验 `Path(p).resolve().is_relative_to(mount_root)`，严禁符号链接逃逸。
2. **局域网/公网媒体端口零信任与单机证书隔离**：
   - 除合法 CORS 预检外，`:18900` 所有端点均强制校验服务端签发的短时效 HMAC 票据（上传 15 分钟、读 5 分钟、探活 2 分钟），未持票直接 `401`；
   - 独立 `upload_key` 与主 `node_secret`、`VCAT_MCP_TOKEN` 彻底隔离；托管 TLS 证书按单机子域签发，节点吊销即失效，绝不跨机共享通配符私钥。
3. **流式原子写盘与并发限流**：
   - 固定 1 MB 流式缓冲，写入 `.<asset_id>.<node_id>.<nonce>.part` 临时文件后 `fsync` + 原子 `os.replace`，中断或超限立刻清理；
   - 单 Agent 限制并发上传数（默认 4），避免拖慢本机小V猫进程。
4. **内容寻址去重与受控回收**：
   - 同 SHA-256 视频在同一存储池内硬链接复用物理文件；服务端 GC 仅在无任何活跃资产引用且超保留期后下发物理删除。
5. **发布风控底线不变**：
   - `SUBMITTING` 租约、`idempotency_key`、`UNKNOWN` 核对禁盲目重试、每日 3 条限额、切号防串号拦截全部保持 100% 不变。

---

## 9. 前端交互与运维体验改造

1. **「系统设置 → 发布执行器」（`SettingsPage.tsx`）**：
   - 新增「媒体上传与存储策略」配置卡：
     - 模式开关：`默认服务器模式` / `Agent 直传模式`；
     - 分流策略：`按类型分流（图片存服务器、视频走 Agent）` / `按大小阈值分流（> N MB 走 Agent）` / `类型 + 大小组合`；
     - 局域网优先开关、热备副本数 `K`、同步策略、本地副本优先执行开关、缓存有效期与不可直连兜底策略。
2. **「拍摄上传」页（`Assets.tsx`）**：
   - 顶部展示当前策略摘要（如 `Agent 直传模式 · 图片存服务器 / 视频直传 Agent · 命中办公室局域网缓存 · 热备 2 份`）；
   - 上传进度按单文件分流结果清晰反馈：封面图秒传服务器；视频显示 `已秒选最快节点「办公室Mac」(局域网 · 88 MB/s) → 上传中 65% → 已就绪（Agent 间直连热备 1/2 → 2/2）`；
   - 「已关联媒体资产」表增加「存储与热备状态」列（如 `服务器` / `Agent 热备 2/2` / `副本不足 1/2` + `补齐热备` 按钮；Agent 资产「下载核对」走直连票据下载）。
3. **「执行节点实时状态」（`ExecutorNodesPanel.tsx`）与安装脚本（`agent_installer.py`）**：
   - 节点表新增「媒体直传与 HTTPS 状态」（端口、HTTPS/跳板就绪态、剩余磁盘）与「互联拓扑状态」（如 `可直连 2/2 节点` + 一键重测按钮）；
   - 一键部署脚本生成 `vcat_agent.env` 时自动填入 `VCAT_UPLOAD_ENABLED=1`、`VCAT_UPLOAD_PORT=18900`、`VCAT_ASSET_STORAGE_DIR` 与 `VCAT_LAN_ZONE`，并输出局域网防火墙放行指引（全程普通用户态即可运行）。

---

## 10. 分阶段实施路线与验收标准

### 阶段拆分

- **Phase 1（核心闭环 MVP — 含长期 HTTPS 原生兼容与类型/大小分流）**：
  - 后端：`media_storage` 配置（含 `by_type` / `by_size` / `type_and_size` 分流）、`asset_replicas`（预留 `storage_pool_id` + `relative_path`）/ `network_route_cache` 表与 `executor_nodes` 扩展列、`upload-plan` / `commit`、独立 `upload_key` 签发、`MediaRef` 升级为本机路径优先、`republish_attempt` 兼容；
  - Agent：`managed_assets/` 持久化目录隔离、`:18900` 媒体服务（`ping`/`probe`/`upload` 流式原子落盘 + 票据验签 + 回执签名）、**`127.0.0.1:18900/agent-media/lan-forward` 本机跳板 + 标准库 TLS 证书支持**、启动/变更预画像上报、发布/推草稿命中 `local_path` 零下载执行；
  - 前端：系统设置新增分流与存储配置区、`Assets.tsx` 按 `resolved_mode` 自动分流并实现「网络指纹快路径 + 慢路径测速降级」直传与副本状态展示。
- **Phase 2（纯用户态 Agent 间直连热备与本地优先调度）**：
  - `node_link_metrics` 互联拓扑预探测与 `asset_replication_jobs` 调度；
  - 纯用户态 HTTP **Push / Pull 双向自适应直连热备**（LAN / 单边可达入口 + 浏览器辅助多传，服务器 0 视频流量）；
  - 发布与媒体预处理实现 **「可执行节点 ∩ 本地副本节点」交集优先调度** + 未命中时 Agent 间直连补拉 + 新节点上线自动补齐副本；
  - 资产下载核对直连票据、删除资产与服务端驱动 GC。
- **Phase 3（大文件体验加固与按需扩展能力）**：
  - 分片断点续传 + 同 SHA-256 秒传；
  - 服务端自动化 ACME DNS-01 单机子域 TLS 证书托管与动态局域网 A 记录解析；
  - **按需扩展 A（跨地双端 NAT）**：复用 `agent_installer.py` 分 OS 打包附带纯用户态静态单文件 P2P 打洞传输器（WebRTC/QUIC ICE，零管理员权限、零虚拟网卡），及对称 NAT 独立外部临时对象存储/TURN 隔离选项；
  - **按需扩展 B（局域网共享 NAS/SMB）**：在已预留的 `storage_pool_id` 模型上增量开启 `VCAT_SHARED_POOL_ID`、挂载探活、单 Leader GC 与 `stage_to_local_before_mcp` 保护。

### 核心验收场景

1. **双模式与分流策略零回归**：
   - 默认 `server` 模式所有既有测试零回归；
   - `agent` 模式下验证 `by_type`（图片落服务器且公众号草稿箱正常、视频直传 Agent）、`by_size`（按阈值如 10 MB 自动分流）与 `type_and_size` 均精准生效，且历史 `server` 资产发布不受影响。
2. **长期 HTTPS 局域网直传验收**：
   - 在 `https://` 站点下，验证「本机 Agent `127.0.0.1` 跳板转推同局域网最快 Agent」与「纯浏览器直连节点 HTTPS 域名（解析为局域网 IP）」两种路径均无 Mixed Content 拦截、服务器 0 视频流量。
3. **极速选路与切网不误用**：
   - 同网络第 2 次上传命中 `net_fingerprint` 快路径，上传前探测耗时 < 100 ms；
   - 笔记本从办公室局域网切到外网/回家后指纹变化，旧内网缓存自动失效并正确切至外网路由。
4. **纯用户态 Agent 间直连热备验证**：
   - 配置 `hot_standby_replicas = 2`，普通非管理员权限运行 Agent，验证局域网直连、单边可达 Push、单边可达 Pull 均直接完成热备，且获客空间服务器视频流量为 0。
5. **发布/推草稿箱本地优先与本机路径验证**：
   - 目标账号在多台小V猫可用且其中 1 台本地已有副本时，发布/推草稿箱自动路由到该本地有副本的 Agent，直接传入本机绝对路径（0 下载）；
   - 草稿搁置超过 7 天后执行 `vcat_publish_draft`，`managed_assets/` 文件完好无损；
   - 目标账号唯一绑定在无副本节点时，自动通过 Agent 间直连补拉落盘后执行，并登记新副本。

---

## 11. 纯 Linux 模拟与多网络仿真测试方案（含环境与资源需求）

由于真实多局域网、跨 NAT、快慢带宽差异与长期 HTTPS 混合内容环境难以用多台物理办公机手工复现，本方案提供一套 **100% 纯 Linux 可运行、零 Windows 依赖、单宿主机即可一键拉起** 的全拓扑自动化仿真测试体系。

### 11.1 Linux 原生支持与无桌面小V猫仿真（Mock MCP）

1. **`vcat_agent.py` 原生全功能支持 Linux**：
   - `executor/vcat_agent.py` 基于纯 Python 3.12 标准库 + `httpx`，已原生支持 Linux（`linux_x64` / `linux_arm64`，`fcntl` 文件锁、`systemd --user` 或容器前台运行），本次新增的 `:18900` 媒体直传服务、流式写盘、TLS 监听与 Agent 间 Push/Pull 全部采用标准库实现，**在 Linux 容器与服务器上 100% 原生运行**。
   - Windows 特有的路径分隔符（`\`）与文件锁兼容逻辑，在 `pytest` 单元测试中通过 `PureWindowsPath` 路径翻译单测覆盖，无需准备 Windows 服务器。
2. **容器内嵌 Mock 渠道推广器服务（`executor/mock_vcat_mcp.py`）**：
   - Linux 容器无法运行小V猫桌面 GUI，因此在每个测试 Agent 容器内同机伴生运行一个轻量 Mock MCP 服务（监听 `127.0.0.1:3199/mcp`，并生成对应的模拟 `~/.vcat/local.config` 与只读 `vcat.db`）。
   - **真路径硬校验**：当 `vcat_agent.py` 调用 `vcat_create_draft` 或 `vcat_create_publish_task` 时，Mock MCP 会**真实检查传入的 `videoPath` / `cover` 是否为容器本机存在的合法绝对路径、是否位于 `managed_assets/` 内、扩展名是否合法且文件 SHA-256 与原视频完全一致**，并支持 `vcat_list_drafts` / `vcat_publish_draft` / `vcat_list_publish_tasks` 回读对账，以及模拟多机同账号登录、切号、掉线、超 7 天清理等异常场景。

### 11.2 四层测试金字塔

| 测试层级 | 运行方式 | 覆盖重点 | 耗时 |
|---|---|---|---|
| **L1 · 单元与协议集成测试** | `pytest`（无需 Docker） | 分流规则（`by_type`/`by_size`/`type_and_size`）、HMAC 票据/防伪造路径/防路径穿越、`net_fingerprint` 切网失效、热备选址与 `E ∩ R` 本地优先路由、`republish_attempt` 兼容、公众号封面、7 天缓存清理隔离 `managed_assets/`、`PureWindowsPath` 跨 OS 路径 | 秒级 |
| **L2 · 单机多网络 Docker Compose 全拓扑仿真（核心）** | 1 台 Linux 宿主机 + Docker Compose + Playwright Chromium + `tc netem` + `iptables` NAT + CoreDNS + 本地测试 CA | **100% 真实浏览器 + 真实 HTTPS + 真实多子网/双 NAT + 真实限速延迟 + 真实零服务器视频流量断言**，自动化覆盖下述 S1–S10 全部网络与业务场景 | 2–5 分钟 |
| **L3 · 准生产双机跨真实网络验证（可选）** | 1 台公网 Linux 服务器 + 1 台办公室/家庭内网 Linux 主机 | 验证真实公网宽带、真实路由器 NAT 与真实手机/笔记本切网体验 | 按需 |
| **L4 · 真实小V猫桌面端最终冒烟** | 任意 1 台装有真实小V猫客户端的电脑 | 仅需 1 次端到端验收：Agent 直传视频 → `vcat_create_draft` → `vcat_publish_draft`，确认真实小V猫桌面客户端接受 `managed_assets/` 本地路径 | 5 分钟 |

### 11.3 L2 单机 Docker Compose 多网络全拓扑仿真架构

在单台 Linux 宿主机上通过 `tests/network_sim/docker-compose.yml` 构建 **3 个隔离虚拟网络 + 2 台软 NAT 路由器 + 4 台差异化 Linux Agent + 真实 HTTPS 反向代理与 CoreDNS + Playwright 真实浏览器容器**：

```mermaid
flowchart TB
    subgraph WAN["模拟公网 wan-net (10.200.0.0/24)"]
        DNS["CoreDNS (10.200.0.53)\nacq.test -> 10.200.0.10\nnode-*.agent.acq.test -> 各机局域网IP"]
        SRV["acq-server + Caddy HTTPS (10.200.0.10)\nhttps://acq.test (测试CA签发)\n挂载字节统计器断言视频流量=0"]
        AG_WAN["agent-wan (10.200.0.20)\n公网可达 Agent + Mock MCP\ntc 限速 10 Mbps / 延迟 40ms"]
    end

    NAT1["nat-office (Alpine iptables MASQUERADE)\n模拟办公室路由器 NAT"]
    NAT2["nat-home (Alpine iptables MASQUERADE)\n模拟家庭独立路由器 NAT (不同出口IP)"]

    subgraph OFFICE["模拟办公室局域网 lan-office (192.168.50.0/24)"]
        AG_FAST["agent-lan-fast (192.168.50.11)\n高速局域网 Agent + Mock MCP\n500 Mbps / 延迟 1ms / 独立TLS"]
        AG_SLOW["agent-lan-slow (192.168.50.12)\n慢速 Wi-Fi Agent + Mock MCP\ntc 限速 5 Mbps / 延迟 8ms"]
        BR_OFF["browser-office (Playwright Chromium)\n信任测试CA + 可选同容器 127.0.0.1 跳板"]
    end

    subgraph HOME["模拟回家/异地局域网 lan-home (192.168.60.0/24)"]
        AG_HOME["agent-home-nat (192.168.60.11)\n独立 NAT 后 Agent + Mock MCP\n无公网入站端口"]
        BR_HOME["browser-home (Playwright Chromium)\n或动态把 browser-office 切网到 lan-home"]
    end

    OFFICE --- NAT1
    NAT1 --- WAN
    HOME --- NAT2
    NAT2 --- WAN
```

### 11.4 自动化仿真用例矩阵（S1–S10）

| 编号 | 仿真场景 | 模拟手段 | 核心自动化断言 |
|---|---|---|---|
| **S1** | **局域网优先** | `browser-office` 提交 30 MB 视频，`agent-lan-fast`、`agent-lan-slow`、`agent-wan` 均在线 | 100% 选中 `lan-office` 节点，绝不选 `agent-wan` |
| **S2** | **多节点测速择优与动态降速切换** | `agent-lan-fast` (500 Mbps) vs `agent-lan-slow` (5 Mbps)；随后用 `tc` 将 `agent-lan-fast` 限速到 2 Mbps | 首次测速选中 `agent-lan-fast`；降速后触发慢速复检自动切换至 `agent-lan-slow` |
| **S3** | **极速快路径 + 带笔记本回家切网防误用** | ① `browser-office` 连续上传第 2 条视频；② 保留同一浏览器 `localStorage`，用 `docker network` 将其从 `lan-office` 切到 `lan-home` 再上传 | ① 第 2 次上传命中 `net_fingerprint` 快路径，上传前探测 < 100 ms 且无 `/probe` 请求；② 切网后指纹立刻变化，不卡死在 `192.168.50.11`，自动切换至 `agent-home-nat` 或 `agent-wan` |
| **S4** | **长期 HTTPS Mixed Content 双通道直传** | Playwright 保持严格默认安全策略访问 `https://acq.test`：① 纯浏览器直连 `https://node-lan-fast.agent.acq.test:18900`；② 无局域网证书时走同容器 `http://127.0.0.1:18900/agent-media/lan-forward` | 浏览器控制台 0 条 Mixed Content / CORS / PNA 报错，视频完整落盘至目标 Agent |
| **S5** | **服务器零视频流量硬断言** | 上传 50 MB 视频 + 2 副本热备 + 推草稿箱/发布全流程，读取 `acq-server` 容器 `/proc/net/dev` 及 FastAPI 路由字节计数 | `acq-server` 总收发流量 < 200 KB（仅 JSON 控制面），**视频数据流量严格为 0 字节** |
| **S6** | **Agent ↔ Agent 四种拓扑热备** | ① LAN 直连（`lan-fast → lan-slow`）；② 单边公网 Push（`lan-fast → wan`）；③ 单边公网 Pull（`wan → home-nat`）；④ 双端严格 NAT（`lan-fast ↔ home-nat`） | ①②③ 均自动选对方向零服务器流量完成热备；④ 准确标记 `unreachable_peer` 且**不产生经 `acq-server` 的视频转发流量** |
| **S7** | **在线节点不足与上线自动自愈** | 配置 `K=2`，先停止 `agent-lan-slow` 上传视频，再执行 `docker compose start agent-lan-slow` | 初始资产标 `1/2 under_replicated`；节点拉起后 `publish_worker` 自动完成热备至 `2/2 ready` |
| **S8** | **发布/推草稿本地副本优先（`E ∩ R`）与本机路径** | ① `agent-lan-fast` 与 `agent-wan` 均登录同账号 `dy_001`，视频仅存 `agent-lan-fast`；② 账号 `xhs_001` 仅登录在无副本的 `agent-wan` | ① 优先路由 `agent-lan-fast` 零下载执行，Mock MCP 断言 `videoPath` 精确为 `/var/lib/vcat-agent/managed_assets/...` 且 SHA-256 匹配；② 自动由 `agent-lan-fast` Push 补拉给 `agent-wan` 后以本机路径发布成功 |
| **S9** | **类型/大小分流与公众号兼容** | 分别配置 `by_type` 与 `by_size (10 MB)` 上传 500 KB PNG 封面、5 MB 小视频、30 MB 大视频 | 封面与小视频按规则落 `acq-server:.data/assets/` 且公众号草稿正常；大视频直传 Agent |
| **S10** | **容灾、7 天隔离、满盘保护与 GC** | ① 倒退文件 `mtime` 10 天执行 `cleanup_media_cache`；② 给某 Agent 挂 100 MB `tmpfs` 模拟满盘；③ 删除资产 | ① `managed_assets/` 完好，`vcat_publish_draft` 通过；② 自动绕开满盘节点；③ 服务端下发 GC 清除全部副本物理文件 |

### 11.5 向您提出的测试环境与资源需求清单

**全部测试均可基于您能提供的 Linux 服务器 / 容器完成，不需要任何 Windows 机器。** 按投入最小化分为「基础必备（足以测完 95%+ 场景）」与「可选进阶」两档：

| 档位 | 所需资源 | 最低规格 | 软件与权限要求 | 可覆盖的验证范围 |
|---|---|---|---|---|
| **基础必备（推荐先提供此项）** | **1 台 Linux 宿主机 / 云服务器**（Ubuntu 22.04+ 或 Debian 12，x86_64 或 arm64） | **4 vCPU / 8 GB 内存 / 40 GB 磁盘** | 已安装 Docker Engine 24+ 与 Docker Compose v2；允许仿真容器使用标准 `NET_ADMIN` 能力（仅限测试容器内部执行 `tc` 限速与 `iptables` NAT，不改动宿主机任何网络配置） | **完整跑通 L1 + L2（S1–S10 全部 10 类复杂网络拓扑、HTTPS、双 NAT、热备与零服务器流量自动化回归）** |
| **可选进阶（准生产真网验证）** | 额外 **1 台公网 Linux 服务器** + **1 台内网 Linux 主机** + **1 个可控测试子域名（含 DNS API Token）** | 公网机 2C4G；内网机 2C4G | 公网机开放 443 端口；测试子域名用于验证 Phase 3 的 ACME DNS-01 自动签发单机局域网 HTTPS 证书与真实手机/笔记本跨网切换 | L3 真实公网 + 真实办公室 Wi-Fi / 4G 热点切网 + 自动 ACME 证书全链路验收 |
| **终验冒烟（上线前 1 次）** | 您现有的任意 1 台已装小V猫客户端的办公电脑（macOS 或 Windows 均可） | 现有机器即可 | 无需额外服务器 | L4 真实小V猫 1 次草稿与转发布契约冒烟 |

---

## 12. 已确认架构决策基线

| 决策项 | 已确认结论 | 设计落点 |
|---|---|---|
| **局域网多小V猫部署与存储形态** | 1 台小V猫配 1 个本机 Agent；当前不假设用户有 NAS/共享盘，Phase 1–2 专注**各 Agent 独立本地盘**，数据模型预留共享存储池扩展空间 | DB 预留 `storage_pool_id`（默认 `local:<node_id>`）+ `relative_path`，Phase 3 按需低成本启用共享盘 |
| **Web 访问协议形态** | 长期必定走 **HTTPS** | Phase 1 原生落地 `127.0.0.1` 本机跳板 + Agent 标准库 TLS，Phase 3 补齐 ACME DNS-01 单机子域证书自动托管 |
| **跨地双端 NAT 直连策略** | 仅往用户机器装普通用户态 Agent，追求**实施最简、环境影响最小**（不依赖需管理员权限的虚拟网卡组网软件） | Phase 1–2 采用纯用户态 HTTP `LAN + Push/Pull 双向自适应 + 浏览器辅助`；Phase 3 按需附带零特权单文件用户态 P2P 打洞器，绝不压垮主服务器 |
| **文件分流策略** | 同时支持**按类型分流**（默认图片走 `server`、视频走 `agent`）与**按大小阈值分流**（大于阈值走 `agent`） | `media_storage.routing_policy` + `agent_size_threshold_mb`，由 `upload-plan` 统一逐文件判定 `resolved_mode` |
| **测试与验证形态** | **纯 Linux 服务器/容器全链路仿真验证**，不依赖 Windows 测试机 | `vcat_agent.py` 原生支持 Linux + 配套无桌面 `mock_vcat_mcp.py` + 单台 Linux 宿主机 Docker Compose 多网络（双 NAT / `tc` 限速 / CoreDNS HTTPS / Playwright）一键全自动仿真 |
