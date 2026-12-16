import { expect, test } from "@playwright/test";

const TINY_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
  "base64",
);

test("知识库存储图库（6-内容生产/图片）、老板说明书定时采图与待发布任务归藏卡片 Skill 全链路", async ({ page }) => {
  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: { id: "leader-1", name: "张伟", role: "leader", features: ["knowledge", "assets", "drafts"] },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 1, need_media: 1, need_publish: 0 } },
  }));
  await page.route("**/api/knowledge", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/assets", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/assets/media-ai/config", (route) => route.fulfill({
    json: { image_generation_enabled: false },
  }));
  await page.route("**/api/assets/cards/presets", (route) => route.fulfill({
    json: { styles: [], palettes: [] },
  }));
  await page.route("**/api/assets/cards/*/status*", (route) => route.fulfill({
    json: { job: null, has_existing_photo: false },
  }));

  await page.route("**/api/knowledge/categories", (route) => route.fulfill({
    json: {
      tree: [
        { id: "owner", name: "1-老板说明书", children: [{ id: "owner-manual", name: "老板说明书", children: [] }] },
        {
          id: "production",
          name: "6-内容生产",
          children: [
            { id: "production-finished", name: "成稿", children: [] },
            { id: "production-topics", name: "选题", children: [] },
            { id: "production-notes", name: "随手记", children: [] },
            {
              id: "production-images",
              name: "图片",
              children: [
                { id: "production-images-boss", name: "老板人设与行业实拍", children: [] },
                { id: "production-images-wechat", name: "公众号", children: [] },
                { id: "production-images-xhs", name: "小红书图文", children: [] },
                { id: "production-images-moments", name: "朋友圈", children: [] },
                { id: "production-images-video", name: "短视频封面", children: [] },
                { id: "production-images-cards", name: "归藏社交卡片", children: [] },
              ],
            },
          ],
        },
      ],
      categories: [
        { id: "owner", name: "1-老板说明书", path: "1-老板说明书", leaf: false, builtin: true },
        { id: "owner-manual", name: "老板说明书", path: "1-老板说明书/老板说明书", leaf: true, protected: true, builtin: true },
        { id: "production", name: "6-内容生产", path: "6-内容生产", leaf: false, builtin: true },
        { id: "production-finished", name: "成稿", path: "6-内容生产/成稿", leaf: true, builtin: true },
        { id: "production-topics", name: "选题", path: "6-内容生产/选题", leaf: true, builtin: true },
        { id: "production-notes", name: "随手记", path: "6-内容生产/随手记", leaf: true, builtin: true },
        { id: "production-images", name: "图片", path: "6-内容生产/图片", leaf: false, builtin: true, is_image_dir: true },
        { id: "production-images-boss", name: "老板人设与行业实拍", path: "6-内容生产/图片/老板人设与行业实拍", leaf: true, builtin: true, is_image_dir: true },
        { id: "production-images-wechat", name: "公众号", path: "6-内容生产/图片/公众号", leaf: true, builtin: true, is_image_dir: true },
        { id: "production-images-xhs", name: "小红书图文", path: "6-内容生产/图片/小红书图文", leaf: true, builtin: true, is_image_dir: true },
        { id: "production-images-moments", name: "朋友圈", path: "6-内容生产/图片/朋友圈", leaf: true, builtin: true, is_image_dir: true },
        { id: "production-images-video", name: "短视频封面", path: "6-内容生产/图片/短视频封面", leaf: true, builtin: true, is_image_dir: true },
        { id: "production-images-cards", name: "归藏社交卡片", path: "6-内容生产/图片/归藏社交卡片", leaf: true, builtin: true, is_image_dir: true },
      ],
    },
  }));

  const kbItems = [
    {
      id: "kb-img-1",
      title: "家庭保险规划沟通场景",
      category_id: "production-images-boss",
      category_path: "6-内容生产/图片/老板人设与行业实拍",
      media_channel: "boss",
      media_channel_label: "老板人设与行业实拍",
      structure_type: "人设场景图",
      source_type: "scheduled_boss_search",
      width: 1080,
      height: 810,
      ratio: "4:3",
      search_query: "家庭保障 温馨生活 保险规划",
      tags: ["人设场景图", "保险规划"],
      file_url: "/api/knowledge/images/kb-img-1/file",
    },
  ];
  await page.route("**/api/knowledge/images/kb-img-1/file", (route) =>
    route.fulfill({ body: TINY_PNG, contentType: "image/png" }),
  );
  await page.route("**/api/knowledge/images", (route) => route.fulfill({
    json: {
      items: kbItems,
      total: kbItems.length,
      filtered_total: kbItems.length,
      skill: {
        installed: true,
        theme_count: 10,
        recipe_count: 28,
        runtime: { engine: "chromium_official", full_ready: true },
      },
    },
  }));

  let savedSched: any = null;
  await page.route("**/api/knowledge/images/schedule", (route) => {
    if (route.request().method() === "PUT") {
      savedSched = route.request().postDataJSON();
      return route.fulfill({
        json: {
          ...savedSched,
          status: "idle",
          next_run_at: "2026-12-17T02:00:00Z",
          total_collected: 6,
          recent_runs: [],
          boss_context: {
            has_manual: true,
            manual_title: "张伟-老板说明书",
            industry: "保险咨询 / 商业保险",
            excluded_terms: ["车险"],
            planned_queries: [{ query: "家庭保障 温馨生活 保险规划", structure_type: "人设场景图", reason: "老板说明书" }],
          },
        },
      });
    }
    return route.fulfill({
      json: {
        enabled: false,
        interval_hours: 24,
        max_images_per_run: 8,
        target_category_id: "",
        custom_keywords: [],
        status: "idle",
        total_collected: 1,
        recent_runs: [],
        boss_context: {
          has_manual: true,
          manual_title: "张伟-老板说明书",
          industry: "保险咨询 / 商业保险",
          excluded_terms: ["车险"],
          planned_queries: [{ query: "家庭保障 温馨生活 保险规划", structure_type: "人设场景图", reason: "老板说明书" }],
        },
      },
    });
  });

  // 1. Knowledge Base -> 6-内容生产 / 图片
  await page.goto("/#knowledge");
  await expect(page.getByText("6-内容生产")).toBeVisible();
  await page.getByRole("button", { name: /^图片/ }).click();
  await expect(page.getByText("存储图库 · 归藏社交卡片 Skill")).toBeVisible();
  await expect(page.getByText(/完全体 · Chromium WebGL \+ R1–R9 质检/)).toBeVisible();
  await expect(page.getByRole("link", { name: "导出 SOURCES.md" })).toBeVisible();
  await expect(page.getByText("定时任务 · 按老板说明书定期收集网络配图")).toBeVisible();
  await expect(page.getByText("张伟-老板说明书")).toBeVisible();
  await expect(page.getByText("家庭保险规划沟通场景")).toBeVisible();

  await page.getByLabel("启用定时自动采集").check();
  await page.getByLabel("采集频率").selectOption("12");
  await page.getByRole("button", { name: "保存定时配置" }).click();
  await expect.poll(() => savedSched?.enabled).toBe(true);
  await expect.poll(() => savedSched?.interval_hours).toBe(12);

  // 2. 待发布任务 -> 媒体上传 -> 归藏卡片 Skill
  await page.route("**/api/assets/pending-content", (route) => route.fulfill({
    json: [
      {
        id: "parent-1",
        title: "康乐一生2026癌症特药金四处限制",
        body: "先说内容。化疗放疗按30%，免疫靶向按50%。限制有四点。",
        skill: "original-video-writer",
        version: 1,
        approved_version: 1,
        approved_at: "2026-12-16T13:00:00Z",
        status: "approved",
        read_only: false,
        media_status: null,
        has_video: false,
        jobs: [],
        children: [
          {
            id: "child-tt",
            title: "康乐一生2026特药金四处限制",
            body: "先说内容。化疗放疗按30%，免疫靶向按50%。限制有四点。",
            skill: "tietu-writer",
            version: 1,
            approved_version: 1,
            status: "approved",
            publish_derivative: true,
            parent_draft_id: "parent-1",
            parent_version: 1,
            read_only: false,
            media_status: null,
          },
        ],
      },
    ],
  }));

  await page.route("**/api/assets/guizang-cards/meta", (route) => route.fulfill({
    json: {
      installed: true,
      theme_count: 10,
      recipe_count: 28,
      runtime: { engine: "chromium_official", full_ready: true },
      themes: [
        { id: "indigo-porcelain", name: "青花靛蓝", family: "magazine", description: "冷静瓷白", paper: "#F1F3F5", ink: "#0A1F3D", accent: "#315D93", accent_on: "#F1F3F5", contrast: "WCAG 9.3 / APCA 87" },
        { id: "ikb", name: "克莱因蓝", family: "swiss", description: "瑞士蓝", paper: "#FAFAF8", ink: "#0A0A0A", accent: "#002FA7", accent_on: "#FFFFFF", contrast: "WCAG 14.7 / APCA 99" },
      ],
      brand_presets: [
        { hex: "", label: "沿用所选主题默认配色" },
        { hex: "#002FA7", label: "克莱因深蓝 (#002FA7)" },
      ],
      recipes: [
        { id: "xhs_editorial_deck", name: "电子杂志多页组图（M01→M05→M07）", family: "magazine", media_types: ["tietu", "moments"], ratio: "3:4", structure_type: "干货组图", description: "" },
        { id: "xhs_swiss_deck", name: "瑞士网格多页组图（S01→S02→S12）", family: "swiss", media_types: ["tietu", "moments"], ratio: "3:4", structure_type: "干货组图", description: "" },
      ],
    },
  }));

  let genPayload: any = null;
  let attachPayload: any = null;
  await page.route("**/api/assets/guizang-cards/child-tt/status*", (route) => route.fulfill({
    json: {
      draft_id: "child-tt",
      version: 1,
      media_type: "tietu",
      default_cover_title: "康乐一生2026特药金四处限制",
      default_short_title: "特药金限制",
      job: null,
    },
  }));
  await page.route("**/api/assets/guizang-cards/child-tt/generate", (route) => {
    genPayload = route.request().postDataJSON();
    return route.fulfill({
      json: {
        job: {
          id: "gz-job-1",
          status: "ready",
          progress: 100,
          render_engine: "chromium_official",
          ai_planned: true,
          qa: { passed: true, checked: 5, fails: 0, warns: 0 },
          stage: "已通过Chromium WebGL 官方引擎生成 5 张卡片 · R1–R9 质检通过，并自动归档 5 张至知识库「6-内容生产 / 图片」",
          html_url: "/api/assets/guizang-cards/gz-job-1/html",
          previews: [
            { filename: "gz-card-01-cover.png", role: "image", ratio: "3:4", label: "第 1 张 · 封面卡（M01 · 3:4）", recipe: "M01", preview_url: "/api/assets/guizang-cards/gz-job-1/preview/gz-card-01-cover.png" },
          ],
          attached_filenames: [],
        },
      },
    });
  });
  await page.route("**/api/assets/guizang-cards/gz-job-1/preview/*", (route) =>
    route.fulfill({ body: TINY_PNG, contentType: "image/png" }),
  );
  await page.route("**/api/assets/guizang-cards/gz-job-1/attach", (route) => {
    attachPayload = route.request().postDataJSON();
    return route.fulfill({ json: { assets: [{ id: "a1" }], job: { id: "gz-job-1", status: "attached", previews: [], attached_filenames: attachPayload.filenames } } });
  });

  await page.goto("/#assets");
  await page.getByRole("button", { name: "展开" }).first().click();
  await page.getByRole("row", { name: /图文贴写手/ }).getByRole("button", { name: "选择上传" }).click();
  const drawer = page.locator("dialog.media-upload-drawer");
  await drawer.getByRole("tab", { name: "归藏卡片 Skill" }).click();
  await expect(drawer).toContainText("归藏社交卡片 Skill · 小红书 3:4 杂志/瑞士组图");
  await expect(drawer).toContainText("完全体 · Chromium WebGL + R1–R9 质检");
  await drawer.getByRole("button", { name: /从知识库「存储图库」选图/ }).click();
  await expect(drawer).toContainText("实时搜图入库（Pexels/Unsplash）");
  await expect(drawer).toContainText("家庭保险规划沟通场景");
  await drawer.getByRole("button", { name: "嵌入封面" }).click();
  await drawer.getByRole("button", { name: /使用归藏 Skill 一键生成/ }).click();
  await expect.poll(() => genPayload?.kb_image_id).toBe("kb-img-1");
  await expect.poll(() => genPayload?.save_to_kb).toBe(true);
  await expect(drawer).toContainText("Chromium WebGL 官方引擎");
  await expect(drawer).toContainText("AI 语义编排");
  await expect(drawer).toContainText("R1–R9 质检通过");
  await expect(drawer).toContainText("第 1 张 · 封面卡（M01 · 3:4）");
  await drawer.getByRole("button", { name: /关联所选卡片（1）/ }).click();
  await expect.poll(() => attachPayload?.filenames).toEqual(["gz-card-01-cover.png"]);
});
