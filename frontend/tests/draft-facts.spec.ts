import { expect, test, type Page } from "@playwright/test";

async function openDraftSettings(page: Page) {
  await page.getByRole("button", { name: "提词器", exact: true }).click();
  const teleprompter = page.getByRole("dialog", { name: /提词器/ });
  await teleprompter.getByRole("button", { name: "编辑文案", exact: true }).click();
  await teleprompter.getByRole("button", { name: "稿件设置", exact: true }).click();
}

test("从审稿规则定位事实状态，人工保存后才能批准", async ({ page, request }) => {
  expect((await request.post("/api/auth/login", {
    data: { username: "admin", password: "admin" },
  })).ok()).toBe(true);
  const team = await (await request.post("/api/teams", { data: { name: "事实核验验收组" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "事实核验IP", team_id: team.id } })).json();
  const batch = await (await request.post("/api/knowledge/preview", { multipart: {
    category_id: "product-medical-standard",
    files: { name: "事实核验资料.md", mimeType: "text/markdown", buffer: Buffer.from("核对条款后确认服务范围。") },
  } })).json();
  const { items: [source] } = await (await request.post("/api/knowledge/confirm", {
    data: { batch_id: batch.id },
  })).json();
  expect((await request.patch(`/api/knowledge/${source.id}`, { data: { status: "verified" } })).ok()).toBe(true);
  const draft = await (await request.post("/api/drafts", {
    data: { ip_id: ip.id, skill: "gzh-writer", title: "核验正文", body: "资料说明以当前宣传页为准。", fact_status: "pending", source_ids: [source.id] },
  })).json();

  await page.goto("/#drafts");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.locator(".draft-item").filter({ hasText: draft.title }).click();
  await expect(page.locator(".draft-heading")).toContainText("写手类型：公众号");
  const rules = page.getByRole("region", { name: "规则体检" });
  await rules.getByRole("button", { name: "去核验事实", exact: true }).click();
  const editor = page.getByRole("dialog", { name: "编辑稿件" });
  const facts = editor.getByRole("combobox", { name: "事实核验状态", exact: true });
  await expect(facts).toBeFocused();
  await expect(editor.getByRole("checkbox", { name: "事实核验资料" })).toBeChecked();
  await expect(facts).toHaveValue("pending");
  await facts.selectOption("verified");
  await editor.getByLabel("正文", { exact: true }).fill("核对责任范围时，请根据现行合同条款逐项确认。");
  await expect(facts).toHaveValue("pending");
  await facts.selectOption("verified");
  expect((await (await request.get(`/api/drafts/${draft.id}`)).json()).fact_status).toBe("pending");
  await editor.getByRole("button", { name: "保存新版本", exact: true }).click();
  await expect(editor).toBeHidden();
  await expect(page.getByText("事实：已核实", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "批准通过", exact: true }).click();
  await expect(page.getByText("当前版本已批准", { exact: true })).toBeVisible();
  const approved = await (await request.get(`/api/drafts/${draft.id}`)).json();
  expect(approved.approved_version).toBe(2);
  expect(approved.source_ids).toEqual([source.id]);

  await openDraftSettings(page);
  await editor.getByLabel("正文", { exact: true }).fill("咨询前请查看当前有效的服务约定。");
  await expect(facts).toHaveValue("pending");
  await facts.selectOption("verified");
  await editor.getByRole("button", { name: "保存新版本", exact: true }).click();
  await expect(editor).toBeHidden();
  const rechecked = await (await request.get(`/api/drafts/${draft.id}`)).json();
  expect(rechecked.fact_status).toBe("verified");
  expect(rechecked.approved_version).toBeNull();

  await openDraftSettings(page);
  await editor.getByLabel("正文", { exact: true }).fill("这一段编辑内容需要保留。");
  const updatedElsewhere = await request.patch(`/api/drafts/${draft.id}`, {
    data: { version: rechecked.version, cover: "另一标签页更新" },
  });
  expect(updatedElsewhere.ok()).toBe(true);
  await editor.getByRole("button", { name: "保存新版本", exact: true }).click();
  await expect(editor.getByRole("alert")).toContainText("稿件已经变更");
  await expect(editor.getByLabel("正文", { exact: true })).toHaveValue("这一段编辑内容需要保留。");
  await expect(editor.getByRole("button", { name: "保存新版本", exact: true })).toBeEnabled();
});

test("队员编辑已核验稿件时保留无事实改动的核验，正文改动转待核实", async ({ page, request }) => {
  expect((await request.post("/api/auth/login", {
    data: { username: "admin", password: "admin" },
  })).ok()).toBe(true);
  const team = await (await request.post("/api/teams", { data: { name: "核验队员组" } })).json();
  const ip = await (await request.post("/api/ips", { data: { name: "核验队员IP", team_id: team.id } })).json();
  const username = `fact_member_${Date.now()}`;
  const password = "Facts-123456!";
  expect((await request.post("/api/users", {
    data: { username, password, name: "事实队员", role: "member", team_id: team.id, ip_ids: [ip.id] },
  })).ok()).toBe(true);

  await page.goto("/#drafts");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "进入工作台" }).click();
  await expect(page.getByTitle("退出")).toBeVisible();
  const created = await page.request.post("/api/drafts", {
    data: { ip_id: ip.id, skill: "gzh-writer", title: "已核验稿件", body: "核对合同内容。" },
  });
  expect(created.ok()).toBe(true);
  const draft = await created.json();
  expect((await request.patch(`/api/drafts/${draft.id}`, {
    data: { version: draft.version, fact_status: "verified" },
  })).ok()).toBe(true);
  await page.reload();
  await openDraftSettings(page);
  const editor = page.getByRole("dialog", { name: "编辑稿件" });
  const save = editor.getByRole("button", { name: "保存新版本", exact: true });
  await editor.getByLabel("封面字", { exact: true }).fill("测试封面");
  await save.click();
  await expect(editor).toBeHidden();
  const retained = await (await request.get(`/api/drafts/${draft.id}`)).json();
  expect(retained.fact_status).toBe("verified");
  expect(retained.cover).toBe("测试封面");

  await openDraftSettings(page);
  await editor.getByLabel("正文", { exact: true }).fill("新增待审核的合同事实。");
  const facts = editor.getByRole("combobox", { name: "事实核验状态", exact: true });
  await expect(facts).toHaveValue("pending");
  await expect(facts.locator('option[value="verified"]')).toHaveCount(0);
  await save.click();
  await expect(editor).toBeHidden();
  expect((await (await request.get(`/api/drafts/${draft.id}`)).json()).fact_status).toBe("pending");
});
