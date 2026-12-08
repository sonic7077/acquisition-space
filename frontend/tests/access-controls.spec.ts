import { expect, test, type Page } from "@playwright/test";

async function login(page: Page, username: string, password: string) {
  await page.goto("/");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码").fill(password);
  await page.getByRole("button", { name: "进入工作台" }).click();
  await expect(page.getByTitle("退出")).toBeVisible();
}

test("新增和编辑用户时只有队员可以选择团队", async ({ page }) => {
  await login(page, "admin", "admin");
  await page.getByRole("button", { name: "用户管理", exact: true }).click();
  await page.getByRole("button", { name: "新增用户", exact: true }).click();
  const role = page.getByRole("combobox", { name: "角色", exact: true });
  const team = page.getByRole("combobox", { name: "所属团队", exact: true });
  await expect(team).toBeVisible();
  await expect(team.getByRole("option", { name: /全局/ })).toHaveCount(0);
  await role.selectOption("admin");
  await expect(team).toHaveCount(0);
  await role.selectOption("leader");
  await expect(team).toHaveCount(0);
  await page.getByLabel("姓名", { exact: true }).fill("归属验证团队长");
  await page.getByLabel("登录名", { exact: true }).fill("assignment-leader");
  await page.getByLabel(/初始密码/).fill("Assignment-123!");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  const leader = page.getByRole("row").filter({ hasText: "assignment-leader" });
  await expect(leader).toContainText("归属验证团队长的团队");
  await leader.getByRole("button", { name: "编辑", exact: true }).click();
  await expect(team).toHaveCount(0);
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(role).toHaveCount(0);

  await page.getByRole("button", { name: "新增用户", exact: true }).click();
  await expect(team).toHaveValue("");
  await page.getByLabel("姓名", { exact: true }).fill("归属验证队员");
  await page.getByLabel("登录名", { exact: true }).fill("assignment-member");
  await page.getByLabel(/初始密码/).fill("Assignment-123!");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  const member = page.getByRole("row").filter({ hasText: "assignment-member" });
  await expect(member.getByRole("cell", { name: "直属管理员", exact: true })).toBeVisible();
  await member.getByRole("button", { name: "编辑", exact: true }).click();
  await team.selectOption({ label: "归属验证团队长的团队" });
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(member).toContainText("归属验证团队长的团队");
});

test("管理员开关角色功能，团队长定向分享，队员只能查看授权范围", async ({ page, browser, request }) => {
  const password = "Permission-123!";
  const adminLogin = await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } });
  expect(adminLogin.ok()).toBeTruthy();
  const team = await (await request.post("/api/teams", { data: { name: "权限验证组" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "权限验证 IP", team_id: team.id } })).json();
  for (const role of ["leader", "member"]) {
    const response = await request.post("/api/users", { data: {
      username: `access-${role}`, name: `验证-${role}`, password, role, team_id: team.id, ip_ids: [ip.id],
    } });
    expect(response.ok()).toBeTruthy();
  }
  const leaderContext = await browser.newContext();
  const memberContext = await browser.newContext();
  const leader = await leaderContext.newPage();
  const member = await memberContext.newPage();

  await login(leader, "access-leader", password);
  await expect(leader).toHaveURL(/#help$/);
  await expect(leader.getByRole("heading", { name: "使用说明", exact: true })).toBeVisible();
  const record = await leader.request.post("/api/records/materials", { data: {
    ip_id: ip.id, title: "团队长的分享素材", platform: "抖音",
  } });
  expect(record.ok()).toBeTruthy();
  await login(member, "access-member", password);
  await expect(member).toHaveURL(/#help$/);
  await expect(member.getByRole("heading", { name: "使用说明", exact: true })).toBeVisible();
  await expect(member.getByRole("img", { name: "获客空间六步光流管道动态流程图" })).toBeVisible();
  await member.getByRole("button", { name: "暂停演示" }).click();
  await expect(member.getByRole("button", { name: "自动演示" })).toBeVisible();
  await member.getByRole("button", { name: /第 4 步 备媒体/ }).click();
  await expect(member.getByRole("heading", { name: "备媒体 · 衍生子稿 + AI 视频封面" })).toBeVisible();
  await expect(member.getByRole("button", { name: "前往待发布任务" })).toBeVisible();
  await member.getByRole("button", { name: "选题库", exact: true }).click();
  await expect(member.getByRole("heading", { name: "爆款素材", exact: true })).toBeVisible();
  await expect(member.locator(".topics-table")).toHaveCount(0);

  await leader.getByRole("button", { name: "数据分享", exact: true }).click();
  await expect(leader.getByRole("button", { name: "权限控制", exact: true })).toHaveCount(0);
  const checkbox = leader.getByRole("checkbox", { name: /分享给 验证-member/ });
  await checkbox.check();
  await leader.getByRole("button", { name: "保存分享", exact: true }).click();
  await expect(leader.getByRole("status").filter({ hasText: "数据分享已保存" })).toBeVisible();
  await member.getByRole("button", { name: "刷新", exact: true }).click();
  await expect(member.locator(".topics-table")).toContainText("团队长的分享素材");
  await checkbox.uncheck();
  await leader.getByRole("button", { name: "保存分享", exact: true }).click();
  await expect(leader.getByRole("button", { name: "保存分享", exact: true })).toBeDisabled();
  await member.getByRole("button", { name: "刷新", exact: true }).click();
  await expect(member.locator(".topics-table")).toHaveCount(0);

  await login(page, "admin", "admin");
  await page.getByRole("button", { name: "用户管理", exact: true }).click();
  await page.getByRole("button", { name: "权限控制", exact: true }).click();
  const feature = page.getByRole("checkbox", { name: "选题库", exact: true });
  await feature.uncheck();
  await page.getByRole("button", { name: "保存权限", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "功能权限已保存" })).toBeVisible();
  await member.reload();
  await expect(member.getByRole("heading", { name: "当前角色未获授权", exact: true })).toBeVisible();
  await expect(member.getByRole("button", { name: "选题库", exact: true })).toHaveCount(0);

  await feature.check();
  await page.getByRole("button", { name: "保存权限", exact: true }).click();
  await expect(page.getByRole("button", { name: "保存权限", exact: true })).toBeDisabled();
  await member.reload();
  await expect(member.getByRole("button", { name: "选题库", exact: true })).toBeVisible();
  await leaderContext.close();
  await memberContext.close();
});
