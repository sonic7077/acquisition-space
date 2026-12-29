#!/usr/bin/env bash
# macOS/Linux 便捷入口：等价于 node scripts/check_env.mjs（Windows 直接跑 check_env.mjs）
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec node "$DIR/check_env.mjs" "$@"
