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
  await expect(page.getByLabel("默认 AppID")).toHaveValue("wx_sys_demo");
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
  let personalState: any = {
    enabled: true,
    nickname: "",
    app_id: "",
    app_secret_configured: false,
    configured: false,
    author: "",
    enable_freepublish: false,
    need_open_comment: false,
    account_id: null,
    login_status: "待配置密钥",
    is_verified: false,
  };
  let putPersonalPayload: any = null;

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
  await page.route("**/api/my/wechat-settings", async (route) => {
    if (route.request().method() === "PUT") {
      putPersonalPayload = route.request().postDataJSON();
      personalState = {
        ...personalState,
        nickname: putPersonalPayload.nickname,
        app_id: putPersonalPayload.app_id,
        author: putPersonalPayload.author,
        enabled: putPersonalPayload.enabled,
        enable_freepublish: putPersonalPayload.enable_freepublish,
        need_open_comment: putPersonalPayload.need_open_comment,
        app_secret_configured: true,
        configured: true,
        account_id: "wx-personal-acc-1",
        account_nickname: putPersonalPayload.nickname,
        login_status: "已配置待测",
      };
      await route.fulfill({ json: personalState });
      return;
    }
    await route.fulfill({ json: personalState });
  });
  await page.route("**/api/my/wechat-settings/check", async (route) => {
    personalState = { ...personalState, login_status: "API已连通", is_verified: true };
    await route.fulfill({ json: { ok: true, draft_count: 4 } });
  });

  await page.goto("/#assets");
  // Non-admin sees 「个人配置」 under 管理, and does NOT see 「系统设置」
  await expect(page.getByRole("button", { name: "系统设置", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "个人配置", exact: true })).toBeVisible();

  // Direct visit to #settings still blocked for non-admin
  await page.goto("/#settings");
  await expect(page.getByRole("heading", { name: "仅管理员可访问" })).toBeVisible();

  // Click 「个人配置」 and configure personal isolated WeChat Official Account
  await page.getByRole("button", { name: "个人配置", exact: true }).click();
  await expect(page.getByText(/当前配置仅对你的登录账号/)).toBeVisible();
  await page.getByLabel("公众号名称（必填）").fill("张伟个人规划号");
  await page.getByLabel("公众号 AppID").fill("wx_zhangwei_888");
  await page.getByLabel(/公众号 AppSecret/).fill("zw_secret_999");
  await page.getByLabel("默认作者名（最多 8 字，可选）").fill("张伟");
  await page.getByLabel(/我的公众号已通过微信认证/).check();
  await page.getByRole("button", { name: "保存个人配置" }).click();
  await expect.poll(() => putPersonalPayload?.app_id).toBe("wx_zhangwei_888");
  await expect(page.getByText(/已绑定专属发布账号「张伟个人规划号」/)).toBeVisible();

  await page.getByRole("button", { name: "测试微信连通性" }).click();
  await expect(page.getByText(/微信公众号接口连通正常（当前草稿箱已有 4 篇草稿）/)).toBeVisible();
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

test("评论与私信页展示去重账号筛选下拉框并支持按账号切换拉取评论和私信", async ({ page }) => {
  const commentQueries: string[] = [];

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
    commentQueries.push(aid);
    return route.fulfill({
      json: {
        allow_interaction_write: true,
        total: 1,
        list: [{
          commentId: aid === "acc-xhs-1" ? "cmt-xhs" : "cmt-dy",
          content: aid === "acc-xhs-1" ? "小红书怎么联系？" : "抖音怎么咨询？",
          nickname: "咨询客户",
          replied: false,
          createTime: "2026-12-11 20:00:00",
          account_id: aid || "acc-dy-1",
          account_nickname: aid === "acc-xhs-1" ? "小刺猬先生" : "张伟抖音号",
          platform_name: aid === "acc-xhs-1" ? "小红书" : "抖音",
        }],
      },
    });
  });
  await page.route(/\/api\/ops\/messages\/sessions(?:\?|$)/, (route) => {
    const url = new URL(route.request().url());
    const aid = url.searchParams.get("account_id") || "";
    return route.fulfill({
      json: {
        allow_interaction_write: true,
        total: 1,
        list: [{
          sessionId: "sess-1",
          peerNickname: "私信意向客户",
          lastMessage: "发一下资料吧",
          unreadCount: 1,
          lastTime: "2026-12-11 20:10:00",
          account_id: aid || "acc-dy-1",
          account_nickname: aid === "acc-xhs-1" ? "小刺猬先生" : "张伟抖音号",
          platform_name: aid === "acc-xhs-1" ? "小红书" : "抖音",
        }],
      },
    });
  });

  await page.goto("/#ops-interactions");
  const picker = page.getByLabel("选择互动账号");
  await expect(picker).toBeVisible();
  // Deduplicated: 1 "全部" option + 2 unique accounts (duplicate dy_1 collapsed)
  await expect(picker.locator("option")).toHaveCount(3);
  await expect(page.getByText("抖音怎么咨询？")).toBeVisible();
  await expect(page.getByRole("cell", { name: "抖音 · 张伟抖音号" }).first()).toBeVisible();
  await expect(page.getByText("私信意向客户")).toBeVisible();

  await picker.selectOption("acc-xhs-1");
  await expect.poll(() => commentQueries.includes("acc-xhs-1")).toBe(true);
  await expect(page.getByText("小红书怎么联系？")).toBeVisible();
  await expect(page.getByRole("cell", { name: "小红书 · 小刺猬先生" }).first()).toBeVisible();
});



