import { test, expect } from "@playwright/test";

const VALID_MP4 = Buffer.concat([
  Buffer.from([0x00, 0x00, 0x00, 0x18]),
  Buffer.from("ftypmp42\x00\x00\x00\x00mp42isom"),
  Buffer.alloc(16384, 0x41),
]);
const VALID_PNG = Buffer.concat([
  Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
  Buffer.alloc(256, 0x00),
]);

test("媒体上传双模式配置、Agent/MCP双状态、路径在线修改、旧版升级与拆分激活直传闭环", async ({
  page,
  request,
}) => {
  test.skip(!process.env.E2E_DATA_DIR, "需要隔离数据库以修改上传策略和测试节点");
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await expect(page.getByRole("heading", { name: "工作台", exact: true })).toBeVisible();

  await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } });

  // Seed team, IP, verified knowledge, and approved draft
  const team = await (await request.post("/api/teams", { data: { name: "Agent直传测试团队" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "Agent直传测试IP", team_id: team.id } })).json();
  const prev = await request.post("/api/knowledge/preview", {
    multipart: {
      category_id: "product-medical-standard",
      files: { name: "facts.md", mimeType: "text/markdown", buffer: Buffer.from("Direct Agent upload verified facts.") },
    },
  });
  expect(prev.ok()).toBeTruthy();
  const batch = await prev.json();
  const conf = await request.post("/api/knowledge/confirm", { data: { batch_id: batch.id } });
  const doc = (await conf.json()).items[0];
  await request.patch(`/api/knowledge/${doc.id}`, { data: { status: "verified" } });
  let draft = await (
    await request.post("/api/drafts", {
      data: {
        ip_id: ip.id,
        title: "浏览器直传Agent测试稿件",
        body: "测试浏览器直传视频到 Agent 节点并后台热备复制。",
        sources: [{ id: doc.id, hash: doc.hash, title: doc.title }],
      },
    })
  ).json();
  draft = await (await request.post(`/api/drafts/${draft.id}/approve`, { data: { version: draft.version } })).json();

  let legacyNodeId: string | null = null;
  const initialNodesData = await (await request.get("/api/ops/nodes")).json();
  const liveUploadNodes = (initialNodesData.nodes || []).filter(
    (n: any) => n.transport_mode === "agent_relay" && n.agent_online && n.network_profile?.upload_enabled,
  );
  const originalPaths: Record<string, string> = {};
  for (const n of liveUploadNodes) {
    if (n.mount_root) originalPaths[n.id] = String(n.mount_root);
  }

  try {
    // 1. Settings -> 媒体上传与存储: verify default server mode, switch to agent mode (K=2)
    await page.getByRole("button", { name: "系统设置", exact: true }).click();
    await page.getByRole("button", { name: "媒体上传与存储", exact: true }).click();
    await expect(page.getByLabel("上传存储模式")).toHaveValue("server");
    await page.getByLabel("上传存储模式").selectOption("agent");
    await page.getByLabel("视频/封面分流策略").selectOption("by_type");
    await page.getByLabel("无可达 Agent 时兜底策略").selectOption("reject");
    await page.getByLabel("多节点热备副本数（K，1–10）").fill("2");
    await page.getByRole("button", { name: "保存设置", exact: true }).click();
    await expect(page.getByText(/配置已保存/)).toBeVisible();

    // 2. Deactivate live agents -> Assets page MUST show blocking alert banner + jump link
    for (const n of liveUploadNodes) {
      await request.post(`/api/ops/nodes/${n.id}/deactivate`, { data: {} });
    }
    await page.getByRole("button", { name: "待发布任务", exact: true }).click();
    await expect(page.getByText(/当前上传策略/)).toBeVisible();
    await expect(page.getByText(/已阻断/)).toBeVisible();

    // 3. Jump to 账号与授权 via blocking banner button
    await page.getByRole("button", { name: /前往「账号与授权」/ }).click();
    await expect(page.getByRole("heading", { name: "账号与授权", exact: true })).toBeVisible();

    // Verify global upload mode badge & 「修改」 jump directly to 系统设置 -> 媒体上传与存储
    await expect(page.getByText(/当前全局上传模式：Agent 直传/)).toBeVisible();
    await page.getByRole("button", { name: "修改", exact: true }).click();
    await expect(page.getByRole("heading", { name: "媒体上传与存储", exact: true })).toBeVisible();
    await expect(page.getByLabel("上传存储模式")).toHaveValue("agent");

    // Return to 账号与授权 for node management tests
    await page.getByRole("button", { name: "账号与授权", exact: true }).click();
    await expect(page.getByRole("button", { name: "探测节点互联" })).toBeVisible();

    // Verify 「部署 / 启动 Agent」 modal bundles cpolar green-client install option & generates script with cpolar
    await page.getByRole("button", { name: "部署 / 启动 Agent" }).click();
    const deployDlg = page.getByRole("dialog", { name: /部署 \/ 启动渠道推广器 Agent 服务/ });
    await expect(deployDlg).toBeVisible();
    await expect(deployDlg.getByLabel("同时安装 cpolar 内网穿透客户端")).toBeChecked();
    await deployDlg.getByLabel("部署 cpolar Authtoken").fill("e2e_cpolar_demo_tok");
    await deployDlg.getByRole("button", { name: "生成自动部署与启动方案" }).click();
    await expect(deployDlg).toContainText("cpolar", { timeout: 10000 });
    await expect(deployDlg.locator("pre")).toContainText("cpolar-stable-");
    await deployDlg.getByRole("button", { name: "关闭", exact: true }).first().click();

    if (liveUploadNodes.length > 0) {
      const firstNode = liveUploadNodes[0];
      const firstRow = page.locator("tr", { hasText: firstNode.name });
      await expect(firstRow).toBeVisible();
      // Separate Agent online & MCP online status badges
      await expect(firstRow.getByText("Agent 在线")).toBeVisible();
      await expect(firstRow.getByText("MCP 在线")).toBeVisible();
      await expect(firstRow.getByText(/直传就绪 :/)).toBeVisible();
      await expect(firstRow.getByText("仅内网", { exact: true })).toBeVisible();
      await expect(firstRow.getByText("未激活")).toBeVisible();

      // Local absolute path is displayed -> click path button to open storage config modal & update path live
      const originalDir = String(firstNode.mount_root || "");
      expect(originalDir.startsWith("/")).toBeTruthy();
      await expect(firstRow).toContainText(originalDir);

      await firstRow.getByRole("button", { name: "修改路径" }).click();
      const storageModal = page.getByRole("dialog", { name: new RegExp(`修改本机文件保存路径.*${firstNode.name}`) });
      await expect(storageModal).toBeVisible();
      const newDir = `${originalDir}_e2e_moved`;
      await storageModal.getByLabel("本机保存绝对路径").fill(newDir);
      await storageModal.getByRole("button", { name: "保存并应用" }).click();
      await expect(storageModal).toBeHidden({ timeout: 15000 });
      await expect(firstRow).toContainText(newDir, { timeout: 10000 });

      // Public tunnel address config modal: embedded cpolar status & guide visible, save HTTPS URL -> badge switches to 「公网 HTTPS」, then clear back to 「仅内网」
      await firstRow.getByRole("button", { name: "公网地址" }).click();
      const netModal = page.getByRole("dialog", { name: new RegExp(`配置公网直连地址.*${firstNode.name}`) });
      await expect(netModal).toBeVisible();
      await expect(netModal).toContainText("内置 cpolar 内网穿透托管");
      await expect(netModal.getByLabel("启用内置 cpolar 隧道托管")).toBeVisible();
      await expect(netModal).toContainText("cpolar");
      await expect(netModal).toContainText("花生壳");
      await netModal.getByLabel("公网 HTTPS 穿透地址").fill("https://e2e-demo.r9.cpolar.top");
      await netModal.getByLabel("局域网区域标识").fill("office-e2e");
      await netModal.getByRole("button", { name: "仅保存", exact: true }).click();
      await expect(page.getByText(/公网直连地址已保存/)).toBeVisible({ timeout: 15000 });
      await netModal.getByRole("button", { name: "关闭", exact: true }).last().click();
      await expect(firstRow.getByText("公网 HTTPS", { exact: true })).toBeVisible({ timeout: 10000 });
      await expect(firstRow.getByText("office-e2e", { exact: true })).toBeVisible();

      // Clear public URL back to LAN-only so local E2E upload hits localhost directly
      await firstRow.getByRole("button", { name: "公网地址" }).click();
      await expect(netModal).toBeVisible();
      await netModal.getByLabel("公网 HTTPS 穿透地址").fill("");
      await netModal.getByRole("button", { name: "仅保存", exact: true }).click();
      await expect(page.getByText(/已清空公网直连地址/)).toBeVisible({ timeout: 15000 });
      await netModal.getByRole("button", { name: "关闭", exact: true }).last().click();
      await expect(firstRow.getByText("仅内网", { exact: true })).toBeVisible({ timeout: 10000 });

      // Decoupled activation: click 「激活」 -> immediately becomes 已激活 + shows 「导入账号」 & 「停用」 without importing accounts
      for (const n of liveUploadNodes) {
        const row = page.locator("tr", { hasText: n.name });
        await row.getByRole("button", { name: "激活", exact: true }).click();
        await expect(row.getByText("已激活")).toBeVisible({ timeout: 10000 });
        await expect(row.getByRole("button", { name: "导入账号", exact: true })).toBeVisible();
        await expect(row.getByRole("button", { name: "停用", exact: true })).toBeVisible();
      }
    }

    // 4. Register a real legacy node (no agent_version) -> verify 「旧版」 badge & 「一键升级」 modal
    const legacyPair = await (
      await request.post("/api/ops/nodes/pair-code", {
        data: { node_scope: "server_relay", label: "E2E旧版节点" },
      })
    ).json();
    const legacyReg = await (
      await request.post("/internal/agents/register", {
        data: { pair_code: legacyPair.pair_code, node_name: "E2E旧版节点", vcat_version: "3.1.0" },
      })
    ).json();
    legacyNodeId = legacyReg.node_id;

    await page.getByRole("button", { name: "刷新节点状态" }).click();
    const legacyRow = page.locator("tr", { hasText: "E2E旧版节点" });
    await expect(legacyRow).toBeVisible({ timeout: 10000 });
    await expect(legacyRow.getByText("旧版 Agent（未启用直传）", { exact: true })).toBeVisible();
    await legacyRow.getByRole("button", { name: "一键升级" }).click();
    const upgradeDlg = page.getByRole("dialog", { name: /升级 Agent.*E2E旧版节点/ });
    await expect(upgradeDlg).toBeVisible({ timeout: 10000 });
    await expect(upgradeDlg.getByRole("button", { name: /一键复制升级命令/ })).toBeVisible();
    await expect(upgradeDlg.getByRole("button", { name: /下载升级脚本/ })).toBeVisible();
    await upgradeDlg.getByRole("button", { name: "关闭" }).click();

    // Legacy node clicking 「公网地址」 prompts upgrading Agent
    await legacyRow.getByRole("button", { name: "公网地址" }).click();
    const legacyNetDlg = page.getByRole("dialog", { name: /配置公网直连地址.*E2E旧版节点/ });
    await expect(legacyNetDlg).toBeVisible();
    await expect(legacyNetDlg.getByRole("button", { name: /立即升级此 Agent/ })).toBeVisible();
    await legacyNetDlg.getByRole("button", { name: "关闭", exact: true }).last().click();

    // An isolated run without enrolled nodes covers the configured server fallback.
    if (!liveUploadNodes.length) {
      const fallback = await request.put("/api/settings", { data: { media_storage: {
        upload_mode: "agent", routing_policy: "by_type", unreachable_upload_policy: "fallback_server_mode",
      } } });
      expect(fallback.ok()).toBeTruthy();
    }
    // 5. Open the approved draft and upload a cover plus a video from the media drawer.
    await page.getByRole("button", { name: "待发布任务", exact: true }).click();
    await expect(page.getByText(/Agent 直传模式/)).toBeVisible();
    if (liveUploadNodes.length > 0) {
      await expect(page.getByText(/已阻断/)).toHaveCount(0);
    }
    await page.getByRole("button", { name: draft.title, exact: true }).click();
    await page.getByRole("dialog", { name: draft.title }).getByRole("button", { name: "选择上传", exact: true }).click();
    const drawer = page.getByRole("dialog", { name: "媒体上传" });

    const directAgentUploads: Array<{ url: string; uploadId: string | null; chunkIndex: string | null; totalChunks: string | null }> = [];
    const serverAssetUploads: string[] = [];
    page.on("request", (req) => {
      if (req.method() === "POST" && req.url().includes("/agent-media/upload")) {
        const hdrs = req.headers();
        directAgentUploads.push({
          url: req.url(),
          uploadId: hdrs["x-upload-id"] || null,
          chunkIndex: hdrs["x-chunk-index"] || null,
          totalChunks: hdrs["x-total-chunks"] || null,
        });
      }
      if (req.method() === "POST" && req.url().endsWith("/api/assets")) {
        serverAssetUploads.push(req.url());
      }
    });

    // Lower chunk threshold in browser test context to exercise real 3-chunk Agent direct upload (6KB chunks on 16KB MP4)
    await page.evaluate(() => {
      (window as unknown as Record<string, number>).__ACQ_AGENT_CHUNK_THRESHOLD_BYTES = 4096;
      (window as unknown as Record<string, number>).__ACQ_AGENT_CHUNK_SIZE_BYTES = 6144;
    });

    const fileInput = drawer.locator('input[type="file"]');
    await fileInput.setInputFiles([
      { name: "split_cover.png", mimeType: "image/png", buffer: VALID_PNG },
      { name: "split_video.mp4", mimeType: "video/mp4", buffer: VALID_MP4 },
    ]);
    await expect(drawer.getByRole("status").filter({ hasText: /已关联|已直传/ })).toHaveCount(2);
    await drawer.getByRole("button", { name: "关闭", exact: true }).click();

    await expect(page.locator("tr", { hasText: "split_cover.png" })).toBeVisible({ timeout: 15000 });
    await expect(page.locator("tr", { hasText: "split_video.mp4" })).toBeVisible({ timeout: 20000 });

    await expect(page.locator("tr", { hasText: "split_cover.png" })).toContainText("服务器存储");
    expect(serverAssetUploads.length).toBeGreaterThanOrEqual(1);

    if (liveUploadNodes.length > 0) {
      await expect(page.locator("tr", { hasText: "split_video.mp4" })).toContainText(/Agent 副本/);
      expect(directAgentUploads.length).toBe(3);
      expect(new Set(directAgentUploads.map((u) => u.uploadId)).size).toBe(1);
      expect(directAgentUploads.every((u) => u.totalChunks === "3")).toBeTruthy();
      expect(directAgentUploads.map((u) => u.chunkIndex)).toEqual(["0", "1", "2"]);
      const assetsList = await (await request.get("/api/assets")).json();
      const vidRow = assetsList.find((a: any) => a.filename === "split_video.mp4");
      expect(vidRow?.storage_mode).toBe("agent");
      expect(vidRow?.bytes).toBe(VALID_MP4.length);
      expect(vidRow?.ready_replicas).toBeGreaterThanOrEqual(1);
    } else {
      await expect(page.locator("tr", { hasText: "split_video.mp4" })).toContainText("服务器存储");
      expect(directAgentUploads).toHaveLength(0);
      expect(serverAssetUploads).toHaveLength(2);
    }

    expect(pageErrors).toEqual([]);
  } finally {
    if (legacyNodeId) {
      await request.post(`/api/ops/nodes/${legacyNodeId}/revoke`, { data: {} }).catch(() => {});
      await request.delete(`/api/ops/nodes/${legacyNodeId}`).catch(() => {});
    }
    for (const n of liveUploadNodes) {
      await request.post(`/api/ops/nodes/${n.id}/activate`, { data: {} }).catch(() => {});
    }
    await request.put("/api/settings", { data: { media_storage: { upload_mode: "server" } } });
  }
});
