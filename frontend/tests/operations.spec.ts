import { test, expect } from "@playwright/test";

test("运营主菜单、双模式设置、账号授权iframe、扫脸QR、草稿派发与作品清洗", async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));

  const mockMcpUrl = process.env.E2E_MOCK_MCP_URL || "http://127.0.0.1:3199/mcp";
  const mockMcpToken = process.env.E2E_MOCK_MCP_TOKEN || "mock-mcp-token-secret";

  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await expect(page.getByRole("heading", { name: "工作台", exact: true })).toBeVisible();

  // Verify original 发布排期 remains under 内容生产 and new 运营 nav items exist
  await expect(page.getByRole("button", { name: "发布排期", exact: true })).toBeVisible();
  for (const label of ["账号与授权", "授权中心", "发布任务", "作品与数据", "评论与私信", "监控与告警"]) {
    await expect(page.getByRole("button", { name: label, exact: true })).toBeVisible();
  }

  await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } });

  // Seed team, IP, knowledge, approved draft, video asset & schedule via API
  const team = await (await request.post("/api/teams", { data: { name: "运营E2E团队" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "运营E2E-IP", team_id: team.id } })).json();
  const up = await request.post("/api/knowledge/preview", { multipart: { category_id: "product-medical-standard", files: { name: "facts.md", mimeType: "text/markdown", buffer: Buffer.from("Transparent consulting facts.") } } });
  expect(up.ok()).toBeTruthy();
  const batch = await up.json();
  const confirmResp = await request.post("/api/knowledge/confirm", { data: { batch_id: batch.id } });
  expect(confirmResp.ok()).toBeTruthy();
  const doc = (await confirmResp.json()).items[0];
  await request.patch(`/api/knowledge/${doc.id}`, { data: { status: "verified" } });
  let draft = await (await request.post("/api/drafts", { data: { ip_id: ip.id, title: "运营联调稿件", body: "基于事实核验的测试内容。", sources: [{ id: doc.id, hash: doc.hash, title: doc.title }] } })).json();
  draft = await (await request.post(`/api/drafts/${draft.id}/approve`, { data: { version: draft.version } })).json();
  await request.post("/api/assets", { multipart: { draft_id: draft.id, file: { name: "demo.mp4", mimeType: "video/mp4", buffer: Buffer.from("\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00") } } });

  // 1. Settings -> 发布执行器 dual-mode configuration, live node panel, rename & pairing command
  await page.getByRole("button", { name: "系统设置", exact: true }).click();
  await page.getByRole("button", { name: "发布执行器", exact: true }).click();
  await page.getByLabel("执行模式").selectOption("server_direct");
  await page.getByLabel("渠道推广器服务地址（同机直连用）").fill(mockMcpUrl);
  await page.getByLabel(/渠道推广器访问令牌/).fill(mockMcpToken);
  await page.getByRole("button", { name: "保存设置", exact: true }).click();
  await expect(page.getByText("实时状态 · 每3秒自动更新")).toBeVisible();
  await page.locator("tr", { hasText: "本地直连兜底渠道推广器" }).getByRole("button", { name: "改名" }).click();
  await page.getByLabel("编辑节点名称").fill("办公室兜底机");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.locator("tr", { hasText: "办公室兜底机" })).toBeVisible();

  await page.getByLabel("自定义节点名称").fill("家里迷你主机");
  await page.getByRole("button", { name: "生成前端本机代理配对命令", exact: true }).click();
  await expect(page.locator("pre")).toContainText("executor/vcat_agent.py --mode client_local");
  await expect(page.locator("pre")).toContainText("家里迷你主机");

  // Custom OS agent download URLs + Agent Deploy Modal
  await page.getByLabel("Agent下载地址-windows_x64").fill("https://mirrors.example.com/vcat-win.zip");
  await page.getByRole("button", { name: "保存下载地址", exact: true }).click();
  await expect(page.getByLabel("Agent下载地址-windows_x64")).toHaveValue("https://mirrors.example.com/vcat-win.zip");

  await page.getByRole("button", { name: "部署 / 启动 Agent" }).click();
  const deployDlg = page.getByRole("dialog", { name: "部署 / 启动渠道推广器 Agent 服务" });
  await deployDlg.getByRole("button", { name: "Windows 10/11 (x64)", exact: true }).click();
  await expect(deployDlg.getByLabel("Agent下载URL")).toHaveValue("https://mirrors.example.com/vcat-win.zip");
  await deployDlg.getByLabel("部署节点名称").fill("办公室Win11部署机");
  await deployDlg.getByRole("button", { name: "生成自动部署与启动方案" }).click();
  await expect(deployDlg.getByRole("button", { name: /下载一键安装启动脚本/ })).toBeVisible();
  await expect(deployDlg.locator("pre")).toContainText("--register-only");
  await deployDlg.getByRole("button", { name: "拉起已安装的 Agent 服务" }).click();
  await expect(deployDlg.getByRole("link", { name: /通过本机协议拉起 Agent/ })).toBeVisible();
  await deployDlg.getByRole("button", { name: "关闭" }).click();
  await page.getByRole("button", { name: "恢复默认地址", exact: true }).click();

  // Header live status capsule & popover
  await page.getByRole("button", { name: /执行器实时状态/ }).click();
  const execPop = page.getByRole("dialog", { name: "执行器实时状态面板" });
  await expect(execPop).toContainText("办公室兜底机");
  await expect(execPop.getByRole("button", { name: "本地直连兜底" })).toBeVisible();
  await execPop.getByRole("button", { name: "关闭" }).click();

  // 2. 运营 -> 账号与授权: live status card, sync accounts, bind IP, open iframe login modal, trigger Channels verify link
  await page.getByRole("button", { name: "账号与授权", exact: true }).click();
  await expect(page.getByText("实时状态 · 每3秒自动更新")).toBeVisible();
  await expect(page.getByText("办公室兜底机", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "同步节点账号", exact: true }).click();
  await expect(page.getByText("测试抖音号")).toBeVisible();
  await expect(page.getByText("测试视频号")).toBeVisible();

  await page.locator("tr", { hasText: "测试抖音号" }).getByRole("button", { name: "绑定IP" }).click();
  await page.getByRole("dialog").getByLabel("目标授权IP").selectOption(ip.id);
  await page.getByRole("dialog").getByRole("button", { name: "保存绑定" }).click();

  // P0: Unbind and rebind, then test login iframe cancel
  await page.locator("tr", { hasText: "测试抖音号" }).getByRole("button", { name: "解绑IP" }).click();
  await page.locator("tr", { hasText: "测试抖音号" }).getByRole("button", { name: "绑定IP" }).click();
  await page.getByRole("dialog").getByLabel("目标授权IP").selectOption(ip.id);
  await page.getByRole("dialog").getByRole("button", { name: "保存绑定" }).click();

  await page.getByRole("button", { name: "Web 扫码新增账号", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "生成并加载登录助手" }).click();
  await expect(page.locator("iframe.ops-auth-iframe")).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "取消并回收链接" }).click();

  // P0: Remove 小红书 account with nickname confirm, then toggle history visibility
  await page.locator("tr", { hasText: "测试小红书" }).getByRole("button", { name: "移除账号" }).click();
  await page.getByRole("dialog").getByPlaceholder("测试小红书").fill("测试小红书");
  await page.getByRole("dialog").getByRole("button", { name: "确认从渠道推广器移除" }).click();
  await expect(page.locator("tr", { hasText: "测试小红书" })).toHaveCount(0);
  await page.getByLabel("显示已移除历史账号").check();
  await expect(page.locator("tr", { hasText: "测试小红书" })).toContainText("已从渠道推广器移除");
  await page.getByLabel("显示已移除历史账号").uncheck();

  // Trigger Channels face verify link -> navigates to 授权中心, shows QR PNG & allows cancel
  await page.locator("tr", { hasText: "测试视频号" }).getByRole("button", { name: "扫脸验证" }).click();
  await expect(page.getByRole("heading", { name: "授权中心", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "展示二维码" }).first().click();
  const qrImg = page.locator("img.ops-qr-img");
  await expect(qrImg).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();
  await page.getByRole("button", { name: "取消待办" }).first().click();

  // The schedule queues a draft immediately and the worker pushes it before promotion
  await page.getByRole("button", { name: "发布排期", exact: true }).click();
  await page.getByRole("button", { name: "新增排期" }).click();
  const create = page.getByRole("dialog", { name: "新增发布排期" });
  await expect(create.getByLabel("明确发布账号")).toBeDisabled();
  const article = create.getByLabel("当前批准稿件");
  await expect(article.getByRole("option", { name: `${draft.title}-原创口播视频（短视频）`, exact: true }))
    .toHaveAttribute("value", draft.id);
  await article.selectOption(draft.id);
  const picker = create.getByLabel("明确发布账号");
  await expect(picker.getByRole("option", { name: /测试抖音号/ })).toHaveCount(1);
  await expect(picker.getByRole("option", { name: /测试视频号/ })).toHaveCount(0);
  await picker.selectOption({ index: 1 });
  const douyinId = await picker.inputValue();
  await create.getByLabel("发布平台").selectOption("小红书");
  await expect(picker).toBeDisabled();
  await expect(create.getByText(/没有可用的小红书账号/)).toBeVisible();
  await create.getByLabel("发布平台").selectOption("抖音");
  await expect(picker.getByRole("option", { name: /测试抖音号/ })).toHaveCount(1);
  await expect(picker).toHaveValue("");
  await picker.selectOption(douyinId);
  const shanghaiTime = new Date(Date.now() + 8 * 3600_000 - 60_000).toISOString().slice(0, 16);
  await expect(create.getByLabel("发布标题")).toHaveValue(draft.title);
  await expect(create.getByText(/视频 demo.mp4/)).toBeVisible();
  await create.getByLabel("执行动作").selectOption("draft");
  await create.getByLabel("计划时间（北京时间）").fill(shanghaiTime);
  await create.getByRole("button", { name: "创建并加入发布任务", exact: true }).click();
  await expect(create).not.toBeVisible();
  const schedules = await (await request.get("/api/schedules")).json();
  expect(schedules.find((s: { draft_id: string }) => s.draft_id === draft.id).account_id).toBe(douyinId);
  const scheduleRow = page.getByRole("row").filter({ hasText: draft.title });
  await scheduleRow.getByRole("button", { name: "详情" }).click();
  await expect(page.getByRole("heading", { name: "微信生态 · 一题六触点" })).toHaveCount(0);
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();
  await scheduleRow.getByRole("button", { name: "查看发布任务" }).click();
  await expect(page.getByRole("heading", { name: "发布任务", exact: true })).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByText("已推草稿箱")).toBeVisible();
  await page.getByRole("button", { name: "一键转正式发布" }).first().click();
  await page.getByRole("dialog").getByRole("button", { name: "确认转正式发布" }).click();
  await expect(page.getByText("已发表").first()).toBeVisible();
  await expect(page.getByText(/已查询确认/).first()).toBeVisible();

  // 4. P1/P2 运营 -> 作品与数据: sync posts, check daily modal, visibility modify & disabled delete placeholder
  await page.getByRole("button", { name: "作品与数据", exact: true }).click();
  await page.getByLabel("选择账号").selectOption({ index: 1 });
  await page.getByRole("button", { name: "同步账号作品", exact: true }).click();
  await expect(page.getByText("小红书实测作品")).toBeVisible();
  const delPostBtn = page.getByRole("button", { name: "删除作品（暂不开放）" }).first();
  await expect(delPostBtn).toBeVisible();
  await expect(delPostBtn).toBeDisabled();
  await page.getByRole("button", { name: "分日明细" }).first().click();
  await expect(page.getByRole("dialog")).toContainText("2026-11-26");
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();
  await page.getByRole("button", { name: "改仅自己可见" }).first().click();
  await page.getByRole("dialog").getByRole("button", { name: "确认设为仅自己可见" }).click();

  // 5. P1 互动与监控: AI draft, session messages, monitor run, flow report, punish hide & disabled delete placeholder
  await page.getByRole("button", { name: "评论与私信", exact: true }).click();
  await expect(page.getByRole("heading", { name: /评论聚合/ })).toBeVisible();
  await expect(page.getByText("怎么联系购买")).toBeVisible();
  await page.getByRole("button", { name: "查看消息" }).first().click();
  await expect(page.getByRole("dialog")).toContainText("这个服务怎么收费");
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();

  await page.getByRole("button", { name: "监控与告警", exact: true }).click();
  await expect(page.getByRole("heading", { name: /账号异常与待办/ })).toBeVisible();
  await expect(page.getByText("测试异常作品")).toBeVisible();
  const delPunishBtn = page.locator("tr", { hasText: "测试异常作品" }).getByRole("button", { name: "删除作品（暂不开放）" });
  await expect(delPunishBtn).toBeVisible();
  await expect(delPunishBtn).toBeDisabled();
  await page.getByRole("button", { name: "立即执行一次" }).first().click();
  await page.getByRole("dialog").getByRole("button", { name: "确认立即执行" }).click();

  expect(errors).toEqual([]);
});
