import { expect, test } from "@playwright/test";

test("适配改写弹窗展示进度条、阶段步骤与关闭重开恢复", async ({ page }) => {
  await page.route("**/api/auth/me", (route) =>
    route.fulfill({
      json: {
        id: "u-admin",
        username: "admin",
        name: "管理员",
        role: "admin",
        team_id: null,
        ip_ids: [],
        features: ["dashboard", "drafts", "writers", "materials"],
        is_admin: true,
      },
    }),
  );
  await page.route("**/api/ips", (route) => route.fulfill({ json: [{ id: "ip-1", name: "测试IP", team_id: "t-1", status: "active" }] }));
  await page.route("**/api/notifications", (route) => route.fulfill({ json: { items: [], unread_count: 0 } }));
  await page.route("**/api/ops/notifications**", (route) => route.fulfill({ json: { unread_count: 0 } }));
  await page.route("**/api/writers", (route) =>
    route.fulfill({
      json: [
        {
          id: "w-1",
          name: "主号写手",
          skill: "gzh-writer",
          kind: "content",
          status: "active",
          version: 1,
          is_default: true,
        },
      ],
    }),
  );
  await page.route("**/api/default-writers", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/records/leads", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/skills", (route) =>
    route.fulfill({
      json: [
        { id: "viral-rewrite-writer", name: "复刻口播", kind: "content" },
        { id: "original-video-writer", name: "原创口播", kind: "content" },
        { id: "gzh-writer", name: "公众号长文", kind: "content" },
        { id: "tietu-writer", name: "图文贴", kind: "content" },
        { id: "moments-writer", name: "朋友圈", kind: "content" },
      ],
    }),
  );
  await page.route("**/api/writing/skills-meta", (route) =>
    route.fulfill({
      json: {
        koubo_skill: { id: "gameworld-science-koubo", installed: true, routes: [], default_world_name: "守夜镇" },
        style_pack_skill: {
          id: "writing-agent-pro",
          installed: true,
          packs: [
            {
              id: "家庭保险测评型",
              name: "家庭保险测评型",
              fit: "产品测评",
              tagline: "翻译条款",
              opening: "数字",
              rhetoric: "条款转译",
              taboo: "承诺理赔",
              crystal_count: 3,
            },
          ],
          mix_matrix: {},
        },
      },
    }),
  );
  await page.route("**/api/drafts", (route) =>
    route.fulfill({
      json: [
        {
          id: "draft-rw-1",
          title: "康乐一生特药金四处限制",
          body: "化疗放疗按30%，免疫靶向按50%。",
          skill: "original-video-writer",
          version: 1,
          status: "pending",
          fact_status: "none",
          sources: [],
          checks: [],
        },
      ],
    }),
  );

  let latestJobState: any = { active_job: null, recent_job: null };
  let pollCount = 0;

  await page.route("**/api/drafts/draft-rw-1/rewrite/latest-job", (route) =>
    route.fulfill({ json: latestJobState }),
  );

  await page.route("**/api/drafts/draft-rw-1/rewrite", (route) => {
    const queued = {
      id: "job-rw-1",
      status: "queued",
      progress: 5,
      stage: "改编任务已排队，等待后台执行",
      skill: "gzh-writer",
      queued_at: new Date().toISOString(),
    };
    latestJobState = { active_job: { ...queued, status: "running", progress: 65, stage: "正在组织上下文并调用模型" }, recent_job: null };
    return route.fulfill({ json: queued });
  });

  await page.route("**/api/jobs/job-rw-1", (route) => {
    pollCount += 1;
    if (pollCount === 1) {
      return route.fulfill({
        json: {
          id: "job-rw-1",
          status: "running",
          progress: 82,
          stage: "模型已返回内容，正在解析并校验稿件结构",
          skill: "gzh-writer",
          started_at: new Date(Date.now() - 8000).toISOString(),
        },
      });
    }
    latestJobState = {
      active_job: null,
      recent_job: {
        id: "job-rw-1",
        status: "completed",
        progress: 100,
        stage: "已完成",
        draft_id: "draft-rw-2",
        skill: "gzh-writer",
      },
    };
    return route.fulfill({
      json: {
        id: "job-rw-1",
        status: "completed",
        progress: 100,
        stage: "已完成",
        draft_id: "draft-rw-2",
        skill: "gzh-writer",
      },
    });
  });

  await page.goto("/#drafts");
  await page.getByRole("button", { name: "适配改写" }).click();
  const dialog = page.getByRole("dialog", { name: "适配改写" });
  await dialog.getByLabel("改编文体").selectOption("gzh-writer");
  await dialog.getByRole("button", { name: "提交AI改编", exact: true }).click();

  // Immediately shows progress bar and 4 stage steps
  const bar = dialog.getByRole("progressbar", { name: "适配改写进度" });
  await expect(bar).toBeVisible();
  await expect(dialog.getByText("排队校验")).toBeVisible();
  await expect(dialog.getByText("装载知识与风格")).toBeVisible();
  await expect(dialog.getByText("AI 撰写改编稿")).toBeVisible();
  await expect(dialog.getByText("结构校验与保存")).toBeVisible();

  // Advances to 82% parsing stage on poll 1, then 100% completed on poll 2
  await expect(dialog.getByText("模型已返回内容，正在解析并校验稿件结构")).toBeVisible({ timeout: 5000 });
  await expect(bar).toHaveAttribute("aria-valuenow", "82");
  await expect(dialog.getByText("改编完成，已生成待审候选稿")).toBeVisible({ timeout: 5000 });
  await expect(bar).toHaveAttribute("aria-valuenow", "100");
  await expect(dialog.getByRole("button", { name: "查看改编候选稿", exact: true })).toBeVisible();

  // Close and reopen -> shows recent completed banner with 1-click view button
  await dialog.getByRole("button", { name: "关闭" }).click();
  await page.getByRole("button", { name: "适配改写" }).click();
  const reopened = page.getByRole("dialog", { name: "适配改写" });
  await expect(reopened.getByText("最近一次适配改写已完成，已自动生成待审候选稿。")).toBeVisible();
  await expect(reopened.getByRole("button", { name: "查看改编候选稿", exact: true })).toBeVisible();
});
