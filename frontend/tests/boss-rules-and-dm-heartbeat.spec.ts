import { expect, test } from "@playwright/test";

test("规则管理页：老板档案无数据时隐藏下拉框、问题悬停示例、老板说明书首条展开及双来源完善建议", async ({ page }) => {
  const questionGuides = Array.from({ length: 12 }, (_, idx) => ({
    tip: `第 ${idx + 1} 问填写说明`,
    example: idx === 10 ? "600" : `第 ${idx + 1} 问参考示例内容`,
  }));
  const questions = [
    "你是谁？一句话介绍（年限、身份、做过多少案例）",
    "你的客户是谁？年龄、身份、最焦虑的一件事",
    "你卖什么？主产品、价位区间",
    "观众凭什么信你？三个能拿出证据的事实（案例、数据、资质）",
    "客户最常问你的10个问题是什么？",
    "你最看不惯同行的哪些说法？",
    "有没有不能讲的话题？包括多个账号的分工",
    "你平时说话什么风格？给两三句自己的原话",
    "有没有口头禅、固定签名？",
    "你怎么称呼观众？哪些称呼会让人反感？",
    "一条口播最长多少字？（填写正整数）",
    "你发哪些平台？哪个平台最重要？",
  ];
  let postedCandidate: any = null;

  await page.route("**/api/auth/me", (route) =>
    route.fulfill({
      json: {
        id: "admin-1",
        name: "管理员",
        role: "admin",
        features: ["writers", "knowledge", "ops-interactions", "materials", "drafts"],
      },
    }),
  );
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) =>
    route.fulfill({
      json: {
        unread_count: 0,
        items: [],
        pending_publish: { count: 0, need_media: 0, need_publish: 0 },
        unread_dm: { count: 0, sessions: 0, updated_at: "" },
      },
    }),
  );
  await page.route("**/api/writers/reference", (route) =>
    route.fulfill({ json: { questions, question_guides: questionGuides, templates: [], rule_kinds: {} } }),
  );
  await page.route("**/api/writers", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/drafts", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/records/rules", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/knowledge", (route) =>
    route.fulfill({
      json: [
        {
          id: "doc-owner-1",
          title: "张伟·老板说明书",
          category_id: "owner-manual",
          category_path: "1-老板说明书/老板说明书",
          status: "verified",
          hash: "h-owner",
        },
      ],
    }),
  );
  await page.route("**/api/default-writers", (route) =>
    route.fulfill({
      json: [
        {
          id: "default:original-video-writer",
          name: "原创口播写手",
          skill: "original-video-writer",
          kind: "content",
          version: 1,
          enhancement_version: 1,
          text: "# 原创口播\n\n## 去 AI 味儿表达规则（内置生效）\n- 不要使用给到、松弛",
          knowledge: { count: 1, documents: [], changes: { added: [], changed: [], removed: [] } },
          builtin_style_rules: [{ id: "anti-ai-vocab", category: "高频词汇", title: "禁用词", summary: "", items: [] }],
          rules: [
            {
              id: "owner-manual-default",
              title: "老板说明书：张伟·老板说明书",
              before: "",
              after: "默认优先遵循《老板说明书》中的人设定位、目标客户与口吻风格。",
              source: "owner_manual",
              is_owner_manual: true,
              detail_text: "# 张伟 · 老板说明书\n### 1. 你是谁\n9年家庭风险规划顾问",
              sources: [{ id: "doc-owner-1", title: "张伟·老板说明书", category_path: "1-老板说明书/老板说明书" }],
            },
          ],
          inactive_rule_count: 0,
          candidates: [],
          history: [],
        },
      ],
    }),
  );
  await page.route("**/api/default-writers/original-video-writer/parse-oral-file", (route) =>
    route.fulfill({
      json: {
        filename: "老板口播.txt",
        transcript: "各位朋友，先看免责条款，再看价格。",
        excerpt: "各位朋友，先看免责条款，再看价格。",
        suggested_title: "口播语感规律：老板口播",
        suggested_before: "书面化铺垫较长",
        suggested_after: "开场用短句直给核心判断，称呼各位朋友。",
        highlights: ["各位朋友，先看免责条款，再看价格。"],
        analysis_mode: "local",
      },
    }),
  );
  await page.route("**/api/default-writers/original-video-writer/candidates", async (route) => {
    postedCandidate = route.request().postDataJSON();
    await route.fulfill({ json: { id: "cand-1", ...postedCandidate, status: "candidate" } });
  });

  await page.goto("/#writers");

  // 1. Sidebar nav is renamed to 规则管理; boss profile card hides empty dropdown; removed legacy sections
  await expect(page.getByRole("button", { name: "规则管理", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "写手管理", exact: true })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "老板档案", exact: true })).toBeVisible();
  await expect(page.getByLabel("已有老板档案")).toHaveCount(0);
  await expect(page.getByLabel("专属写手")).toHaveCount(0);
  await expect(page.getByLabel("老板名称")).toBeVisible();
  await expect(page.getByRole("button", { name: "生成参考样例" })).toHaveCount(0);
  await expect(page.getByText("关联知识")).toHaveCount(0);
  await expect(page.getByText("写作与分析")).toHaveCount(0);
  await expect(page.getByText("系统内置去 AI 味表达规则")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "生成老板说明书" })).toBeVisible();

  // 2. Questionnaire: Q3 omits 免费资料; hovering Q1 hint icon displays tip + copyable example
  await page.getByText(/老板内容完善/).click();
  await expect(page.getByText("3. 你卖什么？主产品、价位区间")).toBeVisible();
  await expect(page.getByText(/免费资料想给什么/)).toHaveCount(0);
  await page.getByRole("button", { name: "第1问填写提示与示例" }).hover();
  const tip = page.getByRole("tooltip");
  await expect(tip).toContainText("第 1 问填写说明");
  await expect(tip).toContainText("第 1 问参考示例内容");
  await expect(tip.getByRole("button", { name: "复制示例" })).toBeVisible();

  // 3. Default writer modal: no 知识版本与变化; owner manual is default 1st rule with triangle expand
  await page.getByRole("button", { name: "规则与知识增强" }).click();
  const dlg = page.getByRole("dialog", { name: /原创口播写手/ });
  await expect(dlg.getByText("知识版本与变化")).toHaveCount(0);
  const ownerSummary = dlg.getByText("老板说明书：张伟·老板说明书");
  await expect(ownerSummary).toBeVisible();
  await ownerSummary.click();
  await expect(dlg).toContainText("9年家庭风险规划顾问");

  // 4. Proposal modal: only 2 rule sources (知识库内容 + 上传老板日常口播文件解析), upload & parse oral file
  await dlg.getByRole("button", { name: "提交完善建议" }).click();
  const propDlg = page.getByRole("dialog", { name: "提交完善建议" });
  const sourceSelect = propDlg.getByLabel("规则来源");
  await expect(sourceSelect.locator("option")).toHaveCount(2);
  await expect(propDlg.getByLabel("参考分析报告（可选）")).toHaveCount(0);

  await sourceSelect.selectOption("oral_file");
  await propDlg.getByLabel("老板日常口播文件").setInputFiles({
    name: "老板口播.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("各位朋友，先看免责条款，再看价格。", "utf-8"),
  });
  await propDlg.getByRole("button", { name: "上传并解析口播" }).click();
  await expect(propDlg.getByLabel("规则说明")).toHaveValue("口播语感规律：老板口播");
  await propDlg.getByRole("button", { name: "保存候选建议" }).click();
  await expect.poll(() => postedCandidate?.source).toBe("oral_file");
  expect(postedCandidate?.oral_filename).toBe("老板口播.txt");
});

test("私信心跳方案A+B：左侧未读红点角标、右上角私信铃铛提醒与页面心跳控制", async ({ page }) => {
  await page.route("**/api/auth/me", (route) =>
    route.fulfill({
      json: {
        id: "admin-1",
        name: "管理员",
        role: "admin",
        features: ["ops-accounts", "ops-interactions", "writers"],
      },
    }),
  );
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) =>
    route.fulfill({
      json: {
        unread_count: 1,
        items: [
          {
            id: "dm-unread:acc-xhs-1:sess-1:12-11:4",
            category: "dm",
            level: "info",
            title: "新私信（4 条未读）：猫猫小力士",
            message: "小红书 · 小刺猬先生：请问怎么咨询报名",
            created_at: "2026-12-11T23:50:00+08:00",
            page: "ops-interactions",
            target_id: "acc-xhs-1",
            read: false,
          },
        ],
        pending_publish: { count: 0, need_media: 0, need_publish: 0 },
        unread_dm: { count: 4, sessions: 1, updated_at: "2026-12-11T23:50:00+08:00" },
      },
    }),
  );
  await page.route("**/api/notifications/read", (route) => route.fulfill({ json: { ok: true } }));
  await page.route("**/api/ops/accounts", (route) =>
    route.fulfill({
      json: [
        {
          id: "acc-xhs-1",
          platform: "XiaoHongShu",
          platform_name: "小红书",
          nickname: "小刺猬先生",
          vendor_uid: "xhs_1",
          availability_status: "ready",
          can_operate_node: true,
          account_status: "active",
        },
      ],
    }),
  );
  await page.route("**/api/ops/comments/summary", (route) => route.fulfill({ json: { todayNew: 0, unreplied: 0 } }));
  await page.route(/\/api\/ops\/comments(?:\?|$)/, (route) =>
    route.fulfill({ json: { list: [], total: 0, allow_interaction_write: true, fetched_at: "2026-12-11 23:51:00" } }),
  );
  await page.route(/\/api\/ops\/messages\/sessions(?:\?|$)/, (route) =>
    route.fulfill({
      json: {
        allow_interaction_write: true,
        fetched_at: "2026-12-11 23:51:00",
        total: 1,
        list: [
          {
            sessionId: "sess-1",
            peerNickname: "猫猫小力士",
            lastMessage: "请问怎么咨询报名",
            unreadCount: 4,
            lastTime: "2026-12-11",
            account_id: "acc-xhs-1",
            account_nickname: "小刺猬先生",
            platform: "XiaoHongShu",
            platform_name: "小红书",
          },
        ],
      },
    }),
  );

  await page.goto("/#writers");
  // Left nav red badge on 评论与私信 shows 4
  const dmBadge = page.getByTestId("unread-dm-badge");
  await expect(dmBadge).toBeVisible();
  await expect(dmBadge).toHaveText("4");

  // Top-right bell lists 私信 notification and navigates directly to ops-interactions
  await page.getByRole("button", { name: "消息通知" }).click();
  const bellDlg = page.getByRole("dialog", { name: "系统消息通知中心" });
  await expect(bellDlg).toContainText("私信");
  await expect(bellDlg).toContainText("新私信（4 条未读）：猫猫小力士");
  await bellDlg.getByText("新私信（4 条未读）：猫猫小力士").click();

  await expect(page.getByRole("heading", { name: "评论与私信", exact: true })).toBeVisible();
  const hbSelect = page.getByLabel("私信心跳频率");
  await expect(hbSelect).toHaveValue("30");
  await expect(page.getByText("心跳中 · 30s")).toBeVisible();
  await hbSelect.selectOption("0");
  await expect(page.getByText("心跳已关闭")).toBeVisible();
});
