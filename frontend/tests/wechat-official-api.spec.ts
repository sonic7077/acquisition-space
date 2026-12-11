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
