#!/usr/bin/env bash
set -euo pipefail

OUT_DIR="${1:-$(dirname "$0")/certs}"
mkdir -p "$OUT_DIR"

if [ -f "$OUT_DIR/ca.crt" ] && [ -f "$OUT_DIR/server.crt" ] && [ -f "$OUT_DIR/agent-wan.crt" ]; then
  echo "Simulation TLS certificates already exist in $OUT_DIR"
  exit 0
fi

# 1. Local test Root CA
openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "$OUT_DIR/ca.key" -out "$OUT_DIR/ca.crt" \
  -days 30 -subj "/CN=Acquisition-Sim-Root-CA"

# 2. Server cert for Caddy HTTPS (acq.sim.local + 10.200.50.11)
openssl req -newkey rsa:2048 -nodes \
  -keyout "$OUT_DIR/server.key" -out "$OUT_DIR/server.csr" \
  -subj "/CN=acq.sim.local"
cat > "$OUT_DIR/server.ext" <<EOF
subjectAltName=DNS:acq.sim.local,DNS:caddy-https,IP:10.200.50.11,IP:127.0.0.1
extendedKeyUsage=serverAuth
EOF
openssl x509 -req -in "$OUT_DIR/server.csr" -CA "$OUT_DIR/ca.crt" -CAkey "$OUT_DIR/ca.key" \
  -CAcreateserial -out "$OUT_DIR/server.crt" -days 30 -extfile "$OUT_DIR/server.ext"

# 3. WAN Agent cert (agent-wan.sim.local + 10.200.50.50)
openssl req -newkey rsa:2048 -nodes \
  -keyout "$OUT_DIR/agent-wan.key" -out "$OUT_DIR/agent-wan.csr" \
  -subj "/CN=agent-wan.sim.local"
cat > "$OUT_DIR/agent-wan.ext" <<EOF
subjectAltName=DNS:agent-wan.sim.local,DNS:agent-wan,IP:10.200.50.50,IP:127.0.0.1
extendedKeyUsage=serverAuth
EOF
openssl x509 -req -in "$OUT_DIR/agent-wan.csr" -CA "$OUT_DIR/ca.crt" -CAkey "$OUT_DIR/ca.key" \
  -CAcreateserial -out "$OUT_DIR/agent-wan.crt" -days 30 -extfile "$OUT_DIR/agent-wan.ext"

chmod 644 "$OUT_DIR"/*.crt "$OUT_DIR"/*.key
echo "Generated simulation TLS certificates in $OUT_DIR"
