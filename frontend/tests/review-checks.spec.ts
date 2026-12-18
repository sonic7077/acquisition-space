import { expect, test } from "@playwright/test";

test("编辑口播时实时检查格式和对标重合度，保存前原稿不变", async ({ page, request }) => {
  expect((await request.post("/api/auth/login", {
    data: { username: "admin", password: "admin" },
  })).ok()).toBe(true);
  const team = await (await request.post("/api/teams", { data: { name: "审稿体检验收组" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "审稿体检IP", team_id: team.id } })).json();
  const reference = "甲乙丙丁，戊己庚辛。春夏秋冬东西南北前后。";
  const saved = await (await request.post("/api/drafts", {
    data: { ip_id: ip.id, skill: "viral-rewrite-writer", title: "来源核对", body: reference, reference },
  })).json();

  await page.goto("/#drafts");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.locator(".draft-item").filter({ hasText: saved.title }).click();
  const report = page.getByRole("region", { name: "和对标逐字稿的重合度" });
  await expect(report).toContainText("100% 超过 8%");
  const matches = report.getByRole("list", { name: "命中原句" }).getByRole("listitem");
  await expect(matches).toHaveCount(2);
  await expect(matches.first()).toContainText("春夏秋冬东西南北前后。");
  await expect(matches.nth(1)).toContainText("甲乙丙丁，戊己庚辛。");
  await expect(matches.nth(1).locator("mark")).toHaveText("甲乙丙丁戊己庚辛");
  await expect(matches.nth(1)).toContainText("8 字");
  await expect(report).toContainText("命中 18 / 18 字");
  await expect(page.getByRole("button", { name: "提词器", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "编辑文案", exact: true }).click();
  const editor = page.getByRole("dialog", { name: "编辑稿件", exact: true });
  await editor.getByLabel("标题", { exact: true }).fill("这是一个已经写到十六个字以上的测试标题");
  await editor.getByLabel("正文", { exact: true }).fill("先核对合同——随后到评 论 区私信领取资料。");
  const live = editor.getByRole("region", { name: "和对标逐字稿的重合度" });
  await expect(live).toContainText("0% 未超过 8%");
  const source = editor.getByLabel("对标逐字稿（复刻必填）", { exact: true });
  await source.fill("");
  await expect(live).toContainText("等待提供对标逐字稿");
  await expect(live).not.toContainText("0%");
  await source.fill(reference);
  await expect(editor.getByRole("region", { name: "规则体检" })).toContainText("私信领");
  await expect(editor.getByRole("region", { name: "规则体检" })).toContainText(/上限 16 字/);
  await expect(editor.getByRole("region", { name: "规则体检" })).toContainText("提示");
  await expect(editor.getByRole("button", { name: "AI 修改建议", exact: true })).toBeVisible();
  const detail = await (await request.get("/api/drafts/" + saved.id)).json();
  expect(detail.body).toBe(reference);

  await editor.getByLabel("标题", { exact: true }).fill("如何看合同");
  await editor.getByLabel("正文", { exact: true }).fill("先核对合同。步骤已整理成《家庭保单检查清单》一份。");
  await editor.getByRole("combobox", { name: "事实核验状态", exact: true }).selectOption("none");
  await expect(editor.getByRole("region", { name: "规则体检" })).toContainText("全部通过");
  await expect(editor.getByRole("button", { name: "AI 修改建议", exact: true })).toHaveCount(0);
  await editor.getByRole("button", { name: "保存新版本", exact: true }).click();
  await expect(editor).not.toBeVisible();
  await expect(report).toContainText("0% 未超过 8%");
  await page.getByRole("button", { name: "批准通过", exact: true }).click();
  await expect(page.getByText("当前版本已批准", { exact: true })).toBeVisible();
});

test("审稿操作横排，直接编辑并保存口播正文", async ({ page, request }) => {
  await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } });
  const ip = await (await request.post("/api/ips", { data: { name: "提词器编辑验收" } })).json();
  const saved = await (await request.post("/api/drafts", {
    data: { ip_id: ip.id, title: "核对保障", body: "先读原来的口播。", publish_copy: "发布文案保留" },
  })).json();
  const approval = await request.post(`/api/drafts/${saved.id}/approve`, { data: { version: 1 } });
  expect(approval.ok()).toBe(true);
  await page.goto("/#drafts");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.locator(".draft-item").filter({ hasText: saved.title }).click();
  await page.setViewportSize({ width: 390, height: 800 });
  const actions = page.locator(".draft-heading .button-row");
  for (const name of ["编辑稿件", "用写手改编", "用辅助写手分析", "退回"]) {
    await expect(actions.getByRole("button", { name, exact: true })).toHaveCount(0);
  }
  await expect(page.getByRole("button", { name: "提词器", exact: true })).toHaveCount(0);
  const tops = await actions.getByRole("button").evaluateAll(buttons => buttons.map(button => button.getBoundingClientRect().top));
  expect(new Set(tops).size).toBe(1);
  expect(await actions.evaluate(row => row.scrollWidth <= row.clientWidth)).toBe(true);
  await page.getByRole("button", { name: "编辑文案", exact: true }).click();
  const editor = page.getByRole("dialog", { name: "编辑稿件" });
  await editor.getByLabel("正文", { exact: true }).fill("重新核对合同中的保障责任。");
  await editor.getByRole("button", { name: "保存新版本", exact: true }).click();
  await expect(page.locator(".script-body")).toHaveText("重新核对合同中的保障责任。");
  const draft = await (await request.get("/api/drafts/" + saved.id)).json();
  expect(draft).toMatchObject({
    version: 2, body: "重新核对合同中的保障责任。", publish_copy: "发布文案保留", approved_version: null,
  });
});

test("稿件体检定位排版标记，预填清理结果并由审核人保存", async ({ page, request }) => {
  expect((await request.post("/api/auth/login", {
    data: { username: "admin", password: "admin" },
  })).ok()).toBe(true);
  const ip = await (await request.post("/api/ips", { data: { name: "排版验收" } })).json();
  const body = "看医疗险前先查这三处。\n\n## 一、先核对保障范围\n再看看**免赔额**。";
  const saved = await (await request.post("/api/drafts", { data: {
    ip_id: ip.id, title: "先检查医疗险", skill: "gzh-writer",
    body, publish_copy: "检查保障范围 #医疗险", fact_status: "none",
  } })).json();
  const path = "/api/drafts/" + saved.id;

  await page.goto("/#drafts");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.locator(".draft-item").filter({ hasText: saved.title }).click();
  const report = page.getByRole("region", { name: "规则体检" });
  await expect(report).toContainText("排版标记检查");
  await expect(report).toContainText("正文第 3 行");
  await expect(report).toContainText("## 一、先核对保障范围");
  await expect(page.getByRole("button", { name: "批准通过", exact: true })).toBeDisabled();
  await report.getByRole("button", { name: "清理排版标记", exact: true }).click();
  const editor = page.getByRole("dialog", { name: "编辑稿件", exact: true });
  await expect(editor.getByLabel("正文", { exact: true })).toHaveValue(
    "看医疗险前先查这三处。\n\n一、先核对保障范围\n再看看免赔额。",
  );
  await expect(editor.getByLabel("简述", { exact: true })).toHaveValue("检查保障范围 #医疗险");
  expect((await (await request.get(path)).json()).body).toBe(body);
  await expect(editor.getByRole("region", { name: "规则体检" })).toContainText("全部通过");
  await expect(editor.getByRole("button", { name: "AI 修改建议", exact: true })).toHaveCount(0);
  await editor.getByRole("button", { name: "保存新版本", exact: true }).click();
  await expect(editor).toBeHidden();
  await expect(page.locator(".script-body")).not.toContainText("##");
  await page.getByRole("button", { name: "批准通过", exact: true }).click();
  await expect(page.getByText("当前版本已批准", { exact: true })).toBeVisible();
  expect((await (await request.get(path)).json()).approved_version).toBe(2);
});
