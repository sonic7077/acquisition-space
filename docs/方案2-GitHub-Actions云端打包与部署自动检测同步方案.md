# 方案 2：GitHub Actions 云端三端自动打包与部署变动检测同步方案

## 1. 背景与目标

当前线上服务（`acquisition-space-prod`，Ubuntu `Linux x86_64`）无法在宿主机本地编译 macOS `.pkg` 与 Windows `.exe` 安装包，导致代码部署后 `/var/lib/acquisition-space/agent-installers/` 缺少安装包文件，页面提示「当前服务端尚未上传 `AcquisitionAgent-macOS-arm64.pkg`」。

本方案落地 **方案 2（GitHub Actions 云端自动构建 + 部署阶段自动变动检测与同步）**，实现：
1. **变动才打包**：仅当客户端相关源码发生变更（或线上缺包）时触发云端三端打包；普通后端/前端改动零额外耗时；
2. **三端全覆盖**：一次构建同时产出 `macos_arm64`（`.pkg`）、`macos_x64`（`.pkg`）与 `windows_x64`（`.exe`）及统一 `manifest.json`；
3. **部署自动闭环**：在研发治理「部署」流程中自动完成检测、按需触发打包、SHA-256 校验、SSH 原子落盘到线上 `/var/lib/acquisition-space/agent-installers/`（免重启生效），并提供独立脚本支持随时单独补同步。

---

## 2. 涉及项目与改动边界

| 仓库 | 涉及文件 | 职责 |
| --- | --- | --- |
| `acquisition-space` | `.github/workflows/build-agent-installers.yml` | 监听 `main` 分支 `executor/**` 变动自动构建三端包、写入 `source_hash`、发布至滚动 Release `agent-installers-latest` |
| `acquisition-space` | `executor/packaging/installer.iss`、`executor/packaging/build_windows.ps1` | 保障 Windows 中文安装向导 UTF-8 BOM 编码及 Inno Setup 缺失兜底 |
| `acquisition-space` | `scripts/sync_agent_installers.py`（新增） | 独立 CLI 工具：计算源码指纹、检查线上状态、按需触发/等待 GitHub Actions、校验 SHA-256 并通过 SSH 原子同步到服务器 |
| `itest-knowledge` | `scripts/ai_coding/providers/deploy_providers.py` | 在 `AcquisitionSpaceJenkinsDeployProvider`（仅 `acquisition-space-prod-web`）中接入变动检测、与 Jenkins 并行触发构建、部署后拉取同步与结果回写 |
| `itest-knowledge` | `scripts/ai_coding/tests/test_governance_project_groups_and_providers.py` | 新增无变动跳过、命中变动触发并同步、构建超时降级不回滚 Web 的单元测试 |

---

## 3. 核心设计

### 3.1 变动检测指纹（单一真源：`source_hash`）

只追踪真正影响客户端安装包产物的路径白名单：
- `executor/vcat_agent.py`
- `executor/desktop_app.py`
- `executor/packaging/**`

确定性指纹算法（GitHub Actions 与本地部署侧共享同一算法）：
1. 读取指定提交 `<commit>` 下白名单路径对应的全部 Git blob（按路径字典序排列）；
2. 按 `"{path}:{blob_sha}"` 逐行拼接后计算 `sha256(...).hexdigest()[:16]` 作为 `source_hash`；
3. 写入 `manifest.json` 顶层字段：

```json
{
  "version": "3.1.0",
  "source_hash": "a1b2c3d4e5f60718",
  "source_commit": "f7b2f4daafcff15c4570efd7ffeaa3c69315be5a",
  "built_at": "2026-12-08T14:30:00Z",
  "installers": {
    "macos_arm64": { "filename": "AcquisitionAgent-macOS-arm64.pkg", "version": "3.1.0", "size_bytes": 17095173, "sha256": "..." },
    "macos_x64": { "filename": "AcquisitionAgent-macOS-x64.pkg", "version": "3.1.0", "size_bytes": 17500000, "sha256": "..." },
    "windows_x64": { "filename": "AcquisitionAgent-Windows-x64-Setup.exe", "version": "3.1.0", "size_bytes": 18200000, "sha256": "..." }
  }
}
```

> 效果：修改 `backend/`、`frontend/`、`docs/` 时 `source_hash` 完全不变；修改 `executor/vcat_agent.py`、`executor/desktop_app.py` 或 `executor/packaging/**` 任一字节时 `source_hash` 立即变更。

### 3.2 GitHub Actions 云端自动打包流水线

改造 `.github/workflows/build-agent-installers.yml`：
- **双触发模式**：
  - `push` 到 `main` 且命中上述 `paths` 白名单时**自动开跑**（通常在「提交代码」合入 `main` 后就已提前开始云端编译）；
  - 保留 `workflow_dispatch`（供部署流程发现线上缺包或首次初始化时按需触发）。
- **并发控制**：配置 `concurrency: { group: agent-installers-${{ github.ref }}, cancel-in-progress: true }`，避免连续提交浪费云端构建。
- **三端并行构建**：
  - `macos-14` → `AcquisitionAgent-macOS-arm64.pkg`
  - `macos-15-intel` → `AcquisitionAgent-macOS-x64.pkg`
  - `windows-latest` → `AcquisitionAgent-Windows-x64-Setup.exe`（补齐 `iscc` 缺失时自动 `choco install innosetup` 兜底，且 `installer.iss` 使用 UTF-8 BOM 防止中文界面乱码）
- **合并与发布（`merge-manifest`）**：
  - 计算 `source_hash`、`source_commit`、`built_at` 写入 `bundle/manifest.json`；
  - 保留 `actions/upload-artifact@v4` 上传 `acquisition-agent-installers-bundle`；
  - 声明 `permissions: contents: write`，通过 `gh release` 创建/覆盖更新滚动 Release（tag：`agent-installers-latest`），附带 3 个安装包和 `manifest.json`。

### 3.3 部署阶段自动检测、并行触发与原子同步

```mermaid
flowchart TD
    A["触发 acquisition-space-prod-web 部署"] --> B["计算目标 commit 的 expected_source_hash"]
    B --> C["SSH 检查线上 manifest.json 与三端文件完整性"]
    C -->|source_hash 一致且三端齐全| D["标记 up_to_date（跳过打包与上传）"]
    C -->|有变动或线上缺包| E["检查 Release / Actions 是否已有匹配构建"]
    E -->|Release 已匹配| F["无需触发，等待部署后直接拉取"]
    E -->|构建进行中| G["记录 run_id，与 Jenkins 部署并行"]
    E -->|无匹配构建| H["立即触发 gh workflow run（与 Jenkins 并行）"]
    D --> I["执行 Jenkins 主服务部署与验活"]
    F --> I
    G --> I
    H --> I
    I --> J{"是否需要同步安装包？"}
    J -->|否| K["部署完成"]
    J -->|是| L["等待云端构建完成（超时可配置，默认 480s）"]
    L -->|成功| M["gh release download -> 校验 SHA-256 与 source_hash"]
    M --> N["SSH 上传至临时目录 -> 原子切换 /var/lib/acquisition-space/agent-installers/"]
    N --> O["属主设为 acquisition-space:acquisition-space（免重启生效）"]
    O --> P["校验线上 /api/ops/agent/deploy-config 三端 available=true"]
    L -->|超时或云端失败| Q["不回滚 Web 主服务；记录 building_async/failed 与 Actions 链接，支持后续重跑同步脚本"]
```

关键细节：
- **不阻塞 Web 上线**：先并行触发云端打包，再跑 Jenkins 主服务部署；即使云端构建超时或失败，也不影响 Web 服务正常上线，并给出可一键重试的同步命令。
- **仅 Web 服务执行**：`acquisition-space-prod-publish`（独立发布服务）自动跳过安装包同步。
- **原子替换防半截文件**：SSH 上传至 `/tmp/agent-installers-sync-<pid>` → 校验远端文件大小/完整性 → `sudo` 复制/原子替换至 `/var/lib/acquisition-space/agent-installers/` 并设置 `chown -R acquisition-space:acquisition-space` 与 `chmod 0755/0644`。
- **可独立复用**：核心逻辑抽成 `acquisition-space/scripts/sync_agent_installers.py`，`AcquisitionSpaceJenkinsDeployProvider` 调用同一套逻辑，后续也可随时单独执行补同步或强制刷新。

---

## 4. 风险与应对

| 风险 | 应对策略 |
| --- | --- |
| GitHub Actions macOS/Windows runner 排队耗时波动 | `push main` 自动提前触发 + 部署时与 Jenkins 并行跑；轮询超时（默认 480s）后降级提示异步构建中，不回滚 Web 服务 |
| 某单个平台（如 `macos-15-intel`）偶发编译失败 | `fail-fast: false` 不影响其他平台产出；同步脚本按 `manifest.json` 中实际可用平台落盘并在摘要中明确标注缺失平台 |
| 首次改造上线时 `main` 上还没有跑过 Release | 部署时自动检测线上缺包 → 触发一次 `workflow_dispatch` 完成全三端首次打包并同步到 `/var/lib/acquisition-space/agent-installers/` |
| `itest-knowledge` 治理进程存在旧代码缓存提示 | 改动 `deploy_providers.py` 后提示重载治理进程或在测试与命令行同步验证 |

---

## 5. 验收标准

1. `acquisition-space` 推入 `main` 后，GitHub Actions `Build Local Agent GUI Installers` 成功跑通 `macos_arm64`、`macos_x64`、`windows_x64` 三个任务，产出 `agent-installers-latest` Release 及带 `source_hash` 的 `manifest.json`；
2. 执行 `scripts/sync_agent_installers.py` 或研发治理「部署」后，线上 `/var/lib/acquisition-space/agent-installers/` 原子落盘三端安装包，线上页面刷新即可直接下载（原黄色「尚未上传」提示消失）；
3. 未修改 `executor/**` 再次部署时，变动检测命中 `up_to_date`，1 秒内跳过打包与下载；
4. `itest-knowledge` 治理 Provider 单测与 `acquisition-space` 同步脚本单测全部通过。
