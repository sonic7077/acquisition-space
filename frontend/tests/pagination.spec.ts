import { expect, test, type Page } from "@playwright/test";

async function openPage(page: Page, name: string) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.getByRole("button", { name, exact: true }).click();
}

test("素材列表默认每页20条，切换条数、筛选和刷新后仍可翻页", async ({ page }) => {
  let materials = Array.from({ length: 101 }, (_, index) => ({
    id: `pagination-material-${index}`,
    title: `${index < 40 ? "保险" : "医疗"}素材 ${index + 1}`,
    platform: "抖音",
    likes: 1000 - index,
  }));
  await page.route("**/api/records/materials", route => route.fulfill({ json: materials }));
  await page.route("**/api/collection/runs", route => route.fulfill({ json: [] }));
  await page.route("**/api/collection/status", route => route.fulfill({ json: {} }));

  await openPage(page, "选题库");
  const rows = page.locator(".topics-table tbody tr");
  const pagination = page.getByRole("navigation", { name: "爆款素材分页", exact: true });
  const pageSize = pagination.getByRole("combobox", { name: "每页条数" });
  await expect(rows).toHaveCount(20);
  await expect(pageSize.locator("option")).toHaveText(["20 条", "50 条", "100 条"]);
  await expect(pageSize).toHaveValue("20");
  await expect(pagination.getByRole("button", { name: "上一页" })).toBeDisabled();
  await pagination.getByRole("button", { name: "下一页" }).click();
  await expect(rows.first()).toContainText("保险素材 21");

  await pageSize.selectOption("50");
  await expect(rows).toHaveCount(50);
  await expect(rows.first()).toContainText("保险素材 1");
  await pageSize.selectOption("100");
  await expect(rows).toHaveCount(100);
  await pagination.getByRole("button", { name: "下一页" }).click();
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("医疗素材 101");
  await expect(pagination.getByRole("button", { name: "下一页" })).toBeDisabled();

  await page.getByRole("button", { name: "刷新", exact: true }).click();
  await expect(rows.first()).toContainText("医疗素材 101");
  materials = materials.slice(0, 100);
  await page.getByRole("button", { name: "刷新", exact: true }).click();
  await expect(rows).toHaveCount(100);
  await expect(pagination).toContainText("第 1 / 1 页");

  await page.getByRole("textbox", { name: "搜索素材" }).fill("保险");
  await expect(rows).toHaveCount(40);
  await expect(rows.first()).toContainText("保险素材 1");
  await expect(pagination).toContainText("第 1 / 1 页");
});

test("客户线索按来源、作品和评论分别分页", async ({ page }) => {
  const authors = Array.from({ length: 21 }, (_, i) => ({ id: `pg-author-${i}`, title: `分页博主 ${i}` }));
  const works = [
    ...Array.from({ length: 21 }, (_, i) => ({ id: `pg-main-work-${i}`, title: `分页作品 ${i}`, author_id: authors[0].id })),
    ...authors.slice(1).map(a => ({ id: `work-${a.id}`, title: a.title, author_id: a.id })),
  ];
  const leads = works.flatMap((work, i) => Array.from({ length: i === 0 ? 21 : 1 }, (_, j) => ({
    id: `pg-lead-${i}-${j}`, title: `分页评论 ${i} / ${j}`, material_id: work.id, contactable: false,
  })));
  await page.route("**/api/records/authors", route => route.fulfill({ json: authors }));
  await page.route("**/api/records/materials", route => route.fulfill({ json: works }));
  await page.route("**/api/records/leads", route => route.fulfill({ json: leads }));

  await openPage(page, "客户线索");
  const author = page.locator('.lead-author[data-author-id="pg-author-0"]');
  await expect(page.locator(".lead-author")).toHaveCount(20);
  await page.getByRole("button", { name: "展开全部", exact: true }).click();
  await expect(author.locator(".lead-work")).toHaveCount(20);
  const work = author.locator(".lead-work").filter({ hasText: "来自作品：分页作品 0" });
  await expect(work.locator(".lead-entry")).toHaveCount(20);
  await work.getByRole("navigation", { name: "分页作品 0 线索分页", exact: true }).getByRole("button", { name: "下一页" }).click();
  await expect(work.locator(".lead-entry")).toHaveCount(1);
  await expect(work.locator(".lead-entry")).toContainText("分页评论 0 / 20");
  await author.getByRole("navigation", { name: "分页博主 0 作品分页", exact: true }).getByRole("button", { name: "下一页" }).click();
  await expect(author.locator(".lead-work")).toHaveCount(1);
  await page.getByRole("navigation", { name: "来源博主分页", exact: true }).getByRole("button", { name: "下一页" }).click();
  await expect(page.locator(".lead-author")).toHaveCount(1);
});
