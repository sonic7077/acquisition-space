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
  await page.route("**/api/writers/reference**", (route) =>
    route.fulfill({ json: { questions, question_guides: questionGuides, templates: [], rule_kinds: {} } }),
  );
  await page.route("**/api/writers/question-guides", async (route) => {
    const body = route.request().postDataJSON() || {};
    const ind = String(body.industry || "").trim();
    const guides = Array.from({ length: 12 }, (_, idx) => ({
      tip: `【${ind}】第 ${idx + 1} 问行业填写说明`,
      example: idx === 10 ? "600" : `【${ind}】第 ${idx + 1} 问专属参考示例`,
      placeholder: idx === 10 ? "600" : `例如：【${ind}】第 ${idx + 1} 问专属参考示例`,
    }));
    await route.fulfill({ json: { industry: ind, matched_label: ind, source: `curated:${ind}`, guides } });
  });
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

  // 2. Questionnaire: Q3 omits 免费资料; hovering Q1 hint icon displays tip + copyable example; ? icon aligns with question text
  await page.getByText(/老板内容完善/).click();
  await expect(page.getByText("3. 你卖什么？主产品、价位区间")).toBeVisible();
  await expect(page.getByText(/免费资料想给什么/)).toHaveCount(0);

  const q1Head = page.locator(".writer-q-head").first();
  const q1LabelBox = await q1Head.locator("label").boundingBox();
  const q1TriggerBtn = page.getByRole("button", { name: "第1问填写提示与示例" });
  const q1TriggerBox = await q1TriggerBtn.boundingBox();
  expect(q1LabelBox).not.toBeNull();
  expect(q1TriggerBox).not.toBeNull();
  expect(q1TriggerBox!.width).toBeLessThanOrEqual(20);
  expect(q1TriggerBox!.height).toBeLessThanOrEqual(20);
  expect(Math.abs(q1TriggerBox!.width - q1TriggerBox!.height)).toBeLessThanOrEqual(1);
  const labelCenterY = q1LabelBox!.y + q1LabelBox!.height / 2;
  const triggerCenterY = q1TriggerBox!.y + q1TriggerBox!.height / 2;
  expect(Math.abs(labelCenterY - triggerCenterY)).toBeLessThanOrEqual(2.5);

  await q1TriggerBtn.hover();
  const tip = page.getByRole("tooltip");
  await expect(tip).toContainText("第 1 问填写说明");
  await expect(tip).toContainText("第 1 问参考示例内容");
  await expect(tip.getByRole("button", { name: "复制示例" })).toBeVisible();

  // 2b. Confirming 所属行业 = 宠物 updates all 12 hints & textarea placeholders while preserving typed answers
  await page.getByLabel("第1问", { exact: true }).fill("本人已填写的真实宠物经历");
  await page.getByLabel("所属行业", { exact: true }).fill("宠物");
  await page.getByRole("button", { name: "确认", exact: true }).click();
  await expect(page.getByText("已按「宠物」对齐提示")).toBeVisible();
  await expect(page.getByLabel("第1问", { exact: true })).toHaveValue("本人已填写的真实宠物经历");
  await expect(page.getByLabel("第2问", { exact: true })).toHaveAttribute("placeholder", /【宠物】第 2 问专属参考示例/);
  await q1TriggerBtn.hover();
  await expect(page.getByRole("tooltip")).toContainText("填写说明 · 宠物");
  await expect(page.getByRole("tooltip")).toContainText("【宠物】第 1 问专属参考示例");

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

test("客户线索自定义评价体系：行业模板加载、预览重算对比、保存重算与灰区 AI 语义复判", async ({ page }) => {
  let savedRubricPayload: any = null;
  let reanalyzeCalled = false;
  let aiReviewCalled = false;

  const presetInsurance = {
    preset_id: "insurance",
    name: "保险规划与核保评价体系",
    industry: "保险咨询",
    min_effective_score: 2,
    enable_base_rules: true,
    grade_thresholds: { S: 5, A: 3, B: 2 },
    exclude_keywords: ["@豆包", "招聘"],
    custom_rules: [
      {
        id: "ins-underwriting",
        name: "带病核保 / 高意向投保",
        grade: "S",
        score: 5,
        intent: "问方案",
        content_type: "需求",
        effective: true,
        keywords: ["结节", "慢性病"],
        combo_keywords: ["能买", "投保"],
        description: "带病核保高意向客户",
      },
    ],
    ai_review_criteria: "结合老板说明书识别真实投保需求",
  };

  await page.route("**/api/auth/me", (route) =>
    route.fulfill({
      json: {
        id: "admin-1",
        name: "管理员",
        role: "admin",
        features: ["leads", "writers", "knowledge", "drafts"],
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
  await page.route("**/api/records/authors", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/records/materials", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/records/leads", (route) =>
    route.fulfill({
      json: [
        {
          id: "lead-s-1",
          title: "高意向核保",
          body: "乳腺结节+慢性病能买哪种",
          content_type: "需求",
          intent: "问方案",
          lead_grade: "S",
          lead_score: 5,
          effective_demand: true,
          matched_rule: "带病核保 / 高意向投保",
          analysis_basis: "命中自定义规则「带病核保 / 高意向投保」",
          needs_ai_review: false,
          ai_reviewed: false,
          status: "new",
          contactable: false,
        },
        {
          id: "lead-gray-2",
          title: "灰区长评论",
          body: "我以为是那种大学生刚毕业工作几年给自己规划养老生活呢，结果姐都47了？？？",
          content_type: "追问",
          intent: "问方案",
          lead_grade: "A",
          lead_score: 3,
          effective_demand: true,
          matched_rule: "内置基础规则",
          analysis_basis: "命中提问、指导或咨询表达",
          needs_ai_review: true,
          ai_reviewed: false,
          status: "new",
          contactable: false,
        },
      ],
    }),
  );
  await page.route("**/api/leads/evaluation-rules", async (route) => {
    if (route.request().method() === "PUT") {
      savedRubricPayload = route.request().postDataJSON();
      return route.fulfill({ json: { rubric: savedRubricPayload } });
    }
    return route.fulfill({
      json: {
        rubric: savedRubricPayload || {
          preset_id: "default",
          name: "系统默认评价体系",
          industry: "保险咨询",
          min_effective_score: 2,
          enable_base_rules: true,
          grade_thresholds: { S: 5, A: 3, B: 2 },
          exclude_keywords: [],
          custom_rules: [],
          ai_review_criteria: "结合老板说明书复判灰区评论",
        },
        presets: [presetInsurance],
        stats: { total: 2, effective: 2, gray_zone_count: 1, ai_reviewed_count: 0, grades: { S: 1, A: 1, B: 0, C: 0 } },
        owner_manual_title: "张伟·老板说明书",
      },
    });
  });
  await page.route("**/api/leads/evaluation-rules/preview", (route) =>
    route.fulfill({
      json: {
        total: 2,
        before_effective: 2,
        after_effective: 1,
        before_grades: { S: 1, A: 1, B: 0, C: 0 },
        after_grades: { S: 1, A: 0, B: 0, C: 1 },
        changed_total: 1,
        changed_samples: [
          {
            id: "lead-gray-2",
            body: "结果姐都47了？？？",
            before: { grade: "A", score: 3, intent: "问方案", effective: true },
            after: { grade: "C", score: 0, intent: "无关", effective: false, matched_rule: "黑名单排除" },
          },
        ],
      },
    }),
  );
  await page.route("**/api/comments/analyze", (route) => {
    reanalyzeCalled = true;
    return route.fulfill({ json: { analyzed: 2 } });
  });
  await page.route("**/api/leads/ai-review", (route) => {
    aiReviewCalled = true;
    return route.fulfill({
      json: {
        reviewed: 1,
        total_candidates: 1,
        owner_manual_used: "张伟·老板说明书",
        results: [
          {
            id: "lead-gray-2",
            body: "我以为是那种大学生刚毕业...结果姐都47了？？？",
            lead_grade: "C",
            lead_score: 0,
            content_type: "共鸣",
            intent: "无关",
            effective_demand: false,
            reason: "属于感叹调侃，无真实咨询意图",
            suggested_action: "",
          },
        ],
      },
    });
  });

  await page.goto("/#leads");
  await expect(page.getByText("S级 · 5分")).toBeVisible();
  await expect(page.getByRole("button", { name: /^灰区待复判/ })).toBeVisible();

  // 1. Open evaluation rubric modal -> load insurance preset -> preview diff -> save & reanalyze
  await page.getByRole("button", { name: "评价体系配置" }).click();
  const evalDlg = page.getByRole("dialog", { name: "客户线索自定义评价体系" });
  await evalDlg.getByRole("button", { name: "保险规划与核保评价体系" }).click();
  await expect(evalDlg.getByLabel("评价体系名称")).toHaveValue("保险规划与核保评价体系");
  await evalDlg.getByRole("button", { name: "预览重算效果" }).click();
  await expect(evalDlg).toContainText("将变更 1 条");
  await evalDlg.getByRole("button", { name: "保存并重算全部线索" }).click();
  await expect.poll(() => Boolean(savedRubricPayload && reanalyzeCalled)).toBe(true);
  expect(savedRubricPayload.name).toBe("保险规划与核保评价体系");

  // 2. Open AI semantic review modal -> run batch review grounded in Boss Manual
  await page.getByRole("button", { name: /AI 语义复判/ }).click();
  const aiDlg = page.getByRole("dialog", { name: /AI 语义复判/ });
  await expect(aiDlg).toContainText("张伟·老板说明书");
  await aiDlg.getByRole("button", { name: "开始 AI 语义复判" }).click();
  await expect.poll(() => aiReviewCalled).toBe(true);
  await expect(aiDlg).toContainText("属于感叹调侃，无真实咨询意图");
});
