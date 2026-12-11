import { expect, test } from "@playwright/test";

test("待发布任务支持提词器编辑、生成进度条百分比、公众号 AI 生图与图文贴联网搜图", async ({ page }) => {
  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: { id: "leader-1", name: "张伟", role: "leader", features: ["assets", "drafts", "ops-tasks"] },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  let pendingBadgeCount = 2;
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: pendingBadgeCount, need_media: pendingBadgeCount, need_publish: 0 } },
  }));
  await page.route("**/api/assets", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/assets/media-ai/config", (route) => route.fulfill({
    json: {
      image_generation_enabled: true,
      wechat_cover_spec: { ratio: "2.35:1", dimensions: [900, 383], label: "公众号头条主封面（2.35:1 · 900×383）", note: "" },
      wechat_body_specs: { "16:9": { ratio: "16:9", dimensions: [1280, 720], label: "16:9 横图" } },
    },
  }));
  await page.route("**/api/assets/pending-content", (route) => route.fulfill({
    json: [
      {
        id: "parent-1",
        title: "视频没人咨询，缺的是理由",
        body: "不少做保险的朋友，视频发了几个月，点赞有，咨询几乎没有。",
        skill: "original-video-writer",
        version: 1,
        approved_version: 1,
        approved_at: "2026-12-10T05:53:00Z",
        status: "approved",
        read_only: false,
        media_status: null,
        has_video: false,
        jobs: [
          {
            id: "job-run-1",
            skill: "moments-writer",
            status: "running",
            progress: 55,
            stage: "正在组织上下文并调用模型",
            started_at: new Date().toISOString(),
          },
        ],
        children: [
          {
            id: "child-gzh-1",
            title: "视频没人咨询，缺的是让人找你的理由",
            body: "正文第一段。\n\n正文第二段。",
            skill: "gzh-writer",
            version: 1,
            approved_version: 1,
            parent_draft_id: "parent-1",
            parent_version: 1,
            publish_derivative: true,
            status: "approved",
            read_only: false,
            media_status: null,
          },
          {
            id: "child-tietu-1",
            title: "视频没人咨询，缺的往往是让人找你的理由",
            body: "第一张：家庭保障怎么选。\n\n第二张：顾问咨询怎么聊。",
            skill: "tietu-writer",
            version: 1,
            approved_version: 1,
            parent_draft_id: "parent-1",
            parent_version: 1,
            publish_derivative: true,
            status: "approved",
            read_only: false,
            media_status: null,
          },
          {
            id: "child-video-1",
            title: "保险视频没人咨询？缺的是理由",
            body: "不少做保险的朋友发了几十条视频没人咨询，真正缺的是理由。",
            skill: "original-video-writer",
            version: 1,
            approved_version: 1,
            parent_draft_id: "parent-1",
            parent_version: 1,
            publish_derivative: true,
            status: "approved",
            read_only: false,
            media_status: null,
          },
          {
            id: "child-moments-1",
            title: "视频没人咨询，缺的是理由-朋友圈写手",
            body: "今天和老客户复盘家庭保单，帮一家人理顺了保障顺序。",
            skill: "moments-writer",
            version: 1,
            approved_version: 1,
            parent_draft_id: "parent-1",
            parent_version: 1,
            publish_derivative: true,
            status: "approved",
            read_only: false,
            media_status: null,
          },
        ],
      },
    ],
  }));
  await page.route("**/api/assets/cards/presets", (route) => route.fulfill({
    json: {
      styles: [
        { id: "editorial", name: "杂志留白风", description: "克制留白、社论级字距" },
        { id: "grid", name: "商务网格风", description: "结构网格、强对比模块卡" },
      ],
      palettes: [
        { id: "bone_vermilion", name: "暖白朱红", style_hint: "editorial", swatch: ["#F6F2EA", "#C8442C", "#181613"] },
        { id: "cobalt_clean", name: "克莱因蓝", style_hint: "grid", swatch: ["#F8FAFD", "#1D4ED8", "#101724"] },
        { id: "midnight_gold", name: "暗夜鎏金", style_hint: "grid", swatch: ["#111622", "#EAB308", "#F4F2EC"] },
      ],
    },
  }));
  await page.route("**/api/assets/cards/*/status*", (route) => route.fulfill({
    json: {
      job: null,
      default_cover_title: "视频没人咨询，缺的是让人找你的理由",
      default_short_title: "视频没人咨询",
      has_existing_photo: false,
    },
  }));
  let cardGenPayload: any = null;
  let cardAttachPayload: any = null;
  await page.route("**/api/assets/cards/child-gzh-1/generate", async (route) => {
    cardGenPayload = route.request().postDataJSON();
    await route.fulfill({
      status: 202,
      json: {
        job: {
          id: "card-job-gzh",
          status: "ready",
          progress: 100,
          stage: "已排版完成 3 张卡片",
          previews: [
            { filename: "wechat-cover-2.35x1.png", role: "cover", ratio: "2.35:1", dimensions: [1800, 766], label: "公众号头条主封面（2.35:1）", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
            { filename: "wechat-cover-1x1.png", role: "cover2", ratio: "1:1", dimensions: [1080, 1080], label: "公众号次条/分享方图（1:1）", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
            { filename: "wechat-info-1.png", role: "image", ratio: "16:9", dimensions: [1600, 900], label: "正文信息卡 #1（16:9）", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
          ],
          attached_filenames: [],
        },
      },
    });
  });
  await page.route("**/api/assets/cards/card-job-gzh/attach", async (route) => {
    cardAttachPayload = route.request().postDataJSON();
    pendingBadgeCount = Math.max(0, pendingBadgeCount - 1);
    await route.fulfill({
      json: {
        assets: [{ id: "sc-1", type: "cover", filename: "wechat-cover-2.35x1.png" }],
        job: {
          id: "card-job-gzh",
          status: "attached",
          progress: 100,
          previews: [
            { filename: "wechat-cover-2.35x1.png", role: "cover", ratio: "2.35:1", dimensions: [1800, 766], label: "公众号头条主封面（2.35:1）", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
            { filename: "wechat-cover-1x1.png", role: "cover2", ratio: "1:1", dimensions: [1080, 1080], label: "公众号次条/分享方图（1:1）", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
            { filename: "wechat-info-1.png", role: "image", ratio: "16:9", dimensions: [1600, 900], label: "正文信息卡 #1（16:9）", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
          ],
          attached_filenames: cardAttachPayload.filenames,
        },
      },
    });
  });
  await page.route("**/api/assets/cards/child-tietu-1/generate", async (route) => {
    await route.fulfill({
      status: 202,
      json: {
        job: {
          id: "card-job-tietu",
          status: "ready",
          progress: 100,
          previews: [
            { filename: "card-01-cover.png", role: "image", ratio: "3:4", dimensions: [1080, 1440], label: "第 1 张 · 封面卡", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
            { filename: "card-02-compare.png", role: "image", ratio: "3:4", dimensions: [1080, 1440], label: "第 2 张 · 误区对比", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
          ],
          attached_filenames: [],
        },
      },
    });
  });
  await page.route("**/api/assets/wechat-images/child-gzh-1/status*", (route) => route.fulfill({ json: { job: null } }));
  await page.route("**/api/assets/wechat-images/child-gzh-1/generate", (route) => route.fulfill({
    status: 202,
    json: {
      job: {
        id: "wx-job-1", status: "completed", progress: 100, stage: "已生成并关联 3 张公众号图片",
        assets: [
          { id: "a1", type: "cover", filename: "公众号头条封面-2.35x1.png", ratio: "2.35:1", dimensions: [900, 383], preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
        ],
      },
    },
  }));
  await page.route("**/api/assets/web-images/child-tietu-1/suggestions", (route) => route.fulfill({
    json: { queries: [{ section: "首图", query: "家庭保障 保险规划" }], candidates: [] },
  }));
  await page.route("**/api/assets/web-images/child-tietu-1/match", (route) => route.fulfill({
    json: {
      queries: [{ section: "首图", query: "家庭保障 保险规划" }],
      candidates: [{
        id: "web-1", title: "保险顾问与家庭沟通场景", section: "首图",
        image_url: "https://cdn.example.org/p1.jpg", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=",
        source_name: "联网搜图", width: 1080, height: 720,
      }],
    },
  }));
  let attachedPayload: any = null;
  await page.route("**/api/assets/web-images/child-tietu-1/attach", async (route) => {
    attachedPayload = route.request().postDataJSON();
    await route.fulfill({ json: { assets: [{ id: "att-1", filename: "保险顾问.jpg" }] } });
  });
  let momentsAttachPayload: any = null;
  await page.route("**/api/assets/web-images/child-moments-1/suggestions", (route) => route.fulfill({
    json: { queries: [{ section: "首图", query: "家庭保障 温暖" }], candidates: [] },
  }));
  await page.route("**/api/assets/web-images/child-moments-1/match", (route) => route.fulfill({
    json: {
      queries: [{ section: "首图", query: "家庭保障 温暖" }],
      candidates: [{
        id: "mom-1", title: "朋友圈家庭保单沟通场景", section: "首图",
        image_url: "https://cdn.example.org/m1.jpg", preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=",
        source_name: "联网搜图", width: 1080, height: 720,
      }],
    },
  }));
  await page.route("**/api/assets/web-images/child-moments-1/attach", async (route) => {
    momentsAttachPayload = route.request().postDataJSON();
    await route.fulfill({ json: { assets: [{ id: "m-att-1", filename: "朋友圈配图.jpg" }] } });
  });
  await page.route("**/api/assets/ai-covers/child-video-1/status*", (route) => route.fulfill({ json: { job: null } }));
  await page.route("**/api/assets/ai-covers/child-video-1/generate", (route) => route.fulfill({
    status: 202,
    json: {
      job: {
        id: "aicover-1",
        status: "ready",
        progress: 100,
        stage: "已生成 2 张封面，请勾选需要关联的封面",
        ratios: ["portrait", "landscape"],
        previews: [
          { ratio: "portrait", ratio_text: "3:4", label: "3:4 竖版封面", dimensions: [900, 1200], preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
          { ratio: "landscape", ratio_text: "4:3", label: "4:3 横版封面", dimensions: [1200, 900], preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" },
        ],
        attached_ratios: [],
      },
    },
  }));
  let coverAttachPayload: any = null;
  await page.route("**/api/assets/ai-covers/aicover-1/attach", async (route) => {
    coverAttachPayload = route.request().postDataJSON();
    await route.fulfill({
      json: {
        assets: [{ id: "cov-1", type: "cover2", ratio: "4:3", filename: "AI封面-4x3.png" }],
        job: { id: "aicover-1", status: "attached", progress: 100, previews: [{ ratio: "landscape", ratio_text: "4:3", label: "4:3 横版封面", dimensions: [1200, 900], preview_url: "data:image/gif;base64,R0lGODlhAQABAAAAACw=" }], attached_ratios: ["landscape"] },
      },
    });
  });

  await page.goto("/#assets");

  // 1. Expand parent and check derivative generation progress bar & percentage
  await page.getByRole("button", { name: /展开视频没人咨询/ }).click();
  const jobRow = page.getByRole("row", { name: /朋友圈写手/ }).filter({ has: page.getByRole("progressbar") });
  await expect(jobRow.getByRole("progressbar")).toBeVisible();
  await expect(jobRow).toContainText(/\d+%/);
  await expect(jobRow).toContainText("正在组织上下文并调用模型");

  // 2. Teleprompter editing (both local override & restore)
  await page.getByRole("button", { name: "视频没人咨询，缺的是理由", exact: true }).click();
  await page.getByRole("button", { name: "提词器", exact: true }).click();
  const teleDialog = page.getByRole("dialog", { name: /提词器/ });
  await teleDialog.getByRole("button", { name: "编辑文案", exact: true }).click();
  await teleDialog.getByLabel("口播文案").fill("【停顿】新编辑后的提词口播文案！");
  await teleDialog.getByRole("button", { name: "仅用于本次提词", exact: true }).click();
  await expect(teleDialog.locator(".teleprompter")).toContainText("【停顿】新编辑后的提词口播文案！");
  await teleDialog.getByRole("button", { name: "恢复原稿", exact: true }).click();
  await expect(teleDialog.locator(".teleprompter")).toContainText("不少做保险的朋友");
  await teleDialog.getByRole("button", { name: "关闭" }).click();

  // 3. WeChat Official Account: SocialCard cover-pair tab + AI image generation tab
  const gzhRow = page.getByRole("row", { name: /公众号写手/ });
  await gzhRow.getByRole("button", { name: "选择上传" }).click();
  const drawer = page.locator("dialog.media-upload-drawer");
  await expect(drawer).toContainText("公众号双比例封面对 + 正文信息卡");
  await drawer.getByRole("radio", { name: /商务网格风/ }).click();
  await drawer.getByRole("radio", { name: /克莱因蓝/ }).click();
  await drawer.getByLabel("1:1 方图短标题（4–12字）").fill("没人咨询？");
  await drawer.getByRole("button", { name: /一键生成排版卡片/ }).click();
  await expect.poll(() => cardGenPayload?.short_title).toBe("没人咨询？");
  await expect(drawer).toContainText("公众号头条主封面（2.35:1）");
  // Lightbox preview opens and closes cleanly
  await drawer.getByRole("button", { name: /放大预览 公众号头条主封面/ }).click();
  await expect(drawer.locator(".social-lightbox")).toBeVisible();
  await drawer.getByRole("button", { name: "关闭大图预览" }).click();
  await expect(drawer.locator(".social-lightbox")).toHaveCount(0);
  // Attach all 3 cards -> sidebar red badge immediately decrements 2 -> 1
  await expect(page.getByTestId("pending-publish-badge")).toHaveText("2");
  await drawer.getByRole("button", { name: /关联所选卡片（3）/ }).click();
  await expect.poll(() => cardAttachPayload?.filenames?.length).toBe(3);
  await expect(page.getByTestId("pending-publish-badge")).toHaveText("1");

  // Switch to AI 绘画生图 tab
  await drawer.getByRole("tab", { name: "AI 绘画生图" }).click();
  await expect(drawer).toContainText("根据文案生成公众号封面与配图");
  await expect(drawer).toContainText("2.35:1");
  await drawer.getByRole("button", { name: /根据文案一键生图/ }).click();
  await expect(drawer).toContainText("已生成并关联 3 张公众号图片");
  await drawer.getByRole("button", { name: "关闭" }).click();

  // 4. 图文贴: 文案一键排版卡片 tab (with no horizontal overflow) + 联网智能搜图 tab
  const tietuRow = page.getByRole("row", { name: /图文贴写手/ });
  await tietuRow.getByRole("button", { name: "选择上传" }).click();
  await expect(drawer).toContainText("图文贴文案一键排版组图（3:4）");
  await drawer.getByRole("button", { name: /一键生成排版卡片/ }).click();
  await expect(drawer).toContainText("第 1 张 · 封面卡");
  const overflow = await drawer.locator(".modal-body").evaluate((el) => el.scrollWidth - el.clientWidth);
  expect(overflow).toBeLessThanOrEqual(2);

  await drawer.getByRole("tab", { name: "联网智能搜图" }).click();
  await expect(drawer).toContainText("根据文案联网智能搜图搭配");
  await drawer.getByRole("button", { name: /按文案自动搜图/ }).click();
  await drawer.getByRole("button", { name: /保险顾问与家庭沟通场景/ }).click();
  await drawer.getByRole("button", { name: /关联所选配图（1）/ }).click();
  await expect.poll(() => attachedPayload?.items?.[0]?.image_url).toBe("https://cdn.example.org/p1.jpg");
  await drawer.getByRole("button", { name: "关闭" }).click();

  // 5. Short-video manual upload rearranged buttons + selectable AI cover generation
  const videoRow = page.getByRole("row", { name: /保险视频没人咨询/ });
  await videoRow.getByRole("button", { name: "选择上传" }).click();
  await expect(drawer.locator(".local-upload-actions")).toBeVisible();
  const btnVideo = drawer.getByRole("button", { name: "选择本机视频" });
  const btnCover = drawer.getByRole("button", { name: "选择本机封面" });
  const btnCover2 = drawer.getByRole("button", { name: "选择本机第二封面" });
  const btnImgs = drawer.getByRole("button", { name: "选择本机图文/长图（最多35张）" });
  const [bVideo, bCover, bCover2, bImgs] = await Promise.all([
    btnVideo.boundingBox(), btnCover.boundingBox(), btnCover2.boundingBox(), btnImgs.boundingBox(),
  ]);
  expect(bVideo && bCover && bCover2 && bImgs).toBeTruthy();
  // Row 1: full-width video; Row 2: equal 2-col cover & cover2 on same row; Row 3: full-width images
  expect(Math.abs(bCover!.y - bCover2!.y)).toBeLessThan(2);
  expect(Math.abs(bCover!.width - bCover2!.width)).toBeLessThan(4);
  expect(bVideo!.width).toBeGreaterThan(bCover!.width * 1.8);
  expect(bImgs!.width).toBeGreaterThan(bCover!.width * 1.8);

  const aiCoverBox = drawer.getByLabel("根据文案生成封面");
  await expect(aiCoverBox).toBeVisible();
  await aiCoverBox.getByRole("button", { name: "根据文案生成封面" }).click();
  await expect(aiCoverBox).toContainText("已生成以下备选封面");
  // Uncheck 3:4 portrait so only 4:3 landscape is selected, pick cover2 role, and attach
  await aiCoverBox.locator("label.ai-cover-pick").filter({ hasText: "3:4 竖版封面" }).locator("input").uncheck();
  await aiCoverBox.getByLabel("关联槽位").selectOption("cover2");
  await aiCoverBox.getByRole("button", { name: /关联所选封面（1）/ }).click();
  await expect.poll(() => coverAttachPayload).toEqual({ ratios: ["landscape"], target_role: "cover2" });
  await drawer.getByRole("button", { name: "关闭" }).click();

  // 6. 朋友圈 (moments-writer): 文案一键排版卡片 tab + 联网智能搜图 tab
  const momentsRow = page.getByRole("row", { name: /朋友圈写手/ }).filter({ has: page.getByRole("button", { name: "选择上传" }) });
  await momentsRow.getByRole("button", { name: "选择上传" }).click();
  await expect(drawer).toContainText("朋友圈金句/要点排版卡片");
  await drawer.getByRole("tab", { name: "联网智能搜图" }).click();
  await expect(drawer).toContainText("根据文案联网智能搜图搭配");
  await expect(drawer).toContainText("朋友圈推荐 1–9 张");
  await drawer.getByRole("button", { name: /按文案自动搜图/ }).click();
  await drawer.getByRole("button", { name: /朋友圈家庭保单沟通场景/ }).click();
  await drawer.getByRole("button", { name: /关联所选配图（1）/ }).click();
  await expect.poll(() => momentsAttachPayload?.items?.[0]?.image_url).toBe("https://cdn.example.org/m1.jpg");
});
