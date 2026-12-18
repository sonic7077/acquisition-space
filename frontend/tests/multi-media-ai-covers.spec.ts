import { expect, test } from "@playwright/test";

test("公众号、图文贴、朋友圈均支持按文案生成封面并按平台比例选择", async ({ page }) => {
  await page.route("**/api/auth/me", (route) =>
    route.fulfill({
      json: {
        id: "u-admin",
        username: "admin",
        name: "管理员",
        role: "admin",
        team_id: null,
        ip_ids: [],
        features: ["assets", "drafts"],
        is_admin: true,
      },
    }),
  );
  await page.route("**/api/ips", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/notifications", (route) => route.fulfill({ json: { items: [], unread_count: 0 } }));
  await page.route("**/api/ops/notifications**", (route) => route.fulfill({ json: { unread_count: 0 } }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [] } }));
  await page.route("**/api/ops/account-health", (route) =>
    route.fulfill({ json: { accounts: [], expired_count: 0, total: 0 } }),
  );
  await page.route("**/api/assets", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/assets/media-ai/config", (route) =>
    route.fulfill({ json: { image_generation_enabled: true } }),
  );
  await page.route("**/api/assets/cards/*/status*", (route) => route.fulfill({ json: { job: null } }));
  await page.route("**/api/assets/ai-covers/*/status*", (route) => route.fulfill({ json: { job: null } }));
  await page.route("**/api/assets/pending-content", (route) =>
    route.fulfill({
      json: [
        {
          id: "parent-cover-1",
          title: "0到6岁宝宝保险，几岁该换重点",
          body: "正文内容",
          skill: "viral-rewrite-writer",
          version: 1,
          approved_version: 1,
          approved_at: "2026-12-17T01:00:00Z",
          status: "approved",
          read_only: false,
          jobs: [],
          children: [
            {
              id: "child-wx-1",
              title: "0到6岁宝宝保险-公众号测试",
              body: "公众号正文内容",
              skill: "gzh-writer",
              version: 1,
              approved_version: 1,
              status: "approved",
              publish_derivative: true,
              parent_draft_id: "parent-cover-1",
              parent_version: 1,
              read_only: false,
            },
            {
              id: "child-tt-1",
              title: "0到6岁宝宝保险-图文贴测试",
              body: "图文贴正文内容",
              skill: "tietu-writer",
              version: 1,
              approved_version: 1,
              status: "approved",
              publish_derivative: true,
              parent_draft_id: "parent-cover-1",
              parent_version: 1,
              read_only: false,
            },
            {
              id: "child-mm-1",
              title: "0到6岁宝宝保险-朋友圈测试",
              body: "朋友圈正文内容",
              skill: "moments-writer",
              version: 1,
              approved_version: 1,
              status: "approved",
              publish_derivative: true,
              parent_draft_id: "parent-cover-1",
              parent_version: 1,
              read_only: false,
            },
          ],
        },
      ],
    }),
  );

  const generateCalls: Array<{ url: string; body: any }> = [];
  await page.route("**/api/assets/ai-covers/*/generate", (route) => {
    const body = route.request().postDataJSON();
    generateCalls.push({ url: route.request().url(), body });
    return route.fulfill({
      status: 202,
      json: {
        job: {
          id: `job-${body.media_type}`,
          status: "ready",
          progress: 100,
          ratios: body.ratios,
          previews: body.ratios.map((r: string) => ({
            ratio: r,
            label: r,
            dimensions: [900, 900],
            preview_url: "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7",
          })),
        },
      },
    });
  });

  await page.goto("/#assets");
  await page.getByRole("button", { name: /展开/ }).first().click();

  // 1. 公众号 -> 封面与配图 -> 按文案生成封面 -> default 2.35:1 + 1:1, plus optional 16:9
  await page.route("**/api/wechat/layout/themes", (route) => route.fulfill({ json: { default_theme_id: "elegant-gold", themes: [] } }));
  await page.route("**/api/wechat/layout/insert-options*", (route) => route.fulfill({ json: { images: [], videos: [], published_articles: [], miniprograms: [] } }));
  await page.route("**/api/wechat/layout/preview", (route) => route.fulfill({ json: { html: "<section></section>", theme_id: "elegant-gold", theme_name: "雅致·古铜金", blocks: [], palette: { primary: "#B68944" } } }));
  await page.locator("tr", { hasText: "0到6岁宝宝保险-公众号测试" }).getByRole("button", { name: "选择上传" }).click();
  let drawer = page.getByRole("dialog", { name: "媒体上传" });
  await drawer.getByRole("tab", { name: /封面与配图/ }).click();
  await drawer.getByRole("tab", { name: "按文案生成封面" }).click();
  await expect(drawer.getByText("2.35∶1 头条主封面")).toBeVisible();
  await expect(drawer.getByText("1∶1 次条/分享方图")).toBeVisible();
  await expect(drawer.getByText("16∶9 正文宽屏图")).toBeVisible();
  await drawer.getByRole("button", { name: "根据文案生成封面" }).click();
  await expect.poll(() => generateCalls.length).toBe(1);
  expect(generateCalls[0].body.media_type).toBe("wechat");
  expect(generateCalls[0].body.ratios).toEqual(["wechat_banner", "square"]);
  await drawer.getByRole("button", { name: "关闭" }).click();

  // 2. 图文贴 -> 按文案生成封面 -> default 3:4 portrait, plus 1:1 & 4:3
  await page.locator("tr", { hasText: "0到6岁宝宝保险-图文贴测试" }).getByRole("button", { name: "选择上传" }).click();
  drawer = page.getByRole("dialog", { name: "媒体上传" });
  await drawer.getByRole("tab", { name: "按文案生成封面" }).click();
  await expect(drawer.getByText("3∶4 竖版首图（推荐）")).toBeVisible();
  await expect(drawer.getByText("1∶1 方形封面")).toBeVisible();
  await expect(drawer.getByText("4∶3 横版封面")).toBeVisible();
  await drawer.getByRole("button", { name: "根据文案生成封面" }).click();
  await expect.poll(() => generateCalls.length).toBe(2);
  expect(generateCalls[1].body.media_type).toBe("tietu");
  expect(generateCalls[1].body.ratios).toEqual(["portrait"]);
  await drawer.getByRole("button", { name: "关闭" }).click();

  // 3. 朋友圈 -> 按文案生成封面 -> default 1:1 square, plus 3:4, 4:3, 16:9
  await page.locator("tr", { hasText: "0到6岁宝宝保险-朋友圈测试" }).getByRole("button", { name: "选择上传" }).click();
  drawer = page.getByRole("dialog", { name: "媒体上传" });
  await drawer.getByRole("tab", { name: "按文案生成封面" }).click();
  await expect(drawer.getByText("1∶1 方形首图（推荐）")).toBeVisible();
  await expect(drawer.getByText("3∶4 竖版单图")).toBeVisible();
  await expect(drawer.getByText("4∶3 横版单图")).toBeVisible();
  await expect(drawer.getByText("16∶9 宽屏海报")).toBeVisible();
  await drawer.getByRole("button", { name: "根据文案生成封面" }).click();
  await expect.poll(() => generateCalls.length).toBe(3);
  expect(generateCalls[2].body.media_type).toBe("moments");
  expect(generateCalls[2].body.ratios).toEqual(["square"]);
});
