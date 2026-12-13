import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test, expect } from "@playwright/test";
import { startE2ELocalAgent } from "./helpers/localAgent";

test("业务账号掉线高亮、全局提醒胶囊、多页名称旁微型登录角标与原地扫码重登闭环", async ({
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

  await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } });

  // Seed team, IP, knowledge, approved draft + local video asset so PublishTaskForm can load accounts
  const team = await (await request.post("/api/teams", { data: { name: "重登E2E团队" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "重登E2E-IP", team_id: team.id } })).json();
  const up = await request.post("/api/knowledge/preview", {
    multipart: {
      category_id: "product-medical-standard",
      files: { name: "facts.md", mimeType: "text/markdown", buffer: Buffer.from("Verified fact for relogin E2E.") },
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
        title: "重登联调测试稿件",
        fact_status: "none",
        body: "基于事实核验的测试正文。",
        sources: [{ id: doc.id, hash: doc.hash, title: doc.title }],
      },
    })
  ).json();
  const approval = await request.post(`/api/drafts/${draft.id}/approve`, { data: { version: draft.version } });
  expect(approval.ok()).toBeTruthy();
  draft = await approval.json();

  const agent = await startE2ELocalAgent(request, baseURL || "http://127.0.0.1:8011", "重登E2E本机");

  try {
    // 1. Sync accounts from mock MCP via real paired agent
    const syncResp = await request.post("/api/ops/accounts/sync", { data: { node_id: agent.nodeId } });
    expect(syncResp.ok(), await syncResp.text()).toBeTruthy();
    const accounts = (await syncResp.json()).accounts as Array<any>;
    const dyAcc = accounts.find((a) => a.vendor_uid === "dy_001");
    expect(dyAcc).toBeTruthy();

    // 2. Read real agent credentials from stateDir and send heartbeat snapshot marking dy_001 as 登录失效
    const credsPath = path.join(agent.stateDir, "node_credentials.json");
    const creds = JSON.parse(fs.readFileSync(credsPath, "utf-8"));
    const hbExpired = await request.post("/internal/agents/heartbeat", {
      headers: { Authorization: `Bearer ${creds.node_secret}` },
      data: {
        mcp_ready: true,
        vcat_version: "3.1.0",
        local_port: agent.localPort,
        accounts_snapshot: [
          {
            uid: "dy_001",
            platform: "Douyin",
            nickname: "测试抖音号",
            login_status: "登录失效",
          },
        ],
      },
    });
    expect(hbExpired.ok(), await hbExpired.text()).toBeTruthy();
    const hbJson = await hbExpired.json();
    expect(hbJson.accounts_synced).toBe(1);
    expect(hbJson.accounts_changed).toBe(1);

    // 3. Refresh page to immediately fetch /api/notifications -> verify global nav badge & header pill
    await page.getByRole("button", { name: "刷新", exact: true }).click();
    await expect(page.getByTestId("expired-accounts-nav-badge")).toHaveText("1");
    const headerPill = page.getByTestId("expired-accounts-header-pill");
    await expect(headerPill).toBeVisible();
    await expect(headerPill).toContainText("1 个账号未登录");

    // Open header popover -> verify expired account & quick login badge
    await headerPill.click();
    const popover = page.getByRole("dialog", { name: "未登录业务账号快捷处理" });
    await expect(popover).toBeVisible();
    await expect(popover).toContainText("测试抖音号");
    await popover.getByRole("button", { name: "关闭" }).click();

    // 4. Verify in 监控与告警 page: account name is highlighted and has micro login badge inline
    await page.getByRole("button", { name: "监控与告警", exact: true }).click();
    const monitorLoginBadge = page.getByTestId(`acc-login-badge-${dyAcc.id}`);
    await expect(monitorLoginBadge).toBeVisible();
    await expect(monitorLoginBadge).toHaveText("登录");

    // 5. Verify in 发布任务 -> 新建发布任务 modal: expired account is visible (not hidden) with inline relogin strip
    await page.getByRole("button", { name: "发布任务", exact: true }).click();
    await page.getByRole("button", { name: "新建发布任务" }).click();
    const createDlg = page.getByRole("dialog", { name: "新建发布任务" });
    await expect(createDlg).toBeVisible();
    await createDlg.locator('select[name="draft_id"]').selectOption(draft.id);
    const accSelect = createDlg.locator('select[name="account_id"]');
    await expect(accSelect).toContainText("测试抖音号");
    await expect(createDlg.getByTestId(`acc-login-badge-${dyAcc.id}`)).toBeVisible();

    // 6. Click the micro login badge RIGHT INSIDE the form -> GlobalReloginModal opens on top without leaving page!
    await createDlg.getByTestId(`acc-login-badge-${dyAcc.id}`).click();
    const reloginDlg = page.getByRole("dialog", { name: /扫码重登 · 测试抖音号/ });
    await expect(reloginDlg).toBeVisible();
    await expect(reloginDlg.locator("iframe")).toBeVisible({ timeout: 15_000 });

    // Confirm relogin (mock MCP keeps dy_001 as 登录有效 so poll succeeds & refreshes state)
    await reloginDlg.getByRole("button", { name: "我已完成重登 · 刷新状态" }).click();
    await expect(reloginDlg).toContainText("已完成重登并刷新账号", { timeout: 15_000 });
    await expect(reloginDlg).toBeHidden({ timeout: 10_000 });

    // 7. Global nav badge & header pill disappear automatically, and account in PublishTaskForm is now ready!
    await expect(page.getByTestId("expired-accounts-header-pill")).toHaveCount(0);
    await expect(page.getByTestId("expired-accounts-nav-badge")).toHaveCount(0);
    await expect(createDlg).toBeVisible();
    await expect(createDlg.getByTestId(`acc-login-badge-${dyAcc.id}`)).toHaveCount(0);

    expect(errors).toEqual([]);
  } finally {
    await agent.stop();
  }
});
