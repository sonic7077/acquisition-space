import { expect, test, type Page } from "@playwright/test";

async function login(page: Page, username: string, password: string) {
  await page.goto("/");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码").fill(password);
  await page.getByRole("button", { name: "进入工作台" }).click();
  await expect(page.getByTitle("退出")).toBeVisible();
}

test("积分系统端到端：页面真实业务操作扣分、失败免扣退回、402弹窗、个人与管理员穿透联动", async ({ page, browser, request }) => {
  const password = "CreditsE2E-123!";
  const mockLlmUrl = process.env.MOCK_LLM_BASE_URL || "https://example.org/v1";

  const adminLogin = await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } });
  expect(adminLogin.ok()).toBeTruthy();

  const team = await (await request.post("/api/teams", { data: { name: "积分E2E团队" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "积分E2E IP", team_id: team.id } })).json();
  const setResp = await request.put("/api/settings", {
    data: {
      model: {
        enabled: true,
        base_url: mockLlmUrl,
        model: "gpt-4o-mini",
        api_key: "sk-e2e-dummy-key-123456",
      },
    },
  });
  expect(setResp.ok()).toBeTruthy();

  const leaderResp = await request.post("/api/users", {
    data: { username: "credits-leader", name: "积分团队长", password, role: "leader", team_id: team.id, ip_ids: [ip.id] },
  });
  expect(leaderResp.ok()).toBeTruthy();

  const memberResp = await request.post("/api/users", {
    data: { username: "credits-member", name: "积分队员", password, role: "member", team_id: team.id, ip_ids: [ip.id] },
  });
  expect(memberResp.ok()).toBeTruthy();

  // Member logs in, creates two own drafts (one normal for B04 deduction, one triggering mock upstream 500)
  const memberCtx = await browser.newContext();
  const memberPage = await memberCtx.newPage();
  await login(memberPage, "credits-member", password);
  await expect(memberPage.getByRole("button", { name: /可用积分 100/ })).toBeVisible();

  const createdDrafts = await memberPage.evaluate(async (ipId) => {
    const r1 = await fetch("/api/drafts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ip_id: ipId,
        title: "真实按钮扣分验证稿件",
        body: "## 一、核心要点\n这是一篇用于验证审稿页真实点击 **AI 修改建议** 按钮后成功扣减积分的完整测试文章正文内容。",
        skill: "gzh-writer",
        sources: [],
      }),
    });
    const r2 = await fetch("/api/drafts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ip_id: ipId,
        title: "失败退回验证稿件",
        body: "## 一、异常验证\n请模拟上游模型报错 fail_me_please 以验证积分失败免扣并自动解冻预扣。",
        skill: "gzh-writer",
        sources: [],
      }),
    });
    return { s1: r1.status, s2: r2.status };
  }, ip.id);
  expect(createdDrafts.s1).toBe(200);
  expect(createdDrafts.s2).toBe(200);

  // 1) Member clicks 审稿 -> selects draft -> clicks real "AI 修改建议" button -> deducts 5 (100 -> 95)
  await memberPage.getByRole("button", { name: "审稿", exact: true }).click();
  await memberPage.getByRole("button", { name: /真实按钮扣分验证稿件/ }).click();
  await memberPage.getByRole("button", { name: "AI 修改建议", exact: true }).click();
  await expect(memberPage.getByText("AI 修改建议已生成")).toBeVisible();
  // Top-bar credits pill updates automatically without navigating away
  await expect(memberPage.getByRole("button", { name: /可用积分 95/ })).toBeVisible();

  // 2) Member switches to failing draft -> clicks real "AI 修改建议" -> upstream returns 500 -> balance stays 95
  await memberPage.getByRole("button", { name: /失败退回验证稿件/ }).click();
  await memberPage.getByRole("button", { name: "AI 修改建议", exact: true }).click();
  await expect(memberPage.getByText(/模型服务返回 HTTP 500|请求失败|暂不可用/)).toBeVisible();
  await expect(memberPage.getByRole("button", { name: /可用积分 95/ })).toBeVisible();

  // 3) Member checks 个人积分: sees 初始发放 (+100), 执行扣减 (-5, 余额 95), and 子调用穿透
  await memberPage.getByRole("button", { name: "个人积分", exact: true }).click();
  await expect(memberPage.getByRole("cell", { name: "执行扣减" })).toBeVisible();
  await memberPage.getByRole("button", { name: "我的业务与外部调用明细", exact: true }).click();
  await expect(memberPage.locator("td", { hasText: "正常计费" }).first()).toBeVisible();
  await expect(memberPage.locator("td", { hasText: "失败免扣退回" }).first()).toBeVisible();

  // 4) Admin opens 积分管理 (6 Tabs), inspects 按用户统计 & 外部操作与成本明细 子调用穿透, then resets member to 2
  await login(page, "admin", "admin");
  await expect(page.getByRole("button", { name: "个人积分", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "积分管理", exact: true }).click();
  await expect(page.getByText("Blnk 账本状态")).toBeVisible();
  await page.getByRole("button", { name: "按用户统计", exact: true }).click();
  const memRow = page.getByRole("row").filter({ hasText: "credits-member" });
  await expect(memRow).toContainText("95");
  await expect(memRow).toContainText("1 次 / 5");

  // Drill into operations & sub_calls
  await memRow.getByRole("button", { name: "穿透明细", exact: true }).click();
  await expect(page.locator("td", { hasText: "正常计费" }).first()).toBeVisible();
  await expect(page.locator("td", { hasText: "失败免扣损费" }).first()).toBeVisible();
  await page.getByRole("button", { name: "子调用穿透", exact: true }).first().click();
  const dlg = page.getByRole("dialog");
  await expect(dlg.getByText("apikey_fan_text")).toBeVisible();
  await dlg.getByRole("button", { name: "关闭" }).click();

  // Check rules tab & funding batches CRUD
  await page.getByRole("button", { name: "积分规则配置", exact: true }).click();
  await expect(page.getByText("AI 封面 / 配图生成")).toBeVisible();
  await page.getByRole("button", { name: "采购与对账台账", exact: true }).click();
  await page.getByRole("button", { name: "+ 登记采购批次", exact: true }).click();
  await page.getByRole("button", { name: "保存批次", exact: true }).click();
  await expect(page.getByText("¥5.0000")).toBeVisible();

  // Admin resets credits-member down to 2
  await page.getByRole("button", { name: "按用户统计", exact: true }).click();
  const memRow2 = page.getByRole("row").filter({ hasText: "credits-member" });
  await memRow2.getByRole("button", { name: "重置积分", exact: true }).click();
  await page.getByRole("spinbutton").fill("2");
  await page.getByRole("button", { name: "确认提交", exact: true }).click();
  await expect(memRow2).toContainText("2");

  // Also check 用户管理 inline balance
  await page.getByRole("button", { name: "用户管理", exact: true }).click();
  await expect(page.getByRole("row").filter({ hasText: "credits-member" })).toContainText("2");

  // 5) Leader parity check (100 credits)
  const leaderCtx = await browser.newContext();
  const leaderPage = await leaderCtx.newPage();
  await login(leaderPage, "credits-leader", password);
  await expect(leaderPage.getByRole("button", { name: /可用积分 100/ })).toBeVisible();
  await leaderPage.getByRole("button", { name: "个人积分", exact: true }).click();
  await expect(leaderPage.getByText("初始发放").first()).toBeVisible();
  await leaderCtx.close();

  // 6) Member refreshes -> sees 可用积分 2 -> clicks real UI button "AI 修改建议" -> triggers 402 modal!
  await memberPage.getByRole("button", { name: "审稿", exact: true }).click();
  await expect(memberPage.getByRole("button", { name: /可用积分 2/ })).toBeVisible();
  await memberPage.getByRole("button", { name: /真实按钮扣分验证稿件/ }).click();
  await memberPage.getByRole("button", { name: "AI 修改建议", exact: true }).click();
  await expect(memberPage.getByText("积分不足，操作已拦截")).toBeVisible();
  await expect(memberPage.getByText("当前可用积分：2 · 本操作需要：5")).toBeVisible();
  await memberPage.getByRole("button", { name: "知道了", exact: true }).click();
  await memberCtx.close();
});
