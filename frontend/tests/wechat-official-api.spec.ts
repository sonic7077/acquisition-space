import { expect, test } from "@playwright/test";

test("微信公众号官方 API：系统设置、免节点接入账号、发布任务模式切换与一键正式发表", async ({ page }) => {
  const accounts: any[] = [];
  let savedSettingsPayload: any = null;
  let createdSchedulePayload: any = null;
  let promotedTaskId = "";
  let reconciledTaskId = "";

  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: {
      id: "admin-1", name: "管理员", role: "admin",
      features: ["settings", "ops-accounts", "ops-tasks", "ops-calendar", "assets", "drafts"],
    },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route("**/api/ops/agent/deploy-config", (route) => route.fulfill({ json: { custom_urls: {} } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 0, need_media: 0, need_publish: 0 } },
  }));
  await page.route("**/api/settings", async (route) => {
    if (route.request().method() === "PUT") {
      savedSettingsPayload = route.request().postDataJSON();
      await route.fulfill({
        json: {
          wechat: {
            enabled: true,
            app_id: savedSettingsPayload?.wechat?.app_id || "wx_sys_demo",
            app_secret_configured: true,
            author: savedSettingsPayload?.wechat?.author || "张伟",
            enable_freepublish: Boolean(savedSettingsPayload?.wechat?.enable_freepublish),
            need_open_comment: Boolean(savedSettingsPayload?.wechat?.need_open_comment),
          },
        },
      });
      return;
    }
    await route.fulfill({
      json: {
        wechat: {
          enabled: true,
          app_id: "wx_sys_demo",
          app_secret_configured: true,
          author: "张伟",
          enable_freepublish: true,
          need_open_comment: true,
        },
      },
    });
  });
  await page.route("**/api/settings/wechat/check", (route) => route.fulfill({
    json: { ok: true, draft_count: 5 },
  }));

  await page.route("**/api/ops/accounts/wechat", async (route) => {
    const body = route.request().postDataJSON();
    const created = {
      id: "wx-acc-ui-1",
      nickname: body.nickname,
      vendor_uid: body.app_id || "wx_demo_1234",
      platform: "GongZhongHao",
      platform_name: "公众号",
      node_name: "服务端直连微信官方 API",
      node_status: "online",
      login_status: "API已连通",
      availability_status: "ready",
      availability_reason: "服务端直连微信官方接口，无需本机执行端",
      active: true,
      account_status: "active",
      wechat_configured: true,
      wechat_certified: Boolean(body.certified),
      wechat_author: body.author || "",
      wechat_app_id_masked: "wx_d****1234",
      wechat_cred_source: body.app_id ? "account" : "system",
      wechat_need_open_comment: Boolean(body.need_open_comment),
      can_manage: true,
      can_operate_node: true,
      can_remove: true,
    };
    accounts.splice(0, accounts.length, created);
    await route.fulfill({ json: created });
  });
  await page.route("**/api/ops/accounts*", (route) => route.fulfill({ json: accounts }));
  await page.route("**/api/ops/schedule-accounts*", (route) => route.fulfill({ json: accounts }));
  await page.route("**/api/ops/publish-options/GongZhongHao*", (route) => route.fulfill({
    json: { platform: "GongZhongHao", platformName: "公众号", mcp_supported: false, contentTypes: ["wechat_draft"] },
  }));
  await page.route("**/api/drafts/options", (route) => route.fulfill({
    json: [{
      id: "gzh-d1", title: "保险科普没人咨询的真相", skill: "gzh-writer",
      version: 1, approved_version: 1, read_only: false, publish_derivative: true,
    }],
  }));
  await page.route("**/api/schedules/content-options*", (route) => route.fulfill({
    json: {
      version: 1, title: "保险科普没人咨询的真相", publish_copy: "",
      cover: "wechat-cover-2.35x1.png",
      cover_meta: { id: "c1", filename: "wechat-cover-2.35x1.png", storage_mode: "server_managed" },
      images: ["wechat-info-1.png", "wechat-info-2.png"],
      image_metas: [
        { id: "i1", filename: "wechat-info-1.png", storage_mode: "server_managed" },
        { id: "i2", filename: "wechat-info-2.png", storage_mode: "server_managed" },
      ],
    },
  }));
  await page.route("**/api/schedules", async (route) => {
    if (route.request().method() === "POST") {
      createdSchedulePayload = route.request().postDataJSON();
      await route.fulfill({ json: { id: "sched-wx-1", publish_task_id: "att-wx-1" } });
      return;
    }
    await route.fulfill({ json: [] });
  });
  await page.route("**/api/ops/publish-tasks", (route) => route.fulfill({
    json: [
      {
        id: "att-wx-draft", target_id: "t1", draft_id: "gzh-d1", title: "保险科普没人咨询的真相",
        platform: "GongZhongHao", account_nickname: "张伟保险专栏", content_type: "wechat_draft",
        execution_mode: "draft", schedule_mode: "immediate_draft", state: "DRAFT_PUSHED",
        vendor_draft_id: "MEDIA_ID_123", wechat_certified: true, wechat_configured: true,
        can_operate_node: true, planned_at_utc: "2026-12-12T02:00:00Z", updated_at: "2026-12-11T02:00:00Z",
      },
      {
        id: "att-wx-pub", target_id: "t2", draft_id: "gzh-d1", title: "保险科普自动正式发表任务",
        platform: "GongZhongHao", account_nickname: "张伟保险专栏", content_type: "wechat_draft",
        execution_mode: "publish", schedule_mode: "auto_publish", state: "PUBLISHING",
        vendor_draft_id: "MEDIA_ID_456", platform_post_id: "PUB_ID_456", wechat_certified: true, wechat_configured: true,
        can_operate_node: true, planned_at_utc: "2026-12-12T03:00:00Z", updated_at: "2026-12-11T02:00:00Z",
      },
    ],
  }));
  await page.route("**/api/ops/publish-tasks/att-wx-draft/publish-draft", async (route) => {
    promotedTaskId = "att-wx-draft";
    await route.fulfill({ json: { id: "att-wx-draft", state: "PUBLISHING", platform_post_id: "PUB_NEW_1" } });
  });
  await page.route("**/api/ops/publish-tasks/att-wx-pub/reconcile", async (route) => {
    reconciledTaskId = "att-wx-pub";
    await route.fulfill({ json: { id: "att-wx-pub", state: "PUBLISHED", evidence_url: "https://mp.weixin.qq.com/s/ok" } });
  });

  // 1. SettingsPage: 微信公众号 tab + connectivity check
  await page.goto("/#settings");
  await page.getByRole("button", { name: "微信公众号" }).click();
  await expect(page.getByRole("textbox", { name: "默认 AppID" })).toHaveValue("wx_sys_demo");
  await page.getByRole("button", { name: "测试微信连通性" }).click();
  await expect(page.getByText(/微信公众号接口连通正常（当前草稿箱已有 5 篇草稿）/)).toBeVisible();

  // 2. OpsAccounts: add WeChat Official Account with ZERO local desktop nodes
  await page.goto("/#ops-accounts");
  await page.getByRole("button", { name: /接入公众号（官方API）/ }).click();
  const modal = page.locator(".modal").last();
  await modal.getByLabel("公众号名称（必填）").fill("张伟保险专栏");
  await modal.getByLabel("公众号 AppID").fill("wx_demo_1234");
  await modal.getByLabel("公众号 AppSecret").fill("secret_demo_1234");
  await modal.getByLabel(/该公众号已通过微信认证/).check();
  await modal.getByRole("button", { name: "保存并接入" }).click();
  await expect(page.getByText("张伟保险专栏", { exact: true })).toBeVisible();
  await expect(page.getByText("官方API · 已认证可发表")).toBeVisible();

  // 3. OpsTasks: create WeChat auto_publish task + verify 一键转正式发表 & 核对发表状态
  await page.goto("/#ops-tasks");
  await expect(page.getByRole("button", { name: /一键转正式发表/ })).toBeVisible();
  await page.getByRole("button", { name: /一键转正式发表/ }).click();
  await expect.poll(() => promotedTaskId).toBe("att-wx-draft");
  await page.getByRole("button", { name: "核对发表状态" }).click();
  await expect.poll(() => reconciledTaskId).toBe("att-wx-pub");

  // Open 新建发布任务 modal and verify 3 WeChat execution modes + body images summary
  await page.getByRole("button", { name: /新建发布任务/ }).click();
  const formModal = page.locator(".modal").last();
  await formModal.getByLabel("当前批准稿件").selectOption("gzh-d1");
  await formModal.getByLabel("明确发布账号").selectOption("wx-acc-ui-1");
  await expect(formModal).toContainText("已关联 2 张服务端配图");
  await formModal.getByLabel("执行方式").selectOption("auto_publish");
  await formModal.getByLabel("计划时间（北京时间）").fill("2027-06-01T10:30");
  await formModal.getByLabel("文章作者（最多 8 字，可选）").fill("张伟");
  await formModal.getByRole("button", { name: "创建发布任务" }).click();
  await expect.poll(() => createdSchedulePayload?.schedule_mode).toBe("auto_publish");
  expect(createdSchedulePayload?.mode).toBe("publish");
  expect(createdSchedulePayload?.platform_options?.author).toBe("张伟");
});

test("非管理员通过「管理 → 个人配置」独立配置个人微信公众号，且无法访问管理员系统设置", async ({ page }) => {
  const items: any[] = [];
  let createdItemPayload: any = null;

  const buildResp = () => ({
    items,
    default_id: items.find((i) => i.is_default)?.id || items[0]?.id || null,
    total_count: items.length,
    enabled_count: items.filter((i) => i.enabled).length,
    configured: items.some((i) => i.configured),
  });

  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: {
      id: "leader-1", name: "张伟", role: "leader",
      features: ["assets", "drafts", "ops-accounts", "ops-tasks"],
    },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 0, need_media: 0, need_publish: 0 } },
  }));
  await page.route("**/api/my/wechat-settings/items/*/check", async (route) => {
    if (items[0]) {
      items[0] = { ...items[0], login_status: "API已连通", is_verified: true };
    }
    await route.fulfill({ json: { ok: true, draft_count: 4, item_id: items[0]?.id || "wx-item-1" } });
  });
  await page.route("**/api/my/wechat-settings/items", async (route) => {
    if (route.request().method() === "POST") {
      createdItemPayload = route.request().postDataJSON();
      items.push({
        id: "wx-item-1",
        is_default: true,
        enabled: true,
        nickname: createdItemPayload.nickname,
        app_id: createdItemPayload.app_id,
        app_secret_configured: true,
        configured: true,
        author: createdItemPayload.author || "",
        enable_freepublish: Boolean(createdItemPayload.enable_freepublish),
        need_open_comment: Boolean(createdItemPayload.need_open_comment),
        miniprograms: createdItemPayload.miniprograms || [],
        account_id: "wx-personal-acc-1",
        account_nickname: createdItemPayload.nickname,
        login_status: "已配置待测",
        is_verified: false,
      });
      await route.fulfill({ json: buildResp() });
      return;
    }
    await route.continue();
  });
  await page.route("**/api/my/wechat-settings", async (route) => {
    await route.fulfill({ json: buildResp() });
  });

  await page.goto("/#assets");
  // Non-admin sees 「个人配置」 under 管理, and does NOT see 「系统设置」
  await expect(page.getByRole("button", { name: "系统设置", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "个人配置", exact: true })).toBeVisible();

  // Direct visit to #settings still blocked for non-admin
  await page.goto("/#settings");
  await expect(page.getByRole("heading", { name: "仅管理员可访问" })).toBeVisible();

  // Click 「个人配置」 and configure personal isolated WeChat Official Account via multi-OA modal
  await page.getByRole("button", { name: "个人配置", exact: true }).click();
  await expect(page.getByText(/当前配置仅对你的登录账号/)).toBeVisible();
  await page.getByRole("button", { name: /新增公众号/ }).first().click();
  const modal = page.locator(".modal").last();
  await modal.getByLabel("公众号名称（必填）").fill("张伟个人规划号");
  await modal.getByRole("textbox", { name: "公众号 AppID" }).fill("wx_zhangwei_888");
  await modal.getByRole("textbox", { name: /公众号 AppSecret/ }).fill("zw_secret_999");
  await modal.getByLabel("默认作者名（最多 8 个汉字，可选）").fill("张伟");
  await modal.getByLabel(/已通过微信认证/).check();
  await modal.getByRole("button", { name: /保存/ }).click();
  await expect.poll(() => createdItemPayload?.app_id).toBe("wx_zhangwei_888");
  await expect(page.getByText("张伟个人规划号", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: /测试连通/ }).click();
  await expect(page.getByText(/连通正常.*4 篇草稿/)).toBeVisible();
});

test("非视频图文贴/公众号在新建发布任务中可选图文贴自动发布入口，且公众号不重复展示配图和本机节点名", async ({ page }) => {
  let createdPayload: any = null;

  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: {
      id: "leader-2", name: "张伟", role: "leader",
      features: ["assets", "drafts", "ops-accounts", "ops-tasks", "ops-calendar"],
    },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 0, need_media: 0, need_publish: 0 } },
  }));
  await page.route("**/api/ops/publish-tasks", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/schedules", async (route) => {
    if (route.request().method() === "POST") {
      createdPayload = route.request().postDataJSON();
      await route.fulfill({ json: { id: "sch-pics-1", publish_task_id: "att-pics-1" } });
      return;
    }
    await route.fulfill({ json: [] });
  });
  await page.route("**/api/drafts/options", (route) => route.fulfill({
    json: [
      { id: "tietu-d1", title: "视频没人咨询，缺的往往是让人找你的理由", skill: "tietu-writer", version: 1, approved_version: 1, read_only: false },
      { id: "gzh-d2", title: "视频没人咨询，缺的是让人找你的理由", skill: "gzh-writer", version: 1, approved_version: 1, read_only: false },
    ],
  }));
  await page.route("**/api/schedules/content-options**", (route) => {
    const url = new URL(route.request().url());
    const did = url.searchParams.get("draft_id");
    if (did === "tietu-d1") {
      return route.fulfill({
        json: {
          version: 1,
          title: "视频没人咨询，缺的往往是让人找你的理由",
          publish_copy: "第一张图讲痛点，第二张图给清单。",
          video: null,
          cover: null,
          images: ["card-01-cover.png", "card-02-compare.png"],
          image_metas: [
            { id: "img-1", filename: "card-01-cover.png", storage_mode: "server", bytes: 120000 },
            { id: "img-2", filename: "card-02-compare.png", storage_mode: "server", bytes: 130000 },
          ],
          default_content_type: "pics",
        },
      });
    }
    return route.fulfill({
      json: {
        version: 1,
        title: "视频没人咨询，缺的是让人找你的理由",
        publish_copy: "公众号长文正文。",
        video: null,
        cover: "公众号头条封面-2.35x1.png",
        cover_meta: { id: "cov-gzh", filename: "公众号头条封面-2.35x1.png", storage_mode: "server", bytes: 420000 },
        images: ["公众号配图-1-16x9.png", "公众号配图-2-16x9.png"],
        image_metas: [
          { id: "gimg-1", filename: "公众号配图-1-16x9.png", storage_mode: "server", bytes: 200000 },
          { id: "gimg-2", filename: "公众号配图-2-16x9.png", storage_mode: "server", bytes: 210000 },
        ],
        default_content_type: "pics",
      },
    });
  });
  await page.route("**/api/ops/schedule-accounts**", (route) => {
    const url = new URL(route.request().url());
    const plat = url.searchParams.get("platform");
    if (plat === "公众号") {
      return route.fulfill({
        json: [{
          id: "wx-farm-z",
          nickname: "农场主Z",
          node_id: null,
          node_name: "服务端直连微信官方 API",
          wechat_configured: true,
          wechat_certified: false,
        }],
      });
    }
    return route.fulfill({
      json: [{
        id: plat === "抖音" ? "dy-acc-1" : "xhs-acc-1",
        nickname: plat === "抖音" ? "张伟抖音号" : "张伟小红书号",
        node_name: "zhangweiar的MacBook Air",
      }],
    });
  });
  await page.route("**/api/ops/publish-options/**", (route) => {
    const u = route.request().url();
    if (u.includes("GongZhongHao")) {
      return route.fulfill({ json: { platform: "GongZhongHao", contentTypes: ["wechat_draft"], high_freq_fields: [] } });
    }
    // Even if upstream schema only returns ["video"], Douyin/XiaoHongShu must still expose "pics"
    return route.fulfill({ json: { platform: "Douyin", contentTypes: ["video"], high_freq_fields: [] } });
  });

  await page.goto("/#ops-tasks");
  await page.getByRole("button", { name: /新建发布任务/ }).click();
  const modal = page.locator(".modal").last();

  // 1. Check gzh-writer: no duplicate "配图 ..." paragraph, clear 官方API label (not MacBook Air)
  await modal.getByLabel("当前批准稿件").selectOption("gzh-d2");
  await expect(modal.getByLabel("明确发布账号")).toContainText("农场主Z · 官方API · 推草稿箱");
  await expect(modal.getByLabel("明确发布账号")).not.toContainText("MacBook Air");
  await expect(modal.locator("p", { hasText: /^配图 / })).toHaveCount(0);
  await expect(modal.getByText(/排版主题/)).toHaveCount(0);
  await expect(modal).toContainText("公众号配图-1-16x9.png、公众号配图-2-16x9.png");

  // Switching non-video gzh-writer to 抖音 automatically selects 图文 / 长图发布
  await modal.getByLabel("发布平台").selectOption("抖音");
  await expect(modal.getByRole("button", { name: "图文 / 长图发布", exact: true })).toHaveClass(/primary/);

  // 2. Select tietu-writer (non-video) -> opens in auto pics mode (NOT locked to 人工发布!)
  await modal.getByLabel("当前批准稿件").selectOption("tietu-d1");
  await expect(modal.getByLabel("发布平台")).toHaveValue("小红书");
  await expect(modal.getByLabel("明确发布账号")).toBeVisible();
  await expect(modal.getByRole("button", { name: "图文 / 长图发布", exact: true })).toHaveClass(/primary/);
  await expect(modal.locator("p", { hasText: /^配图 / })).toHaveCount(0);
  await expect(modal).toContainText("card-01-cover.png、card-02-compare.png");

  // Switch platform to 抖音 -> still has 明确发布账号 & 图文 / 长图发布, and creates pics auto_publish task!
  await modal.getByLabel("发布平台").selectOption("抖音");
  await expect(modal.getByRole("button", { name: "图文 / 长图发布", exact: true })).toHaveClass(/primary/);
  await modal.getByLabel("明确发布账号").selectOption("dy-acc-1");
  await modal.getByLabel("计划时间（北京时间）").fill("2027-06-01T10:30");
  await modal.getByRole("button", { name: "创建发布任务" }).click();

  await expect.poll(() => createdPayload?.content_type).toBe("pics");
  expect(createdPayload?.account_id).toBe("dy-acc-1");
  expect(createdPayload?.platform).toBe("抖音");
  expect(createdPayload?.mode).toBe("publish");
  expect(createdPayload?.schedule_mode).toBe("auto_publish");
});

test("评论与私信页支持获取周期、账号切换、状态筛选与结构化私信对话展示", async ({ page }) => {
  const commentQueries: Array<{ aid: string; days: string }> = [];
  const sessionQueries: Array<{ aid: string; days: string }> = [];

  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: {
      id: "admin-1", name: "管理员", role: "admin",
      features: ["ops-accounts", "ops-interactions"],
    },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 0, need_media: 0, need_publish: 0 } },
  }));
  await page.route("**/api/ops/accounts", (route) => route.fulfill({
    json: [
      { id: "acc-dy-1", platform: "Douyin", platform_name: "抖音", nickname: "张伟抖音号", vendor_uid: "dy_1", availability_status: "ready", can_operate_node: true, account_status: "active" },
      { id: "acc-dy-dup", platform: "Douyin", platform_name: "抖音", nickname: "张伟抖音号", vendor_uid: "dy_1", availability_status: "node_offline", can_operate_node: true, account_status: "active" },
      { id: "acc-xhs-1", platform: "XiaoHongShu", platform_name: "小红书", nickname: "小刺猬先生", vendor_uid: "xhs_1", availability_status: "ready", can_operate_node: true, account_status: "active" },
    ],
  }));
  await page.route("**/api/ops/comments/summary", (route) => route.fulfill({ json: { todayNew: 3, unreplied: 2 } }));
  await page.route(/\/api\/ops\/comments(?:\?|$)/, (route) => {
    const url = new URL(route.request().url());
    const aid = url.searchParams.get("account_id") || "";
    const days = url.searchParams.get("days") || "0";
    commentQueries.push({ aid, days });
    const rows = aid === "acc-xhs-1"
      ? [
          {
            commentId: "cmt-xhs-1",
            content: "小红书怎么联系？",
            postId: "6afec3cb000000002500803f",
            postTitle: "招聘公告详情",
            postType: "图文",
            postUrl: "https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=DEMO1",
            nickname: "咨询客户",
            replied: false,
            likeCount: 3,
            createTime: "2026-12-11 20:00",
            account_id: "acc-xhs-1",
            account_nickname: "小刺猬先生",
            platform: "XiaoHongShu",
            platform_name: "小红书",
          },
          {
            commentId: "cmt-xhs-2",
            content: "已收到感谢",
            postId: "6afec3cb0000000025008040",
            postTitle: "面试攻略",
            postUrl: "https://www.xiaohongshu.com/explore/6afec3cb0000000025008040",
            nickname: "已回复粉丝",
            replied: true,
            createTime: "2026-12-10 18:00",
            account_id: "acc-xhs-1",
            account_nickname: "小刺猬先生",
            platform: "XiaoHongShu",
            platform_name: "小红书",
          },
        ]
      : [
          {
            commentId: "cmt-dy",
            content: "抖音怎么咨询？",
            postId: "7450000000001",
            postTitle: "核心方案拆解",
            postUrl: "https://www.douyin.com/video/7450000000001",
            nickname: "咨询客户",
            replied: false,
            createTime: "2026-12-11 20:00",
            account_id: "acc-dy-1",
            account_nickname: "张伟抖音号",
            platform: "Douyin",
            platform_name: "抖音",
          },
        ];
    return route.fulfill({
      json: {
        allow_interaction_write: true,
        period_days: Number(days),
        fetched_at: "2026-12-11 23:30:00",
        total: rows.length,
        list: rows,
      },
    });
  });
  await page.route(/\/api\/ops\/messages\/sessions(?:\?|$)/, (route) => {
    const url = new URL(route.request().url());
    const aid = url.searchParams.get("account_id") || "";
    const days = url.searchParams.get("days") || "0";
    sessionQueries.push({ aid, days });
    return route.fulfill({
      json: {
        allow_interaction_write: true,
        period_days: Number(days),
        fetched_at: "2026-12-11 23:30:00",
        total: 2,
        list: [
          {
            sessionId: "sess-1",
            peerNickname: "私信意向客户",
            lastMessage: "[笔记] 招聘信息",
            lastSelfSend: false,
            lastDirection: "in",
            messageType: "note",
            unreadCount: 2,
            lastTime: "2026-12-11 20:10",
            postId: "6afec3cb000000002500803f",
            postTitle: "招聘信息",
            postType: "图文",
            postUrl: "https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=DEMO1",
            postMatchSource: "message",
            account_id: aid || "acc-dy-1",
            account_nickname: aid === "acc-xhs-1" ? "小刺猬先生" : "张伟抖音号",
            platform: aid === "acc-xhs-1" ? "XiaoHongShu" : "Douyin",
            platform_name: aid === "acc-xhs-1" ? "小红书" : "抖音",
          },
          {
            sessionId: "sess-2",
            peerNickname: "已读联系人",
            lastMessage: "好的收到",
            lastSelfSend: true,
            lastDirection: "out",
            lastDirectionVerified: true,
            messageType: "text",
            unreadCount: 0,
            lastTime: "2026-12-09",
            account_id: aid || "acc-dy-1",
            account_nickname: aid === "acc-xhs-1" ? "小刺猬先生" : "张伟抖音号",
            platform: aid === "acc-xhs-1" ? "XiaoHongShu" : "Douyin",
            platform_name: aid === "acc-xhs-1" ? "小红书" : "抖音",
          },
          {
            sessionId: "sess-3",
            peerNickname: "待校准历史联系人",
            lastMessage: "这个没有了",
            lastSelfSend: false,
            lastDirection: "in",
            lastDirectionVerified: false,
            messageType: "text",
            unreadCount: 0,
            lastTime: "2026-12-07 17:17",
            account_id: aid || "acc-dy-1",
            account_nickname: aid === "acc-xhs-1" ? "小刺猬先生" : "张伟抖音号",
            platform: aid === "acc-xhs-1" ? "XiaoHongShu" : "Douyin",
            platform_name: aid === "acc-xhs-1" ? "小红书" : "抖音",
          },
        ],
      },
    });
  });
  await page.route("**/api/ops/messages/sessions/sess-3/messages**", (route) =>
    route.fulfill({
      json: {
        total: 2,
        lastSelfSend: true,
        lastDirection: "out",
        lastDirectionVerified: true,
        fetched_at: "2026-12-11 23:30:06",
        list: [
          { id: "s3-1", senderName: "待校准历史联系人", direction: "in", isSelf: false, fromSelf: false, text: "请问还在招吗", messageType: "text", createTime: "2026-12-07 15:12" },
          { id: "s3-2", senderName: "小刺猬先生", direction: "out", isSelf: true, fromSelf: true, text: "这个没有了", messageType: "text", createTime: "2026-12-07 17:17" },
        ],
      },
    }),
  );
  await page.route("**/api/ops/messages/sessions/sess-1/messages**", (route) =>
    route.fulfill({
      json: {
        total: 3,
        fetched_at: "2026-12-11 23:30:05",
        list: [
          { id: "m0", senderName: "私信意向客户", direction: "in", isSelf: false, fromSelf: false, text: "[分享视频]", messageType: "video", createTime: "2026-12-11 20:07" },
          { id: "m1", senderName: "私信意向客户", direction: "in", isSelf: false, fromSelf: false, text: "[笔记] 招聘信息", messageType: "note", createTime: "2026-12-11 20:08" },
          { id: "m2", senderName: "小刺猬先生", direction: "out", isSelf: true, fromSelf: true, text: "您好，发您报名链接", messageType: "text", createTime: "2026-12-11 20:10" },
        ],
      },
    }),
  );

  await page.goto("/#ops-interactions");
  const periodPicker = page.getByLabel("获取周期");
  const picker = page.getByLabel("选择互动账号");
  await expect(periodPicker).toHaveValue("30");
  await expect(picker).toBeVisible();
  // Deduplicated: 1 "全部" option + 2 unique accounts (duplicate dy_1 collapsed)
  await expect(picker.locator("option")).toHaveCount(3);
  await expect(page.getByText("抖音怎么咨询？")).toBeVisible();
  // Both 评论聚合 and 私信会话 tables have dedicated 原始帖子内容 column with clickable target="_blank" links
  await expect(page.getByRole("columnheader", { name: "原始帖子内容" })).toHaveCount(2);
  const cmtPostLink = page.locator("a.ops-post-link", { hasText: "核心方案拆解" });
  await expect(cmtPostLink).toBeVisible();
  await expect(cmtPostLink).toHaveAttribute("href", "https://www.douyin.com/video/7450000000001");
  await expect(cmtPostLink).toHaveAttribute("target", "_blank");

  const dmPostLink = page.locator("a.ops-post-link", { hasText: "招聘信息" });
  await expect(dmPostLink).toBeVisible();
  await expect(dmPostLink).toHaveAttribute("href", "https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=DEMO1");
  await expect(dmPostLink).toHaveAttribute("target", "_blank");

  // Independent heartbeats: comments default 5m (300s) + toggle off; DM default 30s + toggle off
  const cmtHbSelect = page.getByLabel("评论心跳频率");
  await expect(cmtHbSelect).toHaveValue("300");
  await expect(page.getByText("评论心跳 · 5分钟")).toBeVisible();
  await cmtHbSelect.selectOption("0");
  await expect(page.getByText("评论心跳已关闭")).toBeVisible();

  const dmHbSelect = page.getByLabel("私信心跳频率");
  await expect(dmHbSelect).toHaveValue("30");
  await expect(page.getByText("心跳中 · 30s", { exact: true })).toBeVisible();
  await dmHbSelect.selectOption("0");
  await expect(page.getByText("心跳已关闭", { exact: true })).toBeVisible();

  // Red numeric unread alert indicators on 私信会话 card title, filter tab, and row cell
  await expect(page.getByTestId("dm-unread-alert-pill")).toContainText("未读预警 2");
  await expect(page.getByTestId("dm-unread-tab-count")).toHaveText("1");
  await expect(page.getByTestId("dm-row-unread-badge")).toHaveText("2");

  await expect(page.getByText("私信意向客户")).toBeVisible();
  await expect(page.getByText("已读联系人")).toBeVisible();

  // Switch period to 7 days
  await periodPicker.selectOption("7");
  await expect.poll(() => commentQueries.some((q) => q.days === "7")).toBe(true);
  await expect.poll(() => sessionQueries.some((q) => q.days === "7")).toBe(true);

  // Switch account to Xiaohongshu and test comment status tabs
  await picker.selectOption("acc-xhs-1");
  await expect.poll(() => commentQueries.some((q) => q.aid === "acc-xhs-1")).toBe(true);
  await expect(page.getByText("小红书怎么联系？")).toBeVisible();
  await expect(page.getByText("已收到感谢")).toBeVisible();
  await page.getByRole("button", { name: /^待回复/ }).click();
  await expect(page.getByText("小红书怎么联系？")).toBeVisible();
  await expect(page.getByText("已收到感谢")).toHaveCount(0);

  // Session list displays 我方 / 对方 / 待校准 tags (never mislabels unverified historical sessions as 对方)
  await expect(page.locator(".ops-dir-tag.is-peer")).toHaveCount(1);
  await expect(page.locator(".ops-dir-tag.is-self")).toHaveCount(1);
  await expect(page.locator(".ops-dir-tag.is-pending")).toHaveCount(1);
  // Opening unverified session immediately calibrates its row from 待校准 -> 我方
  const pendingRow = page.locator("tr", { hasText: "待校准历史联系人" });
  await pendingRow.getByRole("button", { name: "查看消息" }).click();
  await page.getByRole("button", { name: "关闭" }).click();
  await expect(pendingRow.locator(".ops-dir-tag.is-self")).toHaveText("我方");
  await expect(page.locator(".ops-dir-tag.is-pending")).toHaveCount(0);

  // Test unread-only DM filter & structured chat bubble modal
  await page.getByRole("tablist", { name: "私信会话筛选" }).getByRole("button", { name: /^仅看未读/ }).click();
  await expect(page.getByText("私信意向客户")).toBeVisible();
  await expect(page.getByText("已读联系人")).toHaveCount(0);

  await page.getByRole("button", { name: "查看消息" }).first().click();
  const dlg = page.getByRole("dialog");
  await expect(dlg.locator("a.ops-post-link", { hasText: "原帖：招聘信息" })).toHaveAttribute(
    "href",
    "https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=DEMO1",
  );
  await expect(dlg).toContainText("您好，发您报名链接");
  await expect(dlg.locator(".dm-msg.is-peer")).toHaveCount(2);
  await expect(dlg.locator(".dm-msg.is-self")).toHaveCount(1);
  await expect(dlg.locator(".dm-msg.is-peer").first()).toContainText("对方");
  await expect(dlg.locator(".dm-msg.is-peer").first()).toContainText("视频");
  await expect(dlg.locator(".dm-msg.is-self").first()).toContainText("我方");
  await expect(dlg.locator(".dm-msg.is-self").first()).toContainText("小刺猬先生");
  await expect(dlg.getByRole("button", { name: "刷新对话" })).toBeVisible();
});

test("文章排版：待发布任务中默认开启中文精排预清洗、切换主题、删除稿件配图并自动刷新预览", async ({ page }) => {
  let savedLayoutReq: any = null;
  let initialPreviewReq: any = null;
  let previewCount = 0;
  let deletedAssetId = "";
  let mockAssets = [
    {
      id: "img-a1",
      draft_id: "draft-gzh-mofang",
      draft_version: 1,
      type: "image",
      filename: "公众号配图-1-16x9.png",
      storage_mode: "server",
      bytes: 1160000,
      sort_order: 0,
    },
    {
      id: "img-a2",
      draft_id: "draft-gzh-mofang",
      draft_version: 1,
      type: "image",
      filename: "熊掌柜封面.png",
      storage_mode: "server",
      bytes: 4950000,
      sort_order: 1,
    },
  ];

  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: { id: "admin-1", name: "管理员", role: "admin", features: ["assets", "drafts", "ops-tasks"] },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 1, need_media: 0, need_publish: 1 } },
  }));
  await page.route("**/api/assets", (route) => route.fulfill({ json: mockAssets }));
  await page.route("**/api/assets/img-*", (route) => {
    if (route.request().method() === "DELETE") {
      deletedAssetId = route.request().url().split("/").pop() || "";
      mockAssets = mockAssets.filter((a) => a.id !== deletedAssetId);
      return route.fulfill({ json: { ok: true, id: deletedAssetId } });
    }
    return route.continue();
  });
  await page.route("**/api/assets/pending-content", (route) => route.fulfill({
    json: [
      {
        id: "draft-gzh-mofang",
        title: "家庭保单避坑实操指南",
        skill: "gzh-writer",
        version: 1,
        approved_version: 1,
        publish_derivative: true,
        media_status: "pending",
        status: "approved",
        body: "导语：先看条款再看价格。\n\n一、核心原则\n\n第一步：梳理负债。\n第二步：配齐医疗。",
        platforms: ["公众号"],
        children: [],
        jobs: [],
      },
    ],
  }));
  await page.route("**/api/assets/cards/presets", (route) => route.fulfill({ json: { styles: [], palettes: [] } }));
  await page.route("**/api/assets/cards/draft-gzh-mofang/status**", (route) => route.fulfill({ json: { job: null } }));
  await page.route("**/api/wechat/layout/themes", (route) => route.fulfill({
    json: {
      default_theme_id: "elegant-gold",
      themes: [
        {
          id: "elegant-gold", name: "雅致·古铜金", category: "金融商务", industries: ["保险"],
          description: "沉稳古铜金",
          palette: { primary: "#B68944", accent: "#7A5B2B", bg_main: "#FFFFFF", bg_outer: "#E8DFD1", text_main: "#333333", text_dark_bg: "#FFFFFF", card_bg: "#FAF7F2", quote_bg: "#2B2824", highlight_bg: "rgba(182,137,68,0.14)", divider: "#DDD2C0" },
        },
        {
          id: "yuelu-zaowu", name: "月鹿造物·编辑暖调", category: "杂志专栏", industries: ["综合"],
          description: "莫兰迪绿灰+橘棕",
          palette: { primary: "#B8623A", accent: "#C27840", bg_main: "#F4EFE6", bg_outer: "#8A9A88", text_main: "#3E3830", text_dark_bg: "#F4EFE6", card_bg: "#EEE8DC", quote_bg: "#3E3830", highlight_bg: "rgba(194,120,64,0.16)", divider: "#C8B89C" },
        },
      ],
    },
  }));
  await page.route("**/api/wechat/layout/preview", async (route) => {
    const body = route.request().postDataJSON() || {};
    previewCount += 1;
    if (!initialPreviewReq) initialPreviewReq = body;
    if (body.save_to_draft) savedLayoutReq = body;
    const tid = body.theme_id || "elegant-gold";
    await route.fulfill({
      json: {
        html: `<section data-theme="${tid}"><p>排版预览内容（${tid}）</p></section>`,
        theme_id: tid,
        theme_name: tid === "yuelu-zaowu" ? "月鹿造物·编辑暖调" : "雅致·古铜金",
        palette: { primary: tid === "yuelu-zaowu" ? "#B8623A" : "#B68944" },
        components_used: ["intro_card", "section_heading", "steps_card"],
        component_labels: ["引言/摘要卡片（深色底）", "章节标题（编号方块+渐变线）", "步骤卡片"],
        saved: Boolean(body.save_to_draft),
      },
    });
  });

  await page.goto("/#assets");
  await page.getByRole("button", { name: "选择上传" }).click();
  // Streamlined 2-tab WeChat drawer opens directly on 「文章排版」 (redundant 排版封面对 & 文章魔方排版 removed)
  await expect(page.getByRole("tab", { name: "文章魔方排版" })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "排版封面对 / 信息卡" })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "文章排版" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("button", { name: "模仿对标文章骨架" })).toHaveCount(0);
  await expect(page.getByText(/启用中文精排预清洗/)).toHaveCount(0);
  // 6 curated 1-click theme cards visible directly; full 50 themes + brand color tucked under 更多主题
  await expect(page.getByRole("radio", { name: /金融古铜金/ })).toBeVisible();
  const previewFrame = page.locator("iframe[title='文章排版预览']");
  await expect(previewFrame).toBeVisible();
  await expect(previewFrame).toHaveAttribute("sandbox", "allow-same-origin");
  expect(initialPreviewReq?.baoyu_cjk_format).toBe(true);

  // Switch theme to 月鹿造物·编辑暖调 (杂志暖调) via curated 1-click card
  await page.getByRole("radio", { name: /杂志暖调/ }).click();

  // Expand 更多主题 to verify brand color select remains accessible
  await page.getByText(/更多主题（全部/).click();
  await expect(page.getByRole("combobox", { name: "选择品牌主色" })).toBeVisible();

  // Save layout config to draft
  await page.getByRole("button", { name: "保存排版方案到稿件" }).click();
  await expect.poll(() => Boolean(savedLayoutReq?.save_to_draft)).toBe(true);
  expect(savedLayoutReq?.theme_id).toBe("yuelu-zaowu");
  expect(savedLayoutReq?.baoyu_cjk_format).toBe(true);

  // Switch to 「封面与配图」 tab to delete uploaded draft image and verify auto preview refresh
  const drawer = page.locator("dialog[open]");
  await drawer.getByRole("tab", { name: /封面与配图/ }).click();
  await expect(drawer.getByText("当前稿件图文顺序（2/35）")).toBeVisible();
  const previewBeforeDelete = previewCount;
  await drawer.getByRole("button", { name: "删除配图 熊掌柜封面.png" }).click();
  await drawer.getByRole("button", { name: "确认删除" }).click();
  await expect.poll(() => deletedAssetId).toBe("img-a2");
  await expect(drawer.getByText("当前稿件图文顺序（1/35）")).toBeVisible();
  await expect(drawer.getByText("熊掌柜封面.png")).toHaveCount(0);
  // Switch back to 文章排版 to verify refreshed preview count
  await drawer.getByRole("tab", { name: "文章排版" }).click();
  await expect.poll(() => previewCount).toBeGreaterThan(previewBeforeDelete);
});



