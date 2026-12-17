import { expect, test } from "@playwright/test";

test("账号与授权页清理冗余按钮并将从执行端移除改名为删除", async ({ page }) => {
  await page.route("**/api/auth/me", (route) =>
    route.fulfill({
      json: {
        id: "u-leader",
        username: "leader",
        name: "李驰",
        role: "leader",
        team_id: "t-1",
        ip_ids: [],
        features: ["ops-accounts", "ops-challenges"],
        is_admin: false,
      },
    }),
  );
  await page.route("**/api/ips", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/notifications", (route) => route.fulfill({ json: { items: [], unread_count: 0 } }));
  await page.route("**/api/ops/notifications**", (route) => route.fulfill({ json: { unread_count: 0 } }));
  await page.route("**/api/ops/account-health", (route) =>
    route.fulfill({ json: { accounts: [], expired_count: 0, total: 0 } }),
  );
  await page.route("**/api/ops/accounts**", (route) =>
    route.fulfill({
      json: [
        {
          id: "acc-dy",
          nickname: "测试抖音号",
          vendor_uid: "2099438400150870",
          platform: "Douyin",
          platform_name: "抖音",
          node_name: "zhangweiar的MacBook Air",
          node_status: "online",
          owner_name: "李驰",
          login_status: "登录有效",
          availability_status: "ready",
          active: true,
          account_status: "active",
          can_manage: true,
          can_operate_node: true,
          can_remove: true,
        },
        {
          id: "acc-sph",
          nickname: "测试视频号",
          vendor_uid: "sphNqbQR67jYNP0",
          platform: "Channels",
          platform_name: "视频号",
          node_name: "zhangweiar的MacBook Air",
          node_status: "online",
          owner_name: "李驰",
          login_status: "登录失效",
          availability_status: "platform_expired",
          active: true,
          account_status: "active",
          is_verified: false,
          can_manage: true,
          can_operate_node: true,
          can_remove: true,
        },
        {
          id: "acc-gzh",
          nickname: "测试公众号",
          vendor_uid: "3634773861",
          remark: "个人配置自动绑定",
          platform: "GongZhongHao",
          platform_name: "公众号",
          node_name: "服务端直连微信官方 API",
          node_status: "online",
          owner_name: "李驰",
          login_status: "登录有效",
          availability_status: "ready",
          active: true,
          account_status: "active",
          wechat_configured: false,
          can_manage: true,
          can_operate_node: true,
          can_remove: true,
        },
      ],
    }),
  );
  await page.route("**/api/ops/nodes", (route) =>
    route.fulfill({
      json: {
        latest_agent_version: "3.3.0",
        allow_account_hard_delete: false,
        nodes: [
          {
            id: "node-1",
            name: "测试执行端A",
            owner_user_id: "u-leader",
            owner_name: "李驰",
            status: "offline",
            agent_online: false,
            mcp_online: false,
            is_default: true,
            agent_version: "3.3.0",
            vcat_version: "3.1.0",
            channel: "long_poll",
            can_manage: true,
          },
          {
            id: "node-2",
            name: "测试执行端B",
            owner_user_id: "u-leader",
            owner_name: "李驰",
            status: "revoked",
            agent_online: false,
            mcp_online: false,
            is_default: false,
            agent_version: "3.3.0",
            vcat_version: "3.1.0",
            channel: "long_poll",
            can_manage: true,
          },
        ],
      },
    }),
  );

  await page.goto("/#ops-accounts");

  // Header shows 账号昵称 (no UID), UID and remark lines are hidden, platform names render as highlighted pills
  await expect(page.getByRole("columnheader", { name: "账号昵称", exact: true })).toBeVisible();
  await expect(page.getByText("2099438400150870")).toHaveCount(0);
  await expect(page.getByText("sphNqbQR67jYNP0")).toHaveCount(0);
  await expect(page.getByText("3634773861")).toHaveCount(0);
  await expect(page.getByText("个人配置自动绑定")).toHaveCount(0);

  // 1. 抖音 row: only 获取登录链接 + 删除 + highlighted platform pill
  const dyRow = page.locator("tr", { hasText: "测试抖音号" });
  await expect(dyRow.locator(".ops-platform-pill.is-douyin")).toHaveText("抖音");
  await expect(dyRow.getByRole("button", { name: "获取登录链接" })).toBeVisible();
  await expect(dyRow.getByRole("button", { name: "删除", exact: true })).toBeVisible();
  for (const removed of ["备注", "下线禁用", "逻辑删除", "从执行端移除"]) {
    await expect(dyRow.getByRole("button", { name: removed })).toHaveCount(0);
  }

  // 2. 视频号 row: only 扫码重登 + 删除 (no 备注/下线禁用/诊断/扫脸验证/逻辑删除)
  const sphRow = page.locator("tr", { hasText: "测试视频号" });
  await expect(sphRow.locator(".ops-platform-pill.is-channels")).toHaveText("视频号");
  await expect(sphRow.getByRole("button", { name: "扫码重登" })).toBeVisible();
  await expect(sphRow.getByRole("button", { name: "删除", exact: true })).toBeVisible();
  for (const removed of ["备注", "下线禁用", "诊断", "扫脸验证", "逻辑删除", "从执行端移除"]) {
    await expect(sphRow.getByRole("button", { name: removed })).toHaveCount(0);
  }

  // 3. 公众号 row: only 测试连通 + 逻辑删除 (no 备注/配置API/下线禁用)
  const gzhRow = page.locator("tr", { hasText: "测试公众号" });
  await expect(gzhRow.locator(".ops-platform-pill.is-wechat")).toHaveText("公众号");
  await expect(gzhRow.getByRole("button", { name: "测试连通" })).toBeVisible();
  await expect(gzhRow.getByRole("button", { name: "逻辑删除" })).toBeVisible();
  for (const removed of ["备注", "配置API", "下线禁用"]) {
    await expect(gzhRow.getByRole("button", { name: removed })).toHaveCount(0);
  }

  // 4. Clicking 删除 opens the renamed delete modal
  await dyRow.getByRole("button", { name: "删除", exact: true }).click();
  const delDlg = page.getByRole("dialog", { name: "删除账号 · 测试抖音号" });
  await expect(delDlg).toBeVisible();
  await expect(delDlg.getByRole("button", { name: "确认删除" })).toBeVisible();
  await delDlg.getByRole("button", { name: "关闭" }).click();

  // 5. Executor node rows: no 改名 / 一键卸载 / 吊销下线; keeps 一键升级 / 探测连接 / 移除
  const nodeA = page.locator("tr", { hasText: "测试执行端A" });
  await expect(nodeA.getByRole("button", { name: "一键升级" })).toBeVisible();
  await expect(nodeA.getByRole("button", { name: "探测连接" })).toBeVisible();
  await expect(nodeA.getByRole("button", { name: "移除" })).toBeVisible();
  for (const removed of ["改名", "一键卸载", "吊销下线"]) {
    await expect(nodeA.getByRole("button", { name: removed })).toHaveCount(0);
  }

  const nodeB = page.locator("tr", { hasText: "测试执行端B" });
  await expect(nodeB.getByRole("button", { name: "移除" })).toBeVisible();
  await expect(nodeB.getByRole("button", { name: "改名" })).toHaveCount(0);
});
