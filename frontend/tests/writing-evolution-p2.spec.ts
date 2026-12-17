import { expect, test } from "@playwright/test";

test("第二期（P1+P2）全链路：满 5 篇偏好蒸馏、38 主题晶体补蒸馏、16 维文风 DNA 6 维雷达图与配音多音字纠音", async ({ page }) => {
  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: { id: "leader-1", name: "张伟", role: "leader", features: ["writers", "drafts", "assets", "materials"] },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 1, need_media: 1, need_publish: 0 } },
  }));
  await page.route("**/api/writers*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/default-writers*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/leads/evaluation-rules", (route) => route.fulfill({ json: { rubric: null, stats: null } }));
  await page.route("**/api/records/rules", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/knowledge", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/ips", (route) => route.fulfill({ json: [] }));

  let prefDistilled = false;
  await page.route("**/api/writing/preferences/status", (route) => route.fulfill({
    json: {
      threshold: 5,
      total_final_drafts: 5,
      ready_styles: prefDistilled ? [] : ["家庭保险测评型"],
      styles: [
        {
          style_key: "家庭保险测评型",
          undistilled_count: prefDistilled ? 0 : 5,
          distilled_count: prefDistilled ? 5 : 0,
          total_count: 5,
          ready: !prefDistilled,
          has_preference: prefDistilled,
        },
      ],
      preferences: prefDistilled
        ? [{
            id: "pref-1",
            style_key: "家庭保险测评型",
            distilled_count: 5,
            last_batch_id: "batch-20261217-家庭保险测评型",
            stable_preferences: ["平均句长 16 字，利落短句节奏"],
            kept_expressions: ["先用数字锚定结论"],
            removed_or_softened: ["删去空泛营销套词"],
            forbidden_or_caution: ["不承诺必赔"],
          }]
        : [],
      batches: prefDistilled
        ? [{ id: "b1", batch_code: "batch-20261217-家庭保险测评型", style_key: "家庭保险测评型", draft_count: 5 }]
        : [],
    },
  }));
  await page.route("**/api/writing/preferences/distill", (route) => {
    prefDistilled = true;
    return route.fulfill({ json: { batch: { draft_count: 5 }, preference: { style_key: "家庭保险测评型" } } });
  });

  const crystals: any[] = [];
  await page.route("**/api/writing/corpus/index", (route) => route.fulfill({
    json: {
      summary: {
        total_articles: 12170,
        topic_rule_count: 38,
        by_style_pack: { "家庭保险测评型": { total: 2490, classified: 2274, rate_pct: 91.3 } },
      },
      system_corpus_ready: true,
      user_uploads_by_pack: {},
      user_crystals: crystals,
      user_crystal_total: crystals.length,
    },
  }));
  await page.route("**/api/writing/crystals/distill", (route) => {
    const item = {
      id: "cr-1",
      style_pack: "家庭保险测评型",
      title: "004_医疗险-数字锚点",
      structure_type: "数字锚点 → 分点拆解 → 边界收束",
      templates: ["【开场骨架】先抛围绕「[核心限制]」的数字反差"],
    };
    crystals.push(item);
    return route.fulfill({ json: { distilled: 1, items: [item] } });
  });

  const customPacks: any[] = [];
  await page.route("**/api/writing/style-packs/custom", (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      const saved = { id: "cp-1", record_id: "cp-1", ...body, is_custom: true };
      customPacks.push(saved);
      return route.fulfill({ json: saved });
    }
    return route.fulfill({ json: { items: customPacks } });
  });
  await page.route("**/api/writing/style-dna/analyze", (route) => route.fulfill({
    json: {
      suggested_name: "冷静保单审计型",
      summary: "以客观中立为主导，短句利落，重事实与核对动作。",
      keywords: ["客观中立", "短句利落", "数据具象"],
      radar_scores: { 真实性: 9, 权力姿态: 6, 情感浓度: 4, 逻辑严密: 8, 具体细节: 9, 行动导向: 8 },
      sentence_stats: { avg_sentence_len: 16.5, short_pct: 68, medium_pct: 25, long_pct: 7 },
      dimensions: [{ group: "哲学与实在观", detail: "偏经验事实驱动" }],
      suggested_recipe: {
        tagline: "冷静保单审计风格",
        opening: "数字判断开场",
        rhetoric: "条款大白话转译",
        taboo: "禁用绝对化承诺",
        recipe_markdown: "# 冷静保单审计型\n冷静拆解保单责任与限制。",
      },
    },
  }));

  // 1. 规则管理 -> 文风进化中心（Tab 1 满 5 篇蒸馏）
  await page.goto("/#writers");
  await expect(page.getByText("文风进化与风格资产中心（第二期 · 账号隔离）")).toBeVisible();
  await expect(page.getByText("已满 5 篇", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "一键蒸馏个人偏好" }).click();
  await expect(page.getByText("平均句长 16 字，利落短句节奏")).toBeVisible();

  // 2. Tab 2: 38 主题语料索引与按需晶体补蒸馏
  await page.getByRole("tab", { name: /38 主题语料与晶体补蒸馏/ }).click();
  await expect(page.getByText(/覆盖 12170 篇保险\/理财语料/)).toBeVisible();
  await page.getByLabel("补蒸馏主题关键词").fill("高端医疗险");
  await page.getByRole("button", { name: "按主题补蒸馏写法晶体" }).click();
  await expect(page.getByText("004_医疗险-数字锚点")).toBeVisible();

  // 3. Tab 3: 16 维文风 DNA 与 6 维雷达图 + 保存个人专属风格包
  await page.getByRole("tab", { name: /16 维文风 DNA 与专属风格包/ }).click();
  await page.getByLabel("文风 DNA 样稿正文").fill("买保险别先问哪款最好，先看免赔额、外购药目录和续保条件。以30万保额为例，化疗放疗按30%就是9万。");
  await page.getByRole("button", { name: /解析 16 维文风 DNA 与 6 维雷达图/ }).click();
  await expect(page.getByRole("img", { name: "六维文风 DNA 雷达图" })).toBeVisible();
  await page.getByRole("button", { name: "保存为我的专属风格包" }).click();
  await expect(page.getByText("冷静保单审计型", { exact: true })).toBeVisible();

  // 4. 待发布任务 -> 根据文案生成视频 -> 配音多音字自动纠音提示
  await page.route("**/api/assets", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/assets/pending-content", (route) => route.fulfill({
    json: [{
      id: "draft-v-1",
      title: "结节与给付型重疾险",
      body: "定额给付型重疾险针对甲状腺结节怎么赔。",
      skill: "original-video-writer",
      version: 1,
      approved_version: 1,
      approved_at: "2026-12-17T01:00:00Z",
      status: "approved",
      read_only: false,
      media_status: null,
      has_video: false,
      jobs: [],
      children: [{
        id: "draft-v-child",
        title: "结节与给付型重疾险-短视频",
        body: "定额给付型重疾险针对甲状腺结节怎么赔。",
        skill: "original-video-writer",
        version: 1,
        approved_version: 1,
        status: "approved",
        publish_derivative: true,
        parent_draft_id: "draft-v-1",
        parent_version: 1,
        read_only: false,
        media_status: null,
      }],
    }],
  }));
  await page.route("**/api/assets/pixel/config", (route) => route.fulfill({
    json: {
      enabled: true,
      clone_available: false,
      minimax_available: true,
      schemes: [{ id: "pixel", name: "像素风讲解", aspect: "9:16", variants: [{ id: "arcade", name: "街机闯关", description: "" }] }],
    },
  }));
  await page.route("**/api/assets/pixel?*", (route) => route.fulfill({
    json: {
      job: null,
      pronunciation_calibration: {
        enabled: true,
        hit_count: 2,
        glossary: [
          { term: "给付", reading: "jǐ fù", tip: "「给」读第三声 jǐ，不读 gěi" },
          { term: "结节", reading: "jié jié", tip: "两个第二声，防吞字" },
        ],
      },
    },
  }));

  await page.goto("/#assets");
  await page.getByRole("button", { name: "展开" }).first().click();
  await page.getByRole("button", { name: "选择上传" }).first().click();
  await page.getByRole("radio", { name: "根据文案生成" }).check();
  await expect(page.getByText(/配音多音字自动纠音已启用（命中 2 处：给付 jǐ fù、结节 jié jié）/)).toBeVisible();
});
