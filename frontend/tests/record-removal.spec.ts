import { expect, test, type Page } from "@playwright/test";

async function removeRecord(page: Page, label: string) {
  const name = "删除" + label;
  await page.getByRole("button", { name, exact: true }).click();
  const dialog = page.getByRole("dialog", { name });
  await dialog.getByRole("button", { name: "确认删除", exact: true }).click();
  await expect(dialog).toBeHidden();
}

test("管理员能独立新增写手并逐项删除业务记录", async ({ page, request }) => {
  expect((await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } })).ok()).toBe(true);
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.getByRole("button", { name: "写手管理", exact: true }).click();
  await expect(page.getByRole("button", { name: "新增IP", exact: true })).toHaveCount(0);
  const profile = page.getByRole("form", { name: "写手 Skill 配置" });
  const skill = profile.getByRole("combobox", { name: "基础 Skill", exact: true });
  await expect(profile).toHaveCount(1);
  await expect(skill).toHaveCount(0);
  await page.getByLabel("写手名称", { exact: true }).fill("测试专属分析");
  await page.getByLabel("所属行业", { exact: true }).fill("保险");
  await page.getByRole("button", { name: "生成参考样例", exact: true }).click();
  await page.getByRole("button", { name: /填入空白/ }).click();
  await page.getByRole("button", { name: "生成写手 Skill", exact: true }).click();
  await expect(page.getByRole("button", { name: "去选题库改写", exact: true })).toBeVisible();
  const writerId = await page.getByLabel("专属写手", { exact: true }).inputValue();

  const draft = await (await request.post("/api/drafts", { data: {
    title: "删除验证所用稿件", body: "先确认需求，再理解服务范围。", skill: "original-video-writer", fact_status: "none",
  } })).json();
  expect((await request.post(`/api/drafts/${draft.id}/approve`, { data: { version: 1 } })).ok()).toBe(true);
  const fileName = "删除验证媒体.mp4";
  const asset = await (await request.post("/api/assets", { multipart: {
    draft_id: draft.id,
    file: { name: fileName, mimeType: "video/mp4", buffer: Buffer.from("\x00\x00\x00\x18ftypmp42") },
  } })).json();
  expect(asset.filename).toBe(fileName);
  const schedule = await request.post("/api/schedules", { data: {
    draft_id: draft.id, platform: "抖音", account: "测试账号", planned_at: "2026-11-30T10:00:00+08:00",
  } });
  expect(schedule.ok()).toBe(true);
  const batch = await (await request.post("/api/knowledge/preview", { multipart: {
    category_id: "product-medical-standard",
    files: { name: "删除验证知识.md", mimeType: "text/markdown", buffer: Buffer.from("这是一篇可逐条管理的测试资料。") },
  } })).json();
  expect((await request.post("/api/knowledge/confirm", { data: { batch_id: batch.id } })).ok()).toBe(true);

  await page.getByRole("button", { name: "审稿", exact: true }).click();
  await page.locator(".draft-item").filter({ hasText: draft.title }).click();
  await expect(page.getByRole("button", { name: "用辅助写手分析", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "适配改写", exact: true }).click();
  const rewrite = page.getByRole("dialog", { name: "适配改写" });
  await expect(rewrite.getByLabel("专属写手").locator(`option[value="${writerId}"]`)).toHaveCount(1);
  await rewrite.getByRole("button", { name: "关闭" }).click();

  await page.getByRole("button", { name: "删除稿件", exact: true }).click();
  const blocked = page.getByRole("dialog", { name: "删除稿件" });
  await blocked.getByRole("button", { name: "确认删除", exact: true }).click();
  await expect(blocked.getByRole("alert")).toContainText("请先删除关联的发布排期");
  await blocked.getByRole("button", { name: "取消", exact: true }).click();

  await page.getByRole("button", { name: "发布任务", exact: true }).click();
  await removeRecord(page, "历史排期");
  await expect(page.getByRole("row").filter({ hasText: draft.title })).toHaveCount(0);
  await page.getByRole("button", { name: "待发布任务", exact: true }).click();
  await removeRecord(page, "媒体");
  await expect(page.getByRole("row").filter({ hasText: fileName })).toHaveCount(0);
  await page.getByRole("button", { name: "审稿", exact: true }).click();
  await removeRecord(page, "稿件");
  await expect(page.locator(".draft-item").filter({ hasText: draft.title })).toHaveCount(0);

  await page.getByRole("button", { name: "知识库", exact: true }).click();
  await page.getByRole("row").filter({ hasText: "删除验证知识" }).getByRole("button", { name: "删除知识" }).click();
  const knowledge = page.getByRole("dialog", { name: "删除知识" });
  await knowledge.getByRole("button", { name: "确认删除", exact: true }).click();
  await expect(page.getByRole("row").filter({ hasText: "删除验证知识" })).toHaveCount(0);

  await page.getByRole("button", { name: "写手管理", exact: true }).click();
  await page.getByLabel("专属写手", { exact: true }).selectOption(writerId);
  const header = page.locator(".ip-skill-card > .card-head");
  await expect(header.getByRole("heading", { name: "写手 Skill", exact: true })).toBeVisible();
  await expect(header.getByRole("button", { name: "新建写手", exact: true })).toBeVisible();
  await expect(header.getByRole("button", { name: "删除写手", exact: true })).toBeVisible();
  await removeRecord(page, "写手");
  await expect(page.getByLabel("专属写手", { exact: true }).locator(`option[value="${writerId}"]`)).toHaveCount(0);
});
