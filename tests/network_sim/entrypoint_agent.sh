#!/usr/bin/env bash
set -euo pipefail

# Optional NAT default route inside internal Docker networks
if [ -n "${ROUTER_IP:-}" ]; then
  ip route replace default via "$ROUTER_IP" || true
fi

# Optional Linux tc network shaping (latency + rate limit)
if [ -n "${TC_RATE_MBIT:-}" ] || [ -n "${TC_DELAY_MS:-}" ]; then
  IFACE="$(ip route show default 2>/dev/null | awk '{print $5; exit}')"
  IFACE="${IFACE:-eth0}"
  tc qdisc del dev "$IFACE" root 2>/dev/null || true
  if [ -n "${TC_DELAY_MS:-}" ] && [ -n "${TC_RATE_MBIT:-}" ]; then
    tc qdisc add dev "$IFACE" root handle 1: netem delay "${TC_DELAY_MS}ms" || true
    tc qdisc add dev "$IFACE" parent 1:1 handle 10: tbf rate "${TC_RATE_MBIT}mbit" burst 64kbit latency 400ms || true
  elif [ -n "${TC_RATE_MBIT:-}" ]; then
    tc qdisc add dev "$IFACE" root tbf rate "${TC_RATE_MBIT}mbit" burst 64kbit latency 400ms || true
  elif [ -n "${TC_DELAY_MS:-}" ]; then
    tc qdisc add dev "$IFACE" root netem delay "${TC_DELAY_MS}ms" || true
  fi
fi

# Trust local simulation CA if mounted
if [ -f "${VCAT_UPLOAD_CA_BUNDLE:-}" ]; then
  cp "$VCAT_UPLOAD_CA_BUNDLE" /usr/local/share/ca-certificates/sim-ca.crt || true
  update-ca-certificates >/dev/null 2>&1 || true
fi

# Start headless Mock Xiaovmao MCP (binds 0.0.0.0:3199 so test runner can read /audit too)
python3 /app/executor/mock_vcat_mcp.py \
  --bind "${MOCK_VCAT_BIND:-0.0.0.0}" \
  --port "${MOCK_VCAT_PORT:-3199}" \
  --token "${VCAT_MCP_TOKEN:-mock-mcp-token-secret}" \
  --vcat-home "${VCAT_HOME:-/tmp/mock-vcat-home}" \
  --user-id "${MOCK_VCAT_USER_ID:-900001}" \
  --nickname "${MOCK_VCAT_NICKNAME:-Linux仿真推广器}" &

# Wait for Mock MCP readiness
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${MOCK_VCAT_PORT:-3199}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

# Wait for acquisition-space server readiness
for _ in $(seq 1 60); do
  if curl -fsS --cacert "${VCAT_UPLOAD_CA_BUNDLE:-/etc/ssl/certs/ca-certificates.crt}" "${VCAT_SERVER_URL%/}/api/health" >/dev/null 2>&1 || \
     curl -fsS -k "${VCAT_SERVER_URL%/}/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

STATE_DIR="${VCAT_STATE_DIR:-/tmp/vcat-agent-state}"
mkdir -p "$STATE_DIR"

# Auto-pair on first boot using simulation admin credentials
if [ ! -f "$STATE_DIR/node_credentials.json" ]; then
  PAIR_CODE="$(python3 - <<'PY'
import os, ssl, httpx
srv = os.environ["VCAT_SERVER_URL"].rstrip("/")
ca = os.environ.get("VCAT_UPLOAD_CA_BUNDLE") or ""
verify = ssl.create_default_context(cafile=ca) if ca and os.path.isfile(ca) else True
with httpx.Client(base_url=srv, verify=verify, trust_env=False, timeout=15.0) as c:
    r = c.post("/api/auth/login", json={"username": os.environ.get("SIM_ADMIN_USER", "admin"), "password": os.environ.get("SIM_ADMIN_PASS", "admin")})
    r.raise_for_status()
    p = c.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": os.environ.get("VCAT_NODE_NAME", "sim-agent")})
    p.raise_for_status()
    print(p.json()["pair_code"])
PY
)"
  exec python3 /app/executor/vcat_agent.py \
    --mode server_managed \
    --server "$VCAT_SERVER_URL" \
    --mcp-url "http://127.0.0.1:${MOCK_VCAT_PORT:-3199}/mcp" \
    --mcp-token "${VCAT_MCP_TOKEN:-mock-mcp-token-secret}" \
    --node-name "${VCAT_NODE_NAME:-sim-agent}" \
    --pair-token "$PAIR_CODE" \
    --state-dir "$STATE_DIR" \
    --poll-wait 5
else
  exec python3 /app/executor/vcat_agent.py \
    --mode server_managed \
    --server "$VCAT_SERVER_URL" \
    --mcp-url "http://127.0.0.1:${MOCK_VCAT_PORT:-3199}/mcp" \
    --mcp-token "${VCAT_MCP_TOKEN:-mock-mcp-token-secret}" \
    --node-name "${VCAT_NODE_NAME:-sim-agent}" \
    --state-dir "$STATE_DIR" \
    --poll-wait 5
fi
