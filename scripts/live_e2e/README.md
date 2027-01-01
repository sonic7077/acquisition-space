# 厚客户端全量 Skills 业务验收脚本（手动执行，不纳入 `full_test`）

`scripts/live_e2e/thick_client_live_showcase.mjs` 是面向线上 / 预发真实环境的端到端页面验收脚本：

- **测试隔离**：位于 `scripts/live_e2e/`，不在 `backend/tests/` 与 `frontend/tests/` 内，不会被任何 CI 或治理全量测试（`full_test`）自动触发。
- **纯页面触发**：仅通过真实 UI 点击完成登录、厚客户端节点体检、视频/图文 Skills 触发与轮询。
- **分段耗时拆解**：旁路监听页面接口响应，自动统计「服务端耗时」与「厚客户端耗时」。
- **一键输出 HTML 演示报告**：执行完成后在 `--out-dir` 目录下生成单文件自包含 `thick_client_live_report.html`（内嵌高清截图、大图灯箱与耗时汇总表）和 `results.json`。

## 使用方法

```bash
node scripts/live_e2e/thick_client_live_showcase.mjs \
  --base-url https://82.157.63.101:18444 \
  --creds /Users/kunnie/program/itest-knowledge/registry/private/local.json \
  --account niekun \
  --out-dir /tmp/thick_client_e2e_report \
  --mode fast
```

### 常用参数

| 参数 | 说明 | 默认值 |
|---|---|---|
| `--base-url` | 目标获客空间环境地址 | `https://82.157.63.101:18444` |
| `--creds` | 本机私密凭据 JSON 路径（仅内存读取，绝不写入日志或报告） | `/Users/kunnie/program/itest-knowledge/registry/private/local.json` |
| `--account` | 账号标识（读取 `acquisition_space_prod_<account>_username/password`） | `niekun` |
| `--out-dir` | 截图与 HTML 报告输出目录 | `./live_e2e_report` |
| `--local-port` | 本机厚客户端网关端口（自动放行本地回环预览） | `18899` |
| `--headed` | 开启有头浏览器实时观察页面操作 | 关闭（无头） |
