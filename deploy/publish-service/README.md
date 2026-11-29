# 独立发布服务（`acquisition-space-publish.service`）宿主机与 Jenkins 部署说明

## 1. 组件职责
- `acquisition-space-publish.service`：运行 `python -m backend.app.publish_service.main`，独立负责「提前 2 小时自动推草稿箱 → 失败窗口重试 → 到点正式发布 → 状态回写核销」，并监听 `http://127.0.0.1:8011/healthz`。
- `acquisition-space-sync`：继续部署并重启主 Web 服务；初始化后主服务注入 `ENABLE_IN_PROCESS_PUBLISH_WORKER=false`，停止进程内重复跑发布轮询。
- `acquisition-space-publish-sync`：Jenkins 上独立部署任务，拉取 `main` 后仅执行 `/opt/acquisition-jenkins/request-publish-deploy.py "$commit"` 重启 `acquisition-space-publish.service`，**不影响主 Web 服务在线访问**。

## 2. 宿主机一次性初始化（在 `82.157.63.101` 上以 root 执行）
代码中包含本目录同步至仓库 `main` 后，在宿主机执行一次：
```bash
sudo bash /opt/acquisition-space/current/deploy/publish-service/install-host.sh
```
然后重启主 Web 服务使其加载 `ENABLE_IN_PROCESS_PUBLISH_WORKER=false`，并在 Jenkins 手动触发一次 `acquisition-space-publish-sync` 校验：
```bash
sudo systemctl restart acquisition-space.service
```

## 3. 验证与回滚
- 检查独立发布服务健康探针：`curl -fsS http://127.0.0.1:8011/healthz`
- 查看日志：`journalctl -u acquisition-space-publish.service -n 100 --no-pager`
- 紧急回滚：删除 `/etc/systemd/system/acquisition-space.service.d/10-disable-in-process-publish.conf`，停止 `acquisition-space-publish.service` 并 `systemctl daemon-reload && systemctl restart acquisition-space.service`。
