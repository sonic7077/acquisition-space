---
name: skill-onboarding-importer
description: 获客空间平台专用 Skill 导入与厚客户端工具栈标准化决策助手。在接入新 Skill、合并老 Skill 或评估某 Skill 所需工具是否复用现有厚客户端标准工具时触发。
---

# 获客空间 Skill 导入与工具栈决策规范

本 Skill 用于在 AI 对话中规范地完成新 Skill 接入评估、厚客户端工具复用判断、效果保底把关与台账登记，避免同类工具在厚客户端无序膨胀，同时防止为了省工具而静默牺牲生成效果。

## 铁律红线

1. **绝不自动回落服务器重渲染**：视频/多页截图等高 CPU/内存渲染任务禁止设计「厚客户端离线/失败自动静默回落服务器」逻辑，避免把线上服务器打挂；页面仅可保留显式手动切换的过渡入口。
2. **绝不在用户使用时在线下载/现打工具包，工具包统一托管于 COS**：所有厚客户端运行工具包必须提前按目标平台（`macos_arm64`、`macos_x64`、`windows_x64`、`noarch`）预构建并上传至腾讯云 COS（服务器磁盘不保留大体积包，仅保留轻量元数据清单）。
3. **绝不静默降级效果**：一旦替换工具可能导致视觉、动效、音频、排版或字形效果缩水，严禁自动拍板替换，必须停下来呈现成本对比给操作者做人工决策。
4. **不破坏原始上游 Skill**：保留 `skills/`、`skills_upstream/`、`scripts/*_upstream/` 原始文件作为单一真源，仅在适配层接入与同步。

## 标准执行步骤

### Step 1：拉取三张工具台账（数据依据 + COS 制品就绪度）

首先查询平台接口（或本地数据库）：

- `GET /api/admin/local-workshop/tool-landscape`

接口返回四部分实时数据：
1. **`client_tools`（表 1 · 厚客户端已支持工具台账）**：包含 `tool_id`、`domain`、`pack_id`、`size_mb_estimate`、`supported_os`、`min_agent_version`、`replaces_aliases`、`status`。
2. **`skill_demands`（表 2 · 全站 Skill 工具需求台账）**：包含每个 Skill 的 `execution_mode`、`required_tools` 与备注。
3. **`tool_cos_artifacts` & `cos_coverage_summary`（表 3 · 工具 COS/OSS 制品台账）**：按 `pack_id × version × platform` 记录每个工具包在 COS 的 `cos_object_key`、`sha256`、`size_mb` 与就绪态（`ready` / `missing` / `outdated`）。
4. **`domain_summary`（按领域聚合的需求热度与缺口）**：每个工具领域下当前有多少 Skill 使用、哪些工具尚未被厚客户端支持。

### Step 2：拆解目标 Skill 的三层依赖

通读目标 Skill 的 `SKILL.md` 及配套脚本，把依赖清晰拆成三层：

1. **云端大脑层（留在服务器）**：Prompt、写作规则、大纲/分镜编排、知识库检索、云端 AI 生图/TTS/数字人 API 调用。
   - 若目标 Skill **仅有云端大脑层**（例如纯文案写作、公众号 HTML 排版、云端生图），直接定性为 `execution_mode = "cloud_only"`，**零客户端工具依赖**，跳过 Step 3，直接走 Step 4 完成导入与表 2 登记。
2. **基础执行工具层（应尽量标准化复用表 1）**：浏览器截图/无头渲染（统一对齐 `browser.chromium_cdp`）、音视频处理与编码（统一对齐 `media.ffmpeg`）、本地语音转写/对齐（统一对齐 `asr.whisper_cpp`）、中文字体（统一对齐 `fonts.cjk` / `fonts.web`）、基础图像处理（统一对齐 `image.pillow`）。
3. **专属灵魂层（不可盲目替代的渲染逻辑/资产）**：如自定义像素精灵动画引擎（`pack-pixel-jaycen`）、特定矢量/信息图 HTML+JS 舞台协议等。

### Step 3：工具复用匹配与「效果 vs 工具成本」人工决策门禁

逐一核对目标 Skill 的每个本地工具需求是否在表 1 中已有等效 `active` 工具：

- **情况 A（完全命中表 1 且无效果损失）**：
  - 例如原 Skill 写 Playwright/Puppeteer，可直接对接 `browser.chromium_cdp` 且帧率/样式 100% 等价；原 Skill 写 moviepy/PyAV，可直接对接 `media.ffmpeg` 且画质无损。
  - 无需打断人工，直接进入 Step 4 完成导入并登记表 2。

- **情况 B（缺少工具，或强行换用表 1 工具会导致效果下降）**：
  - **立即暂停导入！** 不得私自降级，也不得擅自往客户端硬塞大依赖。
  - 结合 `domain_summary` 的同领域全站需求数据，向操作者输出以下**两栏成本对比决策卡**，等待操作者二选一拍板：

  | 决策维度 | 选项 A：保留原工具（扩充厚客户端工具栈） | 选项 B：改用现有工具（保持客户端精简） |
  | --- | --- | --- |
  | **核心成本类型** | 安装/打包/跨平台维护成本 | 功能性与生成效果折中成本 |
  | **体积与部署代价** | 预计新增安装包/资源包体积（MB）、是否支持 macOS + Windows、是否需要额外可执行文件或运行库 | 0 新增体积，直接复用表 1 现有工具 `<tool_id>` |
  | **生成效果影响** | 100% 保留原始画质/动效/音频/排版效果 | 明确逐条列出具体缩水点（如动画退化、字形变化、布局简化、交互缺失）及降级程度 |
  | **表 2 领域需求依据** | 当前 `<domain>` 领域已有 N 个 Skill 需要该能力（附具体 Skill 列表） | 若未来同类 Skill 增多，仍可能需补齐该底座 |

  - **若操作者选择选项 A（保效果 · 增工具）**：
    1. 写入表 1（`PUT /api/admin/local-workshop/tool-landscape/tools/{tool_id}`，先标为 `planned` 或随代码实现后标为 `active`）；
    2. 写入表 2（`PUT /api/admin/local-workshop/tool-landscape/skills/{skill_id}`，记录决策理由）；
    3. 补齐对应的轻量工具包（如 `noarch` 灵魂包）或客户端原子能力后，再正式上架该 Skill。
  - **若操作者选择选项 B（接受折中 · 减工具）**：
    1. 将操作者的确认结论与可接受的效果边界记录到表 2 `notes` / `decision_record` 中；
    2. 按现有标准工具完成适配与真机验证后再上架。

### Step 4：落地登记与验证

1. 在 `backend/app/local_workshop/studio.py` 注册 Skill 元数据与编译/执行入口（与老引擎共用单一真源，不复制第二套实现）。
2. 调用 `PUT /api/admin/local-workshop/tool-landscape/skills/{skill_id}` 将真实工具需求写入表 2。
3. 补齐自动化回归测试并完成真机试跑验收，确保服务端与厚客户端职责清晰、无自动回落服务器重渲染。
