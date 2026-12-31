import { expect, test } from "@playwright/test";

test("视频生成方案合并为动画方案且移除公众号图文选项，支持风格切换与重新生成回顶", async ({ page }) => {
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
  await page.route("**/api/assets/pending-content", (route) =>
    route.fulfill({
      json: [
        {
          id: "draft-vid-parent",
          title: "0到6岁宝宝保险，几岁该换重点",
          body: "宝宝保险可以在刚出生、1岁前后、3岁入园前后各查一遍。",
          skill: "viral-rewrite-writer",
          version: 1,
          approved_version: 1,
          approved_at: "2026-12-17T01:00:00Z",
          status: "approved",
          read_only: false,
          media_status: null,
          has_video: false,
          jobs: [],
          children: [
            {
              id: "draft-vid-1",
              title: "0到6岁宝宝保险几岁调",
              body: "宝宝保险可以在刚出生、1岁前后、3岁入园前后各查一遍。",
              skill: "original-video-writer",
              version: 1,
              approved_version: 1,
              status: "approved",
              publish_derivative: true,
              parent_draft_id: "draft-vid-parent",
              parent_version: 1,
              read_only: false,
              media_status: null,
            },
          ],
        },
      ],
    }),
  );
  await page.route("**/api/assets", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/assets/pixel/config", (route) =>
    route.fulfill({
      json: {
        enabled: true,
        minimax_available: true,
        transition_available: false,
        image_cover_enabled: true,
        llm_director_ready: true,
        schemes: [
          {
            id: "pixel",
            name: "像素风讲解",
            aspect: "16:9",
            default_aspect: "16:9",
            variants: [
              { id: "arcade", name: "街机闯关", description: "像素街机" },
              { id: "journal", name: "温暖手账", description: "暖色手账" },
            ],
          },
          {
            id: "lanshu",
            name: "蓝书讲解",
            aspect: "16:9",
            default_aspect: "16:9",
            variants: [
              { id: "editorial", name: "经典留白", description: "蓝书留白" },
              { id: "drafting", name: "工程制图", description: "制图网格" },
            ],
          },
          {
            id: "framevideo",
            name: "数字人",
            aspect: "9:16",
            default_aspect: "9:16",
            variants: [{ id: "presenter", name: "公共数字人口播", description: "数字人" }],
          },
        ],
      },
    }),
  );

  let postedScheme = "";
  let postedVariant = "";
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, (route) => {
    if (route.request().method() === "GET") {
      return route.fulfill({ json: { job: null } });
    }
    const body = route.request().postData() || "";
    const sm = body.match(/name="scheme"\r\n\r\n([^\r\n]+)/);
    const vm = body.match(/name="variant"\r\n\r\n([^\r\n]+)/);
    postedScheme = sm ? sm[1] : "";
    postedVariant = vm ? vm[1] : "";
    return route.fulfill({
      status: 202,
      json: { id: "job-anim-1", draft_id: "draft-vid-1", version: 1, status: "queued", progress: 5, scheme: postedScheme, variant: postedVariant },
    });
  });

  await page.goto("/#assets");
  await page.getByRole("button", { name: /展开/ }).first().click();
  await page.getByRole("button", { name: "选择上传" }).first().click();
  const drawer = page.getByRole("dialog", { name: "媒体上传" });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();

  const pickOption = async (combobox: ReturnType<typeof drawer.getByRole>, value: string) => {
    await combobox.click();
    const listbox = page.getByRole("listbox");
    await expect(listbox).toBeVisible();
    await listbox.locator(`[role="option"][data-value="${value}"]`).click();
    await expect(listbox).toHaveCount(0);
  };

  const planSelect = drawer.getByRole("combobox", { name: "生成方案" });
  await expect(planSelect).toHaveAttribute("data-value", "animation");
  await planSelect.click();
  await expect(page.getByRole("listbox").getByRole("option")).toHaveText(["动画方案", "数字人"]);
  await page.keyboard.press("Escape");

  // Style dropdown combines both pixel & lanshu under 动画方案 and opens downward inside viewport
  const styleSelect = drawer.getByRole("combobox", { name: "生成风格" });
  await expect(styleSelect).toHaveAttribute("data-value", "pixel:arcade");
  await styleSelect.click();
  const styleListbox = page.getByRole("listbox");
  await expect(styleListbox).toBeVisible();
  const triggerBox = await styleSelect.boundingBox();
  const menuBox = await styleListbox.boundingBox();
  expect(triggerBox).not.toBeNull();
  expect(menuBox).not.toBeNull();
  expect(menuBox!.y).toBeGreaterThanOrEqual(triggerBox!.y + triggerBox!.height);
  expect(menuBox!.y).toBeGreaterThan(0);
  await styleListbox.locator('[role="option"][data-value="lanshu:drafting"]').click();
  await expect(styleSelect).toHaveAttribute("data-value", "lanshu:drafting");

  // Switching to 数字人 and back to 动画方案 works seamlessly
  await pickOption(planSelect, "framevideo");
  await expect(drawer.getByRole("combobox", { name: "生成风格" })).toHaveCount(0);
  await pickOption(planSelect, "animation");
  await expect(drawer.getByRole("combobox", { name: "生成风格" })).toBeVisible();

  // Select a lanshu variant and submit -> sends real backend scheme=lanshu & variant=drafting
  await pickOption(drawer.getByRole("combobox", { name: "生成风格" }), "lanshu:drafting");
  await drawer.getByRole("button", { name: /生成视频/ }).click();
  await expect.poll(() => postedScheme).toBe("lanshu");
  await expect.poll(() => postedVariant).toBe("drafting");
});
