import { expect, test } from "@playwright/test";

test("P0 补强全链路：审稿五关硬检与易错词表 + 适配改写 7 套风格包混搭矩阵 + 口播五分法分流", async ({ page }) => {
  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: { id: "leader-1", name: "张伟", role: "leader", features: ["drafts", "materials", "writers", "assets"] },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 0, need_media: 0, need_publish: 0 } },
  }));
  await page.route("**/api/skills", (route) => route.fulfill({
    json: [
      { id: "original-video-writer", name: "原创口播", kind: "content" },
      { id: "viral-rewrite-writer", name: "复刻口播", kind: "content" },
      { id: "gzh-writer", name: "公众号", kind: "content" },
      { id: "tietu-writer", name: "图文贴", kind: "content" },
      { id: "moments-writer", name: "朋友圈", kind: "content" },
    ],
  }));
  await page.route("**/api/knowledge", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/records/leads", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/drafts/sensitive-words/refresh*", (route) => route.fulfill({ json: { refreshed: false } }));

  await page.route("**/api/writing/skills-meta", (route) => route.fulfill({
    json: {
      koubo_skill: {
        id: "gameworld-science-koubo",
        installed: true,
        default_world_name: "守夜镇",
        routes: [
          { id: "auto", name: "智能自动分流（推荐）", short_label: "自动分流", audience_question: "", skeleton: "", uses_worldview: false, description: "按选题自动识别分型" },
          { id: "A", name: "A 解释型 · 游戏世界观三层通关", short_label: "A 解释型", audience_question: "", skeleton: "", uses_worldview: true, description: "适合概念原理" },
          { id: "C", name: "C 体况型 · 一份材料走到底（五档核保齐全）", short_label: "C 体况型", audience_question: "", skeleton: "", uses_worldview: false, description: "体况核保五档结论" },
        ],
      },
      style_pack_skill: {
        id: "writing-agent-pro",
        installed: true,
        packs: [
          { id: "行动清单教练型", name: "行动清单教练型", fit: "从业方法、销售动作", tagline: "结论先行，拆成动作", opening: "说白了", rhetoric: "数字清单", taboo: "长段散文", crystal_count: 3 },
          { id: "家庭保险测评型", name: "家庭保险测评型", fit: "产品测评、理赔案例", tagline: "翻译成家庭能不能用", opening: "数字/案例", rhetoric: "条款转译", taboo: "承诺理赔", crystal_count: 3 },
          { id: "长期主义书信型", name: "长期主义书信型", fit: "个人品牌、真诚表达", tagline: "像写信一样讲长期", opening: "见信感", rhetoric: "自省金句", taboo: "硬销售", crystal_count: 3 },
        ],
        mix_matrix: {
          "行动清单教练型": { "行动清单教练型": "self", "家庭保险测评型": "caution", "长期主义书信型": "forbidden" },
          "家庭保险测评型": { "行动清单教练型": "caution", "家庭保险测评型": "self", "长期主义书信型": "caution" },
          "长期主义书信型": { "行动清单教练型": "forbidden", "家庭保险测评型": "caution", "长期主义书信型": "self" },
        },
      },
    },
  }));
  await page.route("**/api/writing/classify-route", (route) => route.fulfill({
    json: { route: "C", name: "C 体况型 · 一份材料走到底（五档核保齐全）", short_label: "C 体况型", uses_worldview: false, reason: "识别到结节与投保资格信号" },
  }));

  await page.route("**/api/writers*", (route) => route.fulfill({
    json: [
      { id: "w-1", name: "张伟专属写手", status: "active", kind: "content", version: 1, is_default: true, is_system: false },
    ],
  }));
  await page.route("**/api/default-writers*", (route) => route.fulfill({
    json: [
      { id: "default:gzh-writer", name: "公众号默认写手", skill: "gzh-writer", kind: "content", version: 1, is_system: true },
    ],
  }));

  await page.route("**/api/drafts", (route) => route.fulfill({
    json: [
      {
        id: "draft-p0-1",
        title: "甲状腺结节3级能买重疾险吗",
        body: "很多人以为结节就拒保；其实核保分五档，定额给付型重疾险按条款约定触发。",
        cover: "结节投保指南",
        publish_copy: "讲清结节投保五档结论",
        skill: "original-video-writer",
        version: 1,
        status: "pending",
        history: [],
        writing_strategy: { koubo: { route: "C", name: "C 体况型 · 一份材料走到底" } },
        checks: [
          { id: "body_present", name: "正文已填写", passed: true, blocking: true },
          {
            id: "koubo_oral_hygiene",
            name: "口播标点与用字复审",
            passed: false,
            blocking: false,
            hit_count: 2,
            issues: [
              { type: "口播标点", matched: "分号（共 1 处）", excerpt: "…结节就拒保；其实核保…", suggestion: "口播正文分号须清零，请改为句号或逗号。" },
              { type: "口播禁字", matched: "正文含「核」字（共 1 处：核保）", excerpt: "…其实核保分五档…", suggestion: "将「核保」改为「看身体状况/能不能过」。" },
            ],
            cleaned_fields: { body: "很多人以为结节就拒保。其实核保分五档，定额给付型重疾险按条款约定触发。" },
          },
          {
            id: "anti_ai_style",
            name: "去 AI 味表达检查",
            passed: true,
            blocking: false,
            density_stats: { flip_count: 1, step_word_count: 1, elevate_count: 0 },
          },
          { id: "overlap", name: "来源重合检查", passed: true, blocking: false, state: "not_applicable" },
        ],
        delivery_pack: {
          detected_route: { route: "C", name: "C 体况型 · 一份材料走到底（五档核保齐全）", short_label: "C 体况型", reason: "识别到结节信号" },
          verify_items: [{ kind: "数据口径", excerpt: "甲状腺结节3级", tip: "核对最新条款分级口径" }],
          pronunciation_glossary: [
            { term: "给付", reading: "jǐ fù", tip: "「给」读第三声 jǐ，不读 gěi" },
            { term: "结节", reading: "jié jié", tip: "两个第二声，口播清晰咬字" },
          ],
        },
      },
    ],
  }));

  let rewritePayload: any = null;
  await page.route("**/api/drafts/draft-p0-1/rewrite/context", (route) => {
    rewritePayload = route.request().postDataJSON();
    return route.fulfill({
      json: {
        writer_snapshot: { name: "张伟专属写手" },
        sources: [],
        comments: [],
        prompt: "已注入家庭保险测评型与长期主义书信型配方",
      },
    });
  });

  // 1. Draft Review page shows 5-gate check, density telemetry, and Delivery Pack
  await page.goto("/#drafts");
  await expect(page.getByText("口播标点与用字复审")).toBeVisible();
  await expect(page.getByRole("button", { name: "AI 修改建议", exact: true })).toBeVisible();
  await expect(page.getByText("一键清理正文分号")).toBeVisible();
  await expect(page.getByText(/密度监测：翻转句式 1\/3 · 台阶词 1\/2 · 升维词 0\/1/)).toBeVisible();
  await expect(page.getByText("录制与交付辅助清单（五关复审）")).toBeVisible();
  await expect(page.getByText("给付", { exact: true })).toBeVisible();
  await expect(page.getByText(/jǐ fù/)).toBeVisible();

  // 2. Open 适配改写 -> switch to 公众号 -> verify 7 style packs & forbidden mix matrix disabling
  await page.getByRole("button", { name: "适配改写" }).click();
  await page.getByLabel("改编文体").selectOption("gzh-writer");
  await expect(page.getByText("匿名风格包与主辅混搭（writing-agent-pro · 7 套保险/理财风格）")).toBeVisible();

  await page.getByLabel("主风格包").selectOption("行动清单教练型");
  const forbiddenOpt = page.getByLabel("辅助风格包").locator('option[value="长期主义书信型"]');
  await expect(forbiddenOpt).toBeDisabled();

  await page.getByLabel("主风格包").selectOption("家庭保险测评型");
  await page.getByLabel("辅助风格包").selectOption("长期主义书信型");
  await page.getByRole("button", { name: "预览改编上下文" }).click();
  await expect.poll(() => rewritePayload?.primary_style).toBe("家庭保险测评型");
  await expect.poll(() => rewritePayload?.secondary_style).toBe("长期主义书信型");
});
