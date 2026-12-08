#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "请使用 root 权限执行（例如 sudo bash $0）" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
MAIN_SERVICE="${MAIN_SERVICE:-acquisition-space.service}"
PUBLISH_SERVICE="${PUBLISH_SYSTEMD_SERVICE:-acquisition-space-publish.service}"
PUBLISH_BASE="${PUBLISH_BASE_DIR:-/opt/acquisition-space-publish}"
JENKINS_SCRIPT_DIR="${ACQUISITION_JENKINS_DIR:-/opt/acquisition-jenkins}"
JENKINS_HOME_DIR="${ACQUISITION_JENKINS_HOME:-/var/lib/acquisition-jenkins}"
PUBLISH_HOST="${PUBLISH_SERVICE_HOST:-127.0.0.1}"
PUBLISH_PORT="${PUBLISH_SERVICE_PORT:-8011}"
PYTHON_BIN="${ACQUISITION_PYTHON_BIN:-$PUBLISH_BASE/current/backend/.venv/bin/python}"
SYSTEM_PYTHON="${SYSTEM_PYTHON_BIN:-/usr/bin/python3}"

if ! systemctl list-unit-files "$MAIN_SERVICE" --no-legend | grep -q "$MAIN_SERVICE"; then
  echo "未检测到主服务 $MAIN_SERVICE，请先确认宿主机环境。" >&2
  exit 1
fi

SERVICE_USER="$(systemctl show -p User --value "$MAIN_SERVICE" || true)"
SERVICE_GROUP="$(systemctl show -p Group --value "$MAIN_SERVICE" || true)"
MAIN_WORKDIR="$(systemctl show -p WorkingDirectory --value "$MAIN_SERVICE" || true)"
ENV_RAW="$(systemctl show -p EnvironmentFiles --value "$MAIN_SERVICE" || true)"
ENV_FILE="$(printf '%s\n' "$ENV_RAW" | awk '{print $1}' | sed 's/^-//')"

SERVICE_USER="${SERVICE_USER:-root}"
SERVICE_GROUP="${SERVICE_GROUP:-$(id -gn "$SERVICE_USER" 2>/dev/null || echo "$SERVICE_USER")}"
DATA_DIR="${ACQUISITION_DATA_DIR:-${MAIN_WORKDIR:-/opt/acquisition-space/current}/.data}"
ENV_FILE_LINE=""
if [ -n "$ENV_FILE" ] && [ -f "$ENV_FILE" ]; then
  ENV_FILE_LINE="EnvironmentFile=-$ENV_FILE"
fi

echo "==> 主服务配置: user=$SERVICE_USER group=$SERVICE_GROUP data_dir=$DATA_DIR env=$ENV_FILE"

mkdir -p "$PUBLISH_BASE/releases" "$JENKINS_SCRIPT_DIR"
chown -R "$SERVICE_USER:$SERVICE_GROUP" "$PUBLISH_BASE"

# 如尚未存在 current，则暂时指向主服务工作目录保证首次可启动
if [ ! -e "$PUBLISH_BASE/current" ] && [ -n "$MAIN_WORKDIR" ] && [ -d "$MAIN_WORKDIR" ]; then
  ln -s "$MAIN_WORKDIR" "$PUBLISH_BASE/current"
fi

sed -e "s|__SERVICE_USER__|$SERVICE_USER|g" \
    -e "s|__SERVICE_GROUP__|$SERVICE_GROUP|g" \
    -e "s|__PUBLISH_CURRENT_DIR__|$PUBLISH_BASE/current|g" \
    -e "s|__PUBLISH_HOST__|$PUBLISH_HOST|g" \
    -e "s|__PUBLISH_PORT__|$PUBLISH_PORT|g" \
    -e "s|__PYTHON_BIN__|$PYTHON_BIN|g" \
    -e "s|__DATA_DIR__|$DATA_DIR|g" \
    -e "s|__ENV_FILE_LINE__|$ENV_FILE_LINE|g" \
    "$SCRIPT_DIR/acquisition-space-publish.service" > "/etc/systemd/system/$PUBLISH_SERVICE"

install -m 0755 "$SCRIPT_DIR/request-publish-deploy.py" "$JENKINS_SCRIPT_DIR/request-publish-deploy.py"

# 为主服务注入开关，关闭进程内自带的发布调度防止与独立发布服务双写抢跑
mkdir -p "/etc/systemd/system/$MAIN_SERVICE.d"
cat > "/etc/systemd/system/$MAIN_SERVICE.d/10-disable-in-process-publish.conf" <<'EOF'
[Service]
Environment=ENABLE_IN_PROCESS_PUBLISH_WORKER=false
EOF

# 为 Jenkins 运行用户配置免密重启独立发布服务的 sudoers 规则
JENKINS_USER="${ACQUISITION_JENKINS_USER:-$(stat -c '%U' "$JENKINS_HOME_DIR" 2>/dev/null || echo 'jenkins')}"
if id "$JENKINS_USER" >/dev/null 2>&1; then
  cat > /etc/sudoers.d/acquisition-publish-jenkins <<EOF
Defaults:$JENKINS_USER !requiretty
$JENKINS_USER ALL=(root) NOPASSWD: $SYSTEM_PYTHON $JENKINS_SCRIPT_DIR/request-publish-deploy.py *
$JENKINS_USER ALL=(root) NOPASSWD: /bin/systemctl restart $PUBLISH_SERVICE
EOF
  chmod 0440 /etc/sudoers.d/acquisition-publish-jenkins
fi

systemctl daemon-reload
systemctl enable "$PUBLISH_SERVICE"
echo "==> 初始化完成：请先部署最新代码到 $MAIN_SERVICE 后再触发 Jenkins 任务 acquisition-space-publish-sync。"
