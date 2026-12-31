#!/usr/bin/env bash
# macOS/Linux 便捷入口：等价于 node scripts/scaffold.mjs <项目目录> [--example]（Windows 直接跑 scaffold.mjs）
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec node "$DIR/scaffold.mjs" "$@"
