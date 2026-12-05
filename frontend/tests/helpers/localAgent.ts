import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import type { APIRequestContext } from "@playwright/test";

const REPO_ROOT = path.resolve(import.meta.dirname, "../../..");
const PYTHON_BIN = fs.existsSync(path.join(REPO_ROOT, "backend/.venv/bin/python"))
  ? path.join(REPO_ROOT, "backend/.venv/bin/python")
  : "python3";

function getFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

async function waitForHttpOk(url: string, timeoutMs = 15_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(url);
      if (resp.ok) return;
    } catch {
      // retry until ready
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`Timed out waiting for ${url}`);
}

export interface E2ELocalAgent {
  nodeId: string;
  localPort: number;
  mcpUrl: string;
  stateDir: string;
  stop: () => Promise<void>;
}

/**
 * Start a mock MCP server (unless E2E_MOCK_MCP_URL is set) and pair a real 1:1
 * local companion agent against the running E2E server. Never mutates user env.
 */
export async function startE2ELocalAgent(
  request: APIRequestContext,
  baseURL: string,
  label = "E2E本机执行端",
): Promise<E2ELocalAgent> {
  let mockProc: ChildProcess | null = null;
  let mcpUrl = process.env.E2E_MOCK_MCP_URL || "";
  const mcpToken = process.env.E2E_MOCK_MCP_TOKEN || "mock-mcp-token-secret";

  if (!mcpUrl) {
    const mockScript = [
      "import sys, time",
      "sys.path.insert(0, '.')",
      "from backend.tests.test_operations import start_mock_mcp_server",
      "srv, url, _ = start_mock_mcp_server()",
      "print('MOCK_MCP_URL=' + url, flush=True)",
      "try:",
      "    while True: time.sleep(0.5)",
      "except KeyboardInterrupt:",
      "    pass",
      "finally:",
      "    srv.shutdown()",
    ].join("\n");

    mockProc = spawn(PYTHON_BIN, ["-c", mockScript], {
      cwd: REPO_ROOT,
      stdio: ["ignore", "pipe", "pipe"],
    });

    mcpUrl = await new Promise<string>((resolve, reject) => {
      let buf = "";
      let errBuf = "";
      const timer = setTimeout(() => reject(new Error(`Mock MCP startup timeout: ${errBuf}`)), 15_000);
      mockProc!.stdout!.on("data", (chunk) => {
        buf += chunk.toString("utf-8");
        const m = buf.match(/MOCK_MCP_URL=(http:\/\/[^\s]+)/);
        if (m) {
          clearTimeout(timer);
          resolve(m[1]);
        }
      });
      mockProc!.stderr!.on("data", (chunk) => {
        errBuf += chunk.toString("utf-8");
      });
      mockProc!.on("exit", (code) => {
        clearTimeout(timer);
        reject(new Error(`Mock MCP exited early (${code}): ${errBuf}`));
      });
    });
  }

  const pairResp = await request.post("/api/ops/nodes/pair-code", { data: { label } });
  if (!pairResp.ok()) {
    mockProc?.kill("SIGTERM");
    throw new Error(`Failed to create pair code: ${pairResp.status()} ${await pairResp.text()}`);
  }
  const pair = await pairResp.json();
  const localPort = await getFreePort();
  const stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "acq-e2e-agent-"));

  const agentProc = spawn(
    PYTHON_BIN,
    [
      path.join(REPO_ROOT, "executor/vcat_agent.py"),
      "--server",
      baseURL,
      "--pair-token",
      pair.pair_code,
      "--mcp-url",
      mcpUrl,
      "--mcp-token",
      mcpToken,
      "--node-name",
      label,
      "--local-port",
      String(localPort),
      "--state-dir",
      stateDir,
      "--poll-wait",
      "1",
      "--min-interval",
      "0",
    ],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, ACQ_SKIP_USER_ENV: "1", PYTHONUNBUFFERED: "1" },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );

  let agentStderr = "";
  agentProc.stderr?.on("data", (chunk) => {
    agentStderr += chunk.toString("utf-8");
  });

  try {
    await waitForHttpOk(`http://127.0.0.1:${localPort}/health`, 15_000);
    let nodeId = "";
    const deadline = Date.now() + 15_000;
    while (Date.now() < deadline) {
      const nResp = await request.get("/api/ops/nodes");
      if (nResp.ok()) {
        const data = await nResp.json();
        if (data?.my_node?.status === "online") {
          nodeId = data.my_node.id;
          break;
        }
      }
      await new Promise((r) => setTimeout(r, 150));
    }
    if (!nodeId) {
      throw new Error(`Paired agent never reached online state. stderr=${agentStderr}`);
    }

    return {
      nodeId,
      localPort,
      mcpUrl,
      stateDir,
      stop: async () => {
        if (agentProc.exitCode === null) {
          agentProc.kill("SIGTERM");
          await new Promise((r) => setTimeout(r, 250));
          if (agentProc.exitCode === null) agentProc.kill("SIGKILL");
        }
        if (mockProc && mockProc.exitCode === null) {
          mockProc.kill("SIGTERM");
          await new Promise((r) => setTimeout(r, 150));
          if (mockProc.exitCode === null) mockProc.kill("SIGKILL");
        }
        fs.rmSync(stateDir, { recursive: true, force: true });
      },
    };
  } catch (err) {
    agentProc.kill("SIGKILL");
    mockProc?.kill("SIGKILL");
    fs.rmSync(stateDir, { recursive: true, force: true });
    throw err;
  }
}

/** Run one synchronous tick of the isolated publish_service scheduler against E2E_DATA_DIR. */
export function runPublishTickOnce(): void {
  const dataDir = process.env.E2E_DATA_DIR || process.env.ACQUISITION_DATA_DIR;
  if (!dataDir) {
    throw new Error("E2E_DATA_DIR is required to run publish scheduler tick");
  }
  const code = [
    "import sys; sys.path.insert(0, '.')",
    "from backend.app.main import create_app",
    "from backend.app.publish_service.scheduler import run_once",
    "app = create_app()",
    "run_once(app)",
  ].join("\n");
  const res = spawnSync(PYTHON_BIN, ["-c", code], {
    cwd: REPO_ROOT,
    env: { ...process.env, ACQUISITION_DATA_DIR: dataDir },
    encoding: "utf-8",
    timeout: 60_000,
  });
  if (res.status !== 0) {
    throw new Error(`publish_service run_once failed (${res.status}): ${res.stderr || res.stdout}`);
  }
}
