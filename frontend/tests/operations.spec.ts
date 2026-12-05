import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test, expect } from "@playwright/test";
import { runPublishTickOnce, startE2ELocalAgent } from "./helpers/localAgent";

test("运营主菜单、1对1本机执行端、零上传本机路径素材、三层发布参数、草稿派发与作品清洗", async ({
  page,
  request,
  baseURL,
}) => {
  test.setTimeout(120_000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));

  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await expect(page.getByRole("heading", { name: "工作台", exact: true })).toBeVisible();

  // There is a single publishing entry in the navigation (PR #5 merged 发布排期 into 发布任务).
  await expect(page.getByRole("button", { name: "发布排期", exact: true })).toHaveCount(0);
  for (const label of ["待发布任务", "账号与授权", "授权中心", "发布任务", "作品与数据", "评论与私信", "监控与告警"]) {
    await expect(page.getByRole("button", { name: label, exact: true })).toBeVisible();
  }

  await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } });

  // Seed team, IP, knowledge (new 8-category taxonomy), approved draft via API
  const team = await (await request.post("/api/teams", { data: { name: "运营E2E团队" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "运营E2E-IP", team_id: team.id } })).json();
  const up = await request.post("/api/knowledge/preview", {
    multipart: {
      category_id: "product-medical-standard",
      files: { name: "facts.md", mimeType: "text/markdown", buffer: Buffer.from("Transparent consulting facts.") },
    },
  });
  expect(up.ok()).toBeTruthy();
  const batch = await up.json();
  const confirmResp = await request.post("/api/knowledge/confirm", { data: { batch_id: batch.id } });
  expect(confirmResp.ok()).toBeTruthy();
  const doc = (await confirmResp.json()).items[0];
  await request.patch(`/api/knowledge/${doc.id}`, { data: { status: "verified" } });
  let draft = await (
    await request.post("/api/drafts", {
      data: {
        ip_id: ip.id,
        title: "运营联调稿件",
        body: "基于事实核验的测试内容。",
        sources: [{ id: doc.id, hash: doc.hash, title: doc.title }],
      },
    })
  ).json();
  draft = await (await request.post(`/api/drafts/${draft.id}/approve`, { data: { version: draft.version } })).json();

  const agent = await startE2ELocalAgent(request, baseURL || "http://127.0.0.1:8001", "运营E2E本机");
  const tmpMediaDir = fs.mkdtempSync(path.join(os.tmpdir(), "acq-e2e-media-"));
  const localVideoPath = path.join(tmpMediaDir, "local-demo.mp4");
  fs.writeFileSync(
    localVideoPath,
    Buffer.concat([Buffer.from([0, 0, 0, 24]), Buffer.from("ftypmp42"), Buffer.alloc(64)]),
  );

  try {
    // 1. Settings -> 发布执行器: 1:1 local companion panel, rename, pairing command, custom OS URLs & deploy modal
    await page.getByRole("button", { name: "系统设置", exact: true }).click();
    await expect(page.getByRole("button", { name: "媒体上传与存储", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "发布执行器", exact: true }).click();
    await expect(page.getByText(/1:1 本机伴生模式/).first()).toBeVisible();
    await expect(page.getByLabel("执行模式")).toHaveCount(0);

    await page.locator("tr", { hasText: "运营E2E本机" }).getByRole("button", { name: "改名" }).click();
    await page.getByLabel("编辑执行端名称").fill("办公室工作电脑");
    await page.getByRole("button", { name: "保存", exact: true }).click();
    const renamedRow = page.locator("tr", { hasText: "办公室工作电脑" });
    await expect(renamedRow).toBeVisible();
    await expect(renamedRow).toContainText("Agent v3.0.0");
    await expect(renamedRow).toContainText("最新");
    await expect(renamedRow).toContainText("发布端 MCP 3.1.0");
    await expect(renamedRow.getByRole("button", { name: "一键升级" })).toBeVisible();

    await page.getByLabel("自定义执行端名称").fill("家里迷你主机");
    await page.getByRole("button", { name: "生成本机执行端配对命令", exact: true }).click();
    await expect(page.locator("pre")).toContainText("executor/vcat_agent.py");
    await expect(page.locator("pre")).toContainText("家里迷你主机");

    await page.getByLabel("Agent下载地址-windows_x64").fill("https://mirrors.example.com/vcat-win.zip");
    await page.getByRole("button", { name: "保存下载地址", exact: true }).click();
    await expect(page.getByLabel("Agent下载地址-windows_x64")).toHaveValue("https://mirrors.example.com/vcat-win.zip");

    await page.getByRole("button", { name: /部署 \/ 配对本机执行端/ }).click();
    const deployDlg = page.getByRole("dialog", { name: "部署 / 配对我的本机执行端" });
    await deployDlg.getByRole("button", { name: "Windows 10/11 (x64)", exact: true }).click();
    await expect(deployDlg.getByLabel("Agent下载URL")).toHaveValue("https://mirrors.example.com/vcat-win.zip");
    await deployDlg.getByLabel("部署节点名称").fill("办公室Win11部署机");
    await deployDlg.getByRole("button", { name: "生成一键安装与配对命令" }).click();
    await expect(deployDlg.getByRole("button", { name: /下载安装脚本/ })).toBeVisible();
    await expect(deployDlg.locator("pre")).toContainText("--register-only");
    await deployDlg.getByRole("button", { name: "关闭" }).click();
    await page.getByRole("button", { name: "恢复默认地址", exact: true }).click();

    // Header live status capsule & popover
    await page.getByRole("button", { name: /本机执行端状态/ }).click();
    const execPop = page.getByRole("dialog", { name: "本机执行端状态面板" });
    await expect(execPop).toContainText("办公室工作电脑");
    await expect(execPop).toContainText("Agent v3.0.0");
    await execPop.getByRole("button", { name: "关闭" }).click();

    // 2. 待发布任务: open approved draft -> upload drawer -> zero-upload local path registration via loopback helper
    await page.getByRole("button", { name: "待发布任务", exact: true }).click();
    await page.getByRole("button", { name: draft.title, exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "选择上传" }).click();
    const uploadDlg = page.getByRole("dialog", { name: "媒体上传" });
    await expect(uploadDlg.getByText("自主上传（本机路径 · 零上传）")).toBeVisible();
    await uploadDlg.getByText("兜底方式：手动粘贴本机绝对路径（每行一个路径）").click();
    await uploadDlg.getByLabel("本机文件绝对路径").fill(localVideoPath);
    await uploadDlg.getByRole("button", { name: "校验本机路径并零上传登记" }).click();
    await uploadDlg.getByRole("button", { name: "关闭", exact: true }).click();
    const localRow = page.locator("tr", { hasText: "local-demo.mp4" });
    await expect(localRow).toBeVisible();
    await expect(localRow).toContainText("本机路径·零上传");

    // 3. 运营 -> 账号与授权: zero promoter section, sync business accounts, bind/unbind/rebind, QR login, remove & Channels verify
    await page.getByRole("button", { name: "账号与授权", exact: true }).click();
    await expect(page.getByText("我的本机执行端", { exact: true })).toBeVisible();
    await expect(page.getByText("渠道推广器账号管理")).toHaveCount(0);
    await page.getByRole("button", { name: "同步业务账号", exact: true }).click();
    await expect(page.getByText("测试抖音号")).toBeVisible();
    await expect(page.getByText("测试视频号")).toBeVisible();

    await page.locator("tr", { hasText: "测试抖音号" }).getByRole("button", { name: "绑定IP" }).click();
    await page.getByRole("dialog").getByLabel("目标授权IP").selectOption(ip.id);
    await page.getByRole("dialog").getByRole("button", { name: "保存绑定" }).click();

    await page.locator("tr", { hasText: "测试抖音号" }).getByRole("button", { name: "解绑IP" }).click();
    await page.locator("tr", { hasText: "测试抖音号" }).getByRole("button", { name: "绑定IP" }).click();
    await page.getByRole("dialog").getByLabel("目标授权IP").selectOption(ip.id);
    await page.getByRole("dialog").getByRole("button", { name: "保存绑定" }).click();

    await page.getByRole("button", { name: "扫码新增账号", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "生成登录链接 / 二维码" }).click();
    await expect(page.getByRole("dialog").getByAltText("平台登录二维码")).toBeVisible();
    await page.getByRole("dialog").getByRole("button", { name: "取消并回收链接" }).click();

    await page.locator("tr", { hasText: "测试小红书" }).getByRole("button", { name: "移除账号" }).click();
    await page.getByRole("dialog").getByPlaceholder("测试小红书").fill("测试小红书");
    await page.getByRole("dialog").getByRole("button", { name: "确认移除", exact: true }).click();
    await expect(page.locator("tr", { hasText: "测试小红书" })).toHaveCount(0);
    await page.getByLabel("显示已移除/逻辑删除").check();
    await expect(page.locator("tr", { hasText: "测试小红书" })).toContainText("已移除");
    await page.getByLabel("显示已移除/逻辑删除").uncheck();

    // Trigger Channels face verify link -> navigates to 授权中心, shows QR PNG & allows cancel
    await page.locator("tr", { hasText: "测试视频号" }).getByRole("button", { name: "扫脸验证" }).click();
    await expect(page.getByRole("heading", { name: "授权中心", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "展示二维码" }).first().click();
    const qrImg = page.locator("img.ops-qr-img");
    await expect(qrImg).toBeVisible();
    await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();
    await page.getByRole("button", { name: "取消待办" }).first().click();

    // 4. 发布任务: create via unified PublishTaskForm with 3-layer publish options & local zero-upload tag
    await page.getByRole("button", { name: "发布任务", exact: true }).click();
    await page.getByRole("button", { name: "新建发布任务" }).click();
    const create = page.getByRole("dialog", { name: "新建发布任务" });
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
    await expect(create.getByLabel("发布标题")).toHaveValue(draft.title);
    await expect(create.getByText(/local-demo\.mp4/).first()).toBeVisible();
    await expect(create.getByText("本机路径·零上传")).toBeVisible();
    await create.getByLabel(/话题标签/).fill("#联调测试 #零上传");
    await create.getByLabel("执行方式").selectOption("immediate_draft");
    await expect(create.getByLabel("计划时间（北京时间）")).toHaveCount(0);
    await create.getByRole("button", { name: "创建发布任务", exact: true }).click();
    await expect(create).not.toBeVisible();
    const schedules = await (await request.get("/api/schedules")).json();
    expect(schedules.find((s: { draft_id: string }) => s.draft_id === draft.id).account_id).toBe(douyinId);

    runPublishTickOnce();
    await page.getByRole("button", { name: "刷新", exact: true }).first().click();

    const scheduleRow = page.getByRole("row").filter({ hasText: draft.title });
    await scheduleRow.getByRole("button", { name: "详情" }).click();
    await expect(page.getByRole("heading", { name: "微信生态 · 一题六触点" })).toHaveCount(0);
    await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();
    await expect(page.getByRole("heading", { name: "发布任务", exact: true })).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByText("已推草稿箱")).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "一键转正式发布" }).first().click();
    await page.getByRole("dialog").getByRole("button", { name: "确认转正式发布" }).click();
    await expect(page.getByText("已发表").first()).toBeVisible();
    await expect(page.getByText(/已查询确认/).first()).toBeVisible();

    // 5. 运营 -> 作品与数据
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

    // 6. 互动与监控
    await page.getByRole("button", { name: "评论与私信", exact: true }).click();
    await expect(page.getByRole("heading", { name: /评论聚合/ })).toBeVisible();
    await expect(page.getByText("怎么联系购买")).toBeVisible();
    await page.getByRole("button", { name: "查看消息" }).first().click();
    await expect(page.getByRole("dialog")).toContainText("这个服务怎么收费");
    await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();

    await page.getByRole("button", { name: "监控与告警", exact: true }).click();
    await expect(page.getByRole("heading", { name: /账号异常与待办/ })).toBeVisible();
    await expect(page.getByText("测试异常作品")).toBeVisible();
    const delPunishBtn = page
      .locator("tr", { hasText: "测试异常作品" })
      .getByRole("button", { name: "删除作品（暂不开放）" });
    await expect(delPunishBtn).toBeVisible();
    await expect(delPunishBtn).toBeDisabled();
    await page.getByRole("button", { name: "立即执行一次" }).first().click();
    await page.getByRole("dialog").getByRole("button", { name: "确认立即执行" }).click();

    expect(errors).toEqual([]);
  } finally {
    await agent.stop();
    fs.rmSync(tmpMediaDir, { recursive: true, force: true });
  }
});
