import { expect, test, type Page } from "@playwright/test";

async function removeRecord(page: Page, label: string) {
  const name = "删除" + label;
  await page.getByRole("button", { name, exact: true }).click();
  const dialog = page.getByRole("dialog", { name });
  await dialog.getByRole("button", { name: "确认删除", exact: true }).click();
  await expect(dialog).toBeHidden();
}

test("管理员能新增 IP、选择八个基础 Skill 并逐项删除业务记录", async ({ page, request }) => {
  expect((await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } })).ok()).toBe(true);
  const team = await (await request.post("/api/teams", { data: { name: "删除流程组" } })).json();
  expect((await request.post("/api/ips", { data: { name: "已有 IP", team_id: team.id } })).ok()).toBe(true);
  await page.goto("/");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.getByRole("button", { name: "IP与写手", exact: true }).click();
  const target = page.getByLabel("目标IP", { exact: true });
  await expect(target.locator("option", { hasText: "已有 IP" })).toHaveCount(1);
  await page.getByRole("button", { name: "新增IP", exact: true }).click();
  const create = page.getByRole("dialog", { name: "创建IP" });
  await create.getByLabel("名称", { exact: true }).fill("测试删除的 IP");
  await create.getByLabel("所属团队", { exact: true }).selectOption(team.id);
  await create.getByRole("button", { name: "保存", exact: true }).click();
  await expect(create).toBeHidden();
  await expect(target.locator("option:checked")).toHaveText("测试删除的 IP");
  const ipId = await target.inputValue();

  const profile = page.getByRole("form", { name: "IP Skill 配置" });
  const skill = profile.getByRole("combobox", { name: "基础 Skill", exact: true });
  await expect(profile).toHaveCount(1);
  await expect(skill).toBeEnabled();
  await expect(skill.locator("option")).toHaveCount(8);
  await expect(skill.locator('optgroup[label="辅助分析"] option')).toHaveCount(3);
  await skill.selectOption("customer-needs-miner");
  await page.getByLabel("写手名称", { exact: true }).fill("测试专属分析");
  await page.getByLabel("所属行业", { exact: true }).fill("保险");
  await page.getByRole("button", { name: "生成参考样例", exact: true }).click();
  await page.getByRole("button", { name: /填入空白/ }).click();
  await page.getByRole("button", { name: "生成 IP Skill", exact: true }).click();
  await expect(page.getByRole("button", { name: "去选题库分析", exact: true })).toBeVisible();
  const writerId = await page.getByLabel("专属写手", { exact: true }).inputValue();

  const draft = await (await request.post("/api/drafts", { data: {
    ip_id: ipId, title: "删除验证所用稿件", body: "先确认需求，再理解服务范围。", skill: "original-video-writer", fact_status: "none",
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
  await page.getByRole("button", { name: "用辅助写手分析", exact: true }).click();
  const analysis = page.getByRole("dialog", { name: "稿件辅助分析" });
  await analysis.getByLabel("选择写手").selectOption(writerId);
  await analysis.getByRole("button", { name: "预览上下文" }).click();
  await expect(analysis.getByLabel("素材写手提示包")).toHaveValue(/测试专属分析/);
  await analysis.getByRole("button", { name: "关闭" }).click();
  await page.getByRole("button", { name: "用写手改编", exact: true }).click();
  const rewrite = page.getByRole("dialog", { name: "用写手改编" });
  await expect(rewrite.getByLabel("专属写手").locator(`option[value="${writerId}"]`)).toHaveCount(0);
  await rewrite.getByRole("button", { name: "关闭" }).click();

  await page.getByRole("button", { name: "删除稿件", exact: true }).click();
  const blocked = page.getByRole("dialog", { name: "删除稿件" });
  await blocked.getByRole("button", { name: "确认删除", exact: true }).click();
  await expect(blocked.getByRole("alert")).toContainText("请先删除关联的发布排期");
  await blocked.getByRole("button", { name: "取消", exact: true }).click();

  await page.getByRole("button", { name: "发布排期", exact: true }).click();
  await page.getByLabel("筛选IP", { exact: true }).selectOption(ipId);
  await removeRecord(page, "排期");
  await expect(page.getByRole("row").filter({ hasText: draft.title })).toHaveCount(0);
  await page.getByRole("button", { name: "拍摄上传", exact: true }).click();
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

  await page.getByRole("button", { name: "IP与写手", exact: true }).click();
  await page.getByLabel("目标IP", { exact: true }).selectOption(ipId);
  await removeRecord(page, "写手");
  await expect(page.getByLabel("专属写手", { exact: true }).locator(`option[value="${writerId}"]`)).toHaveCount(0);
  await removeRecord(page, "IP");
  await expect(page.getByLabel("目标IP", { exact: true }).locator(`option[value="${ipId}"]`)).toHaveCount(0);
});
