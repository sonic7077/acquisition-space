# 纯 Linux 多网络仿真验证套件（Docker Compose）

本套件在单台 Linux Docker 宿主机（如 241 服务器）上搭建完整的跨 NAT / 多局域网 / HTTPS / 限速仿真拓扑，无需 Windows 或真实桌面客户端：

- **独立不冲突子网**（避开宿主机 `172.17–172.26`）：
  - `wan_net`: `10.200.50.0/24`（`acq-server`、`caddy-https`、`agent-wan`）
  - `lan_office`: `192.168.150.0/24`（`agent-a1` 100Mbps、`agent-a2` 20Mbps、`sim-runner-office`，经 `nat-office` 出口）
  - `lan_home`: `192.168.160.0/24`（`agent-b1`、`sim-runner-home`，经 `nat-home` 出口）
- **零外部依赖 Mock 小V猫**：每个 Agent 容器内置 `executor/mock_vcat_mcp.py`，严格校验收到的 `videoPath` 为本机 `managed_assets/` 真实文件且 SHA-256 一致。

## 一键运行与清理

```bash
# 1. 生成本地测试根 CA 与服务/Agent TLS 证书
bash tests/network_sim/generate_certs.sh

# 2. 启动多网络仿真环境（固定项目名 acq-net-sim，不影响宿主机其他容器）
docker compose -p acq-net-sim -f tests/network_sim/docker-compose.yml up -d --build

# 3. 在办公室局域网容器内运行端到端自动化验证
docker compose -p acq-net-sim -f tests/network_sim/docker-compose.yml exec -T sim-runner-office \
  sh -c "ip route replace default via 192.168.150.254 || true; python3 /app/run_sim_tests.py"

# 4. 核对中心服务器网卡流量（确认视频大流量未经过 acq-server）
docker compose -p acq-net-sim -f tests/network_sim/docker-compose.yml exec -T acq-server cat /proc/net/dev

# 5. 测试完成后彻底清理所有临时容器与网络
docker compose -p acq-net-sim -f tests/network_sim/docker-compose.yml down -v --remove-orphans
```
