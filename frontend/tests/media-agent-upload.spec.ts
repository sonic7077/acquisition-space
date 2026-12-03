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

test("媒体上传双模式配置、图片/视频自动分流与浏览器直传 Agent 热备闭环", async ({
  page,
  request,
}) => {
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

  try {
    // 1. Settings -> 媒体上传与存储: verify default server mode, switch to agent mode (K=2)
    await page.getByRole("button", { name: "系统设置", exact: true }).click();
    await page.getByRole("button", { name: "媒体上传与存储", exact: true }).click();
    await expect(page.getByLabel("上传存储模式")).toHaveValue("server");
    await page.getByLabel("上传存储模式").selectOption("agent");
    await page.getByLabel("视频/封面分流策略").selectOption("by_type");
    await page.getByLabel("多节点热备副本数（K，1–10）").fill("2");
    await page.getByRole("button", { name: "保存设置", exact: true }).click();
    await expect(page.getByText(/配置已保存/)).toBeVisible();

    // 2. Check ExecutorNodesPanel shows media upload badges and peer probe action when agents are registered
    const nodesResp = await request.get("/api/ops/nodes");
    const nodesData = await nodesResp.json();
    const hasUploadAgent = (nodesData.nodes || []).some(
      (n: any) => n.status === "online" && n.network_profile?.upload_enabled,
    );

    await page.getByRole("button", { name: "发布执行器", exact: true }).click();
    await expect(page.getByRole("button", { name: "探测节点互联" })).toBeVisible();
    if (hasUploadAgent) {
      await expect(page.getByText(/直传 :/).first()).toBeVisible();
    }

    // 3. Navigate to Assets page -> verify active policy summary
    await page.getByRole("button", { name: "拍摄上传", exact: true }).click();
    await expect(page.getByText(/Agent 直传模式/)).toBeVisible();
    await page.getByLabel("明确关联稿件").selectOption(draft.id);

    // Track whether browser directly hit Agent /agent-media/upload (NOT /api/assets for video)
    const directAgentUploads: string[] = [];
    const serverAssetUploads: string[] = [];
    page.on("request", (req) => {
      if (req.method() === "POST" && req.url().includes("/agent-media/upload")) {
        directAgentUploads.push(req.url());
      }
      if (req.method() === "POST" && req.url().endsWith("/api/assets")) {
        serverAssetUploads.push(req.url());
      }
    });

    // Upload cover PNG + video MP4 simultaneously (split routing: PNG->server, MP4->Agent!)
    const fileInput = page.locator('input[type="file"]');
    await fileInput.setInputFiles([
      { name: "split_cover.png", mimeType: "image/png", buffer: VALID_PNG },
      { name: "split_video.mp4", mimeType: "video/mp4", buffer: VALID_MP4 },
    ]);

    await expect(page.locator("tr", { hasText: "split_cover.png" })).toBeVisible({ timeout: 15000 });
    await expect(page.locator("tr", { hasText: "split_video.mp4" })).toBeVisible({ timeout: 20000 });

    // Cover MUST use server storage; video MUST use Agent direct upload when upload-enabled Agent is online!
    await expect(page.locator("tr", { hasText: "split_cover.png" })).toContainText("服务器存储");
    expect(serverAssetUploads.length).toBeGreaterThanOrEqual(1);

    if (hasUploadAgent) {
      await expect(page.locator("tr", { hasText: "split_video.mp4" })).toContainText(/Agent 副本/);
      expect(directAgentUploads.length).toBeGreaterThanOrEqual(1);
      // Verify video asset metadata in API confirms storage_mode === "agent"
      const assetsList = await (await request.get("/api/assets")).json();
      const vidRow = assetsList.find((a: any) => a.filename === "split_video.mp4");
      expect(vidRow?.storage_mode).toBe("agent");
      expect(vidRow?.ready_replicas).toBeGreaterThanOrEqual(1);
    }

    expect(pageErrors).toEqual([]);
  } finally {
    // Always restore server mode so subsequent specs see clean default state
    await request.put("/api/settings", { data: { media_storage: { upload_mode: "server" } } });
  }
});
