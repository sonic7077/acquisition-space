import { expect, test } from "@playwright/test";

test("方案 A：个人配置支持多微信公众号卡片管理、关联小程序、切换默认与删除", async ({ page }) => {
  const items: any[] = [
    {
      id: "oa-1",
      is_default: true,
      enabled: true,
      nickname: "森系奶爸",
      app_id: "wx33e826cd8b5fec83",
      app_secret_configured: true,
      configured: true,
      author: "张伟",
      enable_freepublish: false,
      need_open_comment: true,
      miniprograms: [{ app_id: "wx1111222233334444", nickname: "家庭保单测算", default_path: "pages/index/index" }],
      account_id: "acc-oa-1",
      account_nickname: "森系奶爸",
      login_status: "API已连通",
      is_verified: true,
    },
  ];
  const resp = () => ({
    items,
    default_id: items.find((x) => x.is_default)?.id || items[0]?.id || null,
    total_count: items.length,
    enabled_count: items.filter((x) => x.enabled).length,
    configured: items.some((x) => x.configured),
  });

  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: { id: "u-leader", name: "张伟", role: "leader", features: ["assets", "drafts", "ops-tasks"] },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 0, need_media: 0, need_publish: 0 } },
  }));
  await page.route("**/api/my/wechat-settings", (route) => route.fulfill({ json: resp() }));
  await page.route("**/api/my/wechat-settings/items", async (route) => {
    if (route.request().method() === "POST") {
      const b = route.request().postDataJSON();
      items.push({
        id: "oa-2",
        is_default: Boolean(b.is_default),
        enabled: true,
        nickname: b.nickname,
        app_id: b.app_id,
        app_secret_configured: Boolean(b.app_secret),
        configured: Boolean(b.app_id && b.app_secret),
        author: b.author || "",
        enable_freepublish: Boolean(b.enable_freepublish),
        need_open_comment: Boolean(b.need_open_comment),
        miniprograms: b.miniprograms || [],
        account_id: "acc-oa-2",
        account_nickname: b.nickname,
        login_status: "已配置待测",
        is_verified: false,
      });
      await route.fulfill({ json: resp() });
      return;
    }
    await route.continue();
  });
  await page.route("**/api/my/wechat-settings/items/oa-2/default", async (route) => {
    for (const it of items) it.is_default = it.id === "oa-2";
    await route.fulfill({ json: resp() });
  });
  await page.route("**/api/my/wechat-settings/items/oa-2", async (route) => {
    if (route.request().method() === "DELETE") {
      const idx = items.findIndex((x) => x.id === "oa-2");
      if (idx >= 0) items.splice(idx, 1);
      if (items[0]) items[0].is_default = true;
      await route.fulfill({ json: resp() });
      return;
    }
    await route.continue();
  });

  await page.goto("/#my-settings");
  await expect(page.getByText("森系奶爸", { exact: true })).toBeVisible();
  await expect(page.getByText("已启用 1 / 共 1 个")).toBeVisible();

  // Add second Official Account with a linked MiniProgram
  await page.getByRole("button", { name: /新增公众号/ }).click();
  const modal = page.locator(".modal").last();
  await modal.getByLabel("公众号名称（必填）").fill("家庭保障严选");
  await modal.getByRole("textbox", { name: "公众号 AppID" }).fill("wx9988776655443322");
  await modal.getByRole("textbox", { name: /公众号 AppSecret/ }).fill("secret_second_oa");
  await modal.getByRole("button", { name: /添加小程序/ }).click();
  await modal.getByPlaceholder("小程序 AppID（wx...）").fill("wx5555666677778888");
  await modal.getByPlaceholder("小程序名称").fill("理赔小助手");
  await modal.getByRole("button", { name: /保存/ }).click();

  await expect(page.getByText("家庭保障严选", { exact: true })).toBeVisible();
  await expect(page.getByText("已启用 2 / 共 2 个")).toBeVisible();
  await expect(page.getByText("关联小程序：1 个")).toHaveCount(2);

  // Set second OA as default
  const secondCard = page.locator(".wx-multi-card", { hasText: "家庭保障严选" });
  await secondCard.getByRole("button", { name: "设为默认" }).click();
  await expect(secondCard.getByText("默认", { exact: true })).toBeVisible();

  // 2-step delete second OA
  await secondCard.getByRole("button", { name: "删除" }).click();
  await secondCard.getByRole("button", { name: "确认删除" }).click();
  await expect(page.getByText("家庭保障严选", { exact: true })).toHaveCount(0);
  await expect(page.getByText("已启用 1 / 共 1 个")).toBeVisible();
});

test("文风进化全链路：默认写手采纳偏好/绑定专属风格包/回滚 + 口播模式叠加 16 维专属风格包", async ({ page }) => {
  const overlays: Record<string, any> = {
    "original-video-writer": {
      skill: "original-video-writer",
      writer_name: "短视频写手",
      version: 0,
      adopted_style_keys: [],
      default_style_pack: "",
      can_rollback: false,
      history_count: 0,
      stable_preferences: [],
      kept_expressions: [],
      removed_or_softened: [],
      forbidden_or_caution: [],
    },
    "gzh-writer": {
      skill: "gzh-writer",
      writer_name: "公众号写手",
      version: 0,
      adopted_style_keys: [],
      default_style_pack: "",
      can_rollback: false,
      history_count: 0,
      stable_preferences: [],
      kept_expressions: [],
      removed_or_softened: [],
      forbidden_or_caution: [],
    },
  };

  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: { id: "leader-evo", name: "张伟", role: "leader", features: ["writers", "drafts", "assets", "materials"] },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 0, need_media: 0, need_publish: 0 } },
  }));
  await page.route("**/api/writers*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/default-writers*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/leads/evaluation-rules", (route) => route.fulfill({ json: { rubric: null, stats: null } }));
  await page.route("**/api/records/rules", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/knowledge", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/ips", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/records/leads", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/drafts/sensitive-words/refresh*", (route) => route.fulfill({ json: { refreshed: false } }));
  await page.route("**/api/skills", (route) => route.fulfill({
    json: [
      { id: "original-video-writer", name: "短视频写手", kind: "content" },
      { id: "gzh-writer", name: "公众号写手", kind: "content" },
    ],
  }));
  await page.route("**/api/writing/preferences/status", (route) => route.fulfill({
    json: {
      threshold: 5,
      total_final_drafts: 5,
      ready_styles: [],
      styles: [],
      preferences: [{
        id: "pref-oral",
        style_key: "短视频口播通用",
        distilled_count: 5,
        last_batch_id: "batch-1",
        stable_preferences: ["开场先给具体数字场景"],
        kept_expressions: ["先别急着付"],
        removed_or_softened: ["删掉套话"],
        forbidden_or_caution: ["不保证必赔"],
      }],
      batches: [],
    },
  }));
  await page.route("**/api/writing/corpus/index", (route) => route.fulfill({
    json: { summary: { total_articles: 12170, topic_rule_count: 38, by_style_pack: {} }, system_corpus_ready: true, user_uploads_by_pack: {}, user_crystals: [], user_crystal_total: 0 },
  }));
  await page.route("**/api/writing/style-packs/custom", (route) => route.fulfill({
    json: {
      items: [{
        id: "cp-dna-1",
        name: "冷静保单审计型",
        domain: "保险",
        tagline: "客观冷静审计条款",
        opening: "直接给数字",
        rhetoric: "条款拆解",
        taboo: "禁夸张",
        is_custom: true,
        radar_scores: { 真实性: 9, 权力姿态: 6, 情感浓度: 4, 逻辑严密: 9, 具体细节: 9, 行动导向: 8 },
      }],
    },
  }));
  await page.route("**/api/writing/writer-overlays", (route) => route.fulfill({
    json: {
      items: Object.values(overlays),
      available_packs: [
        { id: "家庭保险测评型", name: "家庭保险测评型", is_custom: false },
        { id: "cp-dna-1", name: "冷静保单审计型", is_custom: true },
      ],
    },
  }));
  await page.route("**/api/writing/writer-overlays/*/adopt", (route) => {
    const skill = route.request().url().split("/writer-overlays/")[1].split("/")[0];
    const cur = overlays[skill];
    cur.version += 1;
    cur.can_rollback = cur.version > 0;
    cur.adopted_style_keys = ["短视频口播通用"];
    cur.stable_preferences = ["开场先给具体数字场景"];
    return route.fulfill({ json: cur });
  });
  await page.route("**/api/writing/writer-overlays/*", (route) => {
    if (route.request().method() === "PUT") {
      const skill = route.request().url().split("/writer-overlays/")[1];
      const body = route.request().postDataJSON();
      const cur = overlays[skill];
      cur.version += 1;
      cur.can_rollback = true;
      cur.default_style_pack = body.default_style_pack || "";
      return route.fulfill({ json: cur });
    }
    return route.continue();
  });
  await page.route("**/api/writing/writer-overlays/*/rollback", (route) => {
    const skill = route.request().url().split("/writer-overlays/")[1].split("/")[0];
    const cur = overlays[skill];
    cur.version = Math.max(0, cur.version - 1);
    cur.default_style_pack = "";
    cur.can_rollback = cur.version > 1;
    return route.fulfill({ json: cur });
  });
  await page.route("**/api/writing/skills-meta", (route) => route.fulfill({
    json: {
      koubo_skill: {
        id: "gameworld-science-koubo",
        installed: true,
        default_world_name: "守夜镇",
        routes: [
          { id: "auto", name: "智能自动分流（推荐）", short_label: "自动分流", audience_question: "", skeleton: "", uses_worldview: false, description: "自动识别" },
          { id: "B", name: "B 对比型 · 同台对照", short_label: "B 对比型", audience_question: "", skeleton: "", uses_worldview: false, description: "产品对照" },
        ],
      },
      style_pack_skill: {
        id: "writing-agent-pro",
        installed: true,
        packs: [
          { id: "家庭保险测评型", name: "家庭保险测评型", fit: "测评", tagline: "家庭能用", opening: "数字", rhetoric: "条款", taboo: "承诺", crystal_count: 3, is_custom: false },
          { id: "冷静保单审计型", name: "冷静保单审计型", fit: "专属", tagline: "冷静审计", opening: "数字", rhetoric: "核对", taboo: "夸张", crystal_count: 0, is_custom: true },
        ],
        mix_matrix: {},
      },
    },
  }));
  await page.route("**/api/drafts", (route) => route.fulfill({
    json: [{
      id: "draft-oral-1",
      title: "癌症特药金四项限制",
      body: "先看特药限制，再对照保额。",
      skill: "original-video-writer",
      version: 1,
      status: "pending",
      history: [],
      checks: [{ id: "body_present", name: "正文已填写", passed: true, blocking: true }],
    }],
  }));
  let capturedCtxReq: any = null;
  await page.route("**/api/drafts/draft-oral-1/rewrite/context", (route) => {
    capturedCtxReq = route.request().postDataJSON();
    return route.fulfill({ json: { writer_snapshot: { name: "短视频写手" }, sources: [], comments: [], prompt: "OK" } });
  });

  // 1. In #writers, adopt preference -> bind 16-dim custom pack -> rollback
  await page.goto("/#writers");
  await expect(page.getByText("我的默认写手个人进化（仅当前账号生效 · 全链路自动注入）")).toBeVisible();
  await page.getByRole("button", { name: /采纳到短视频写手/ }).click();
  await expect(page.getByTestId("writer-overlay-original-video-writer").getByText("个人进化 v1")).toBeVisible();

  await page.getByLabel("短视频写手默认绑定风格包").selectOption("冷静保单审计型");
  await expect(page.getByTestId("writer-overlay-original-video-writer").getByText("个人进化 v2")).toBeVisible();

  await page.getByTestId("writer-overlay-original-video-writer").getByRole("button", { name: "回滚上一版" }).click();
  await expect(page.getByTestId("writer-overlay-original-video-writer").getByText("个人进化 v1")).toBeVisible();

  // 2. In #drafts 适配改写, oral mode exposes orthogonal 叠加文风风格包 with custom DNA pack
  await page.route("**/api/writers*", (route) => route.fulfill({
    json: [{ id: "w-1", name: "张伟专属写手", status: "active", kind: "content", version: 1, is_default: true, is_system: false }],
  }));
  await page.route("**/api/default-writers*", (route) => route.fulfill({
    json: [{ id: "default:original-video-writer", name: "短视频写手", skill: "original-video-writer", kind: "content", version: 1, is_system: true }],
  }));
  await page.goto("/#drafts");
  // Draft with all checks passed (全部通过) must NOT render the 「AI 修改建议」 button
  await expect(page.getByRole("region", { name: "规则体检" })).toContainText("全部通过");
  await expect(page.getByRole("button", { name: "AI 修改建议", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "适配改写" }).click();
  await page.getByLabel("改编文体").selectOption("original-video-writer");
  await page.getByLabel("口播骨架分型").selectOption("B");
  await page.getByLabel("口播叠加文风风格包").selectOption("冷静保单审计型");
  await page.getByRole("button", { name: "预览改编上下文" }).click();
  await expect.poll(() => capturedCtxReq?.koubo_route).toBe("B");
  await expect.poll(() => capturedCtxReq?.primary_style).toBe("冷静保单审计型");
});

test("公众号内容编排重构：双形态（news / newspic）+ 4 类合规积木 + 仅粉丝留言与多图文次条打包", async ({ page }) => {
  let lastSavedLayout: any = null;
  let lastSchedulePayload: any = null;

  await page.route("**/api/auth/me", (route) => route.fulfill({
    json: { id: "leader-wx", name: "张伟", role: "leader", features: ["assets", "drafts", "ops-tasks"] },
  }));
  await page.route("**/api/ops/nodes", (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) => route.fulfill({
    json: { unread_count: 0, items: [], pending_publish: { count: 1, need_media: 0, need_publish: 1 } },
  }));
  await page.route("**/api/assets", (route) => route.fulfill({
    json: [
      { id: "img-1", draft_id: "d-gzh-1", draft_version: 1, type: "image", filename: "对比表配图.png", storage_mode: "server", bytes: 180000, sort_order: 0 },
      { id: "img-2", draft_id: "d-gzh-1", draft_version: 1, type: "image", filename: "理赔流程图.png", storage_mode: "server", bytes: 220000, sort_order: 1 },
    ],
  }));
  await page.route("**/api/assets/*/preview", (route) => route.fulfill({
    status: 200,
    contentType: "image/png",
    body: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64"),
  }));
  let pendingMediaStatus: string = "pending";
  await page.route("**/api/assets/pending-content", (route) => route.fulfill({
    json: [{
      id: "d-gzh-1",
      title: "康乐一生2026癌症特药金四项限制",
      skill: "gzh-writer",
      version: 1,
      approved_version: 1,
      publish_derivative: true,
      media_status: pendingMediaStatus,
      status: "approved",
      body: "先说结论。\n\n一、四项核心限制\n\n化疗放疗按30%，免疫靶向按50%。",
      platforms: ["公众号"],
      children: [],
      jobs: [],
    }],
  }));
  await page.route("**/api/assets/cards/presets", (route) => route.fulfill({ json: { styles: [], palettes: [] } }));
  await page.route("**/api/assets/cards/*/status**", (route) => route.fulfill({ json: { job: null } }));
  await page.route("**/api/wechat/layout/themes", (route) => route.fulfill({
    json: {
      default_theme_id: "elegant-gold",
      themes: [{
        id: "elegant-gold", name: "雅致·古铜金", category: "金融商务", group: "雅致系列", featured: true,
        industries: ["保险"], description: "沉稳古铜金",
        palette: { primary: "#B68944", accent: "#7A5B2B", bg_main: "#FFFFFF", bg_outer: "#E8DFD1", text_main: "#333333", text_dark_bg: "#FFFFFF", card_bg: "#FAF7F2", quote_bg: "#2B2824", highlight_bg: "rgba(182,137,68,0.14)", divider: "#DDD2C0" },
      }],
    },
  }));
  await page.route("**/api/wechat/layout/insert-options*", (route) => route.fulfill({
    json: {
      images: [
        { id: "img-1", filename: "对比表配图.png", preview_url: "/api/assets/img-1/preview", bytes: 180000 },
        { id: "img-2", filename: "理赔流程图.png", preview_url: "/api/assets/img-2/preview", bytes: 220000 },
      ],
      videos: [],
      published_articles: [{ title: "往期：重疾险避坑清单", url: "https://mp.weixin.qq.com/s/REAL_ARTICLE_001" }],
      miniprograms: [{ app_id: "wx1111222233334444", nickname: "家庭保单测算", default_path: "pages/calc/index", wechat_name: "森系奶爸" }],
    },
  }));
  await page.route("**/api/wechat/layout/title-suggest", (route) => route.fulfill({
    json: {
      hook_level: 2,
      source: "rule",
      current_title: "康乐一生2026癌症特药金四项限制",
      candidates: [
        { title: "康乐一生特药金这 4 处限制，看测评最容易漏", angle: "痛点反差", chars: 20 },
      ],
    },
  }));
  let appliedTitle = "";
  await page.route("**/api/wechat/layout/apply-title", (route) => {
    appliedTitle = route.request().postDataJSON()?.title || "";
    return route.fulfill({ json: { ok: true, title: appliedTitle } });
  });
  await page.route("**/api/wechat/layout/preview", (route) => {
    const body = route.request().postDataJSON() || {};
    if (body.save_to_draft) {
      lastSavedLayout = body;
      pendingMediaStatus = "complete";
    }
    return route.fulfill({
      json: {
        html: `<section><p>预览（${body.article_type || "news"} · 积木 ${Array.isArray(body.blocks) ? body.blocks.length : 0}）</p></section>`,
        theme_id: body.theme_id || "elegant-gold",
        theme_name: "雅致·古铜金",
        article_type: body.article_type || "news",
        blocks: body.blocks || [],
        palette: { primary: "#B68944" },
        component_labels: ["正文段落"],
        saved: Boolean(body.save_to_draft),
        inspect: {
          ready: true,
          article_type: body.article_type || "news",
          summary: "无阻断项 · 有 1 项优化提醒",
          blockers: [],
          warnings: [{ id: "cover", label: "头条封面", status: "warning", detail: "建议补充封面", action: "open_media" }],
          checks: [{ id: "cover", label: "头条封面", status: "warning", detail: "建议补充封面", action: "open_media" }],
        },
      },
    });
  });

  // Part 1: #assets -> streamlined 2-tab WeChat drawer (opens directly on 文章排版!)
  await page.goto("/#assets");
  await page.getByRole("button", { name: "选择上传" }).click();
  await expect(page.getByRole("tab", { name: "文章排版" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByLabel("微信发布前合规体检")).toContainText("有 1 项优化提醒");

  // Optimize title via md2wechat-inspired 3-level title assistant
  await page.getByText(/公众号标题优化助手/).click();
  await page.getByRole("button", { name: "生成备选标题" }).click();
  await page.getByRole("button", { name: "选用" }).first().click();
  await expect.poll(() => appliedTitle).toBe("康乐一生特药金这 4 处限制，看测评最容易漏");

  // Expand 正文内容积木 and add structural cards + media/link blocks
  await page.getByText(/正文内容积木（已插入/).click();

  // Add Myth/Fact card (md2wechat-inspired)
  await page.getByRole("button", { name: /\+ 误区\/真相卡/ }).click();
  await page.getByPlaceholder(/全额报销所有靶向药/).fill("买了特药金所有抗癌药全报");
  await page.getByPlaceholder(/比例限制/).fill("仅限条款特药目录并按比例给付");
  await page.getByRole("button", { name: "确定插入积木" }).click();

  // Add image block
  await page.getByRole("button", { name: /\+ 配图/ }).click();
  await page.getByPlaceholder("例如：图 1 · 保障对比一览").fill("核心赔付比例对比");
  await page.getByRole("button", { name: "确定插入积木" }).click();

  // Add Tencent video block
  await page.getByRole("button", { name: /\+ 视频/ }).click();
  await page.getByPlaceholder(/v\.qq\.com/).fill("https://v.qq.com/x/page/g332211abcd.html");
  await page.getByRole("button", { name: "确定插入积木" }).click();

  // Add WeChat internal article link block
  await page.getByRole("button", { name: /\+ 往期文章内链/ }).click();
  await page.getByRole("button", { name: "确定插入积木" }).click();

  // Add linked MiniProgram block
  await page.getByRole("button", { name: /\+ 关联小程序/ }).click();
  await page.getByRole("button", { name: "确定插入积木" }).click();

  await expect(page.getByText("正文内容积木（已插入 5 个）")).toBeVisible();
  await page.getByRole("button", { name: "保存排版方案到稿件" }).click();
  await expect.poll(() => lastSavedLayout?.blocks?.length).toBe(5);
  expect(lastSavedLayout?.article_type).toBe("news");
  // After saving layout on an approved draft, the bottom footer 「发送到发布任务」 button immediately appears!
  await expect(page.locator("dialog[open] .drawer-footer").getByRole("button", { name: "发送到发布任务" })).toBeVisible();

  // Quick jump from compliance bar to 「封面与配图」 tab
  await page.getByRole("button", { name: /去配封面\/配图/ }).click();
  await expect(page.getByRole("tab", { name: /封面与配图/ })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("tab", { name: "本地上传" })).toBeVisible();
  await page.getByRole("tab", { name: "文章排版" }).click();

  // Switch to 小绿书多图（newspic）and save
  await page.getByRole("tab", { name: /小绿书多图/ }).click();
  await expect(page.getByText("首图 · 封面")).toBeVisible();
  await expect(page.getByText("当前横滑图集（2 / 20 张）")).toBeVisible();
  await page.getByRole("button", { name: "保存小绿书方案到稿件" }).click();
  await expect.poll(() => lastSavedLayout?.article_type).toBe("newspic");

  // Part 2: #ops-tasks -> 新建发布任务 with default personal OA, only_fans_can_comment, extra_draft_ids
  await page.route("**/api/ops/publish-tasks", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/drafts/options", (route) => route.fulfill({
    json: [
      { id: "d-gzh-1", title: "康乐一生2026癌症特药金四项限制", skill: "gzh-writer", version: 1, approved_version: 1, read_only: false },
      { id: "d-gzh-2", title: "超级玛丽18号次条补充解析", skill: "gzh-writer", version: 1, approved_version: 1, read_only: false },
    ],
  }));
  await page.route("**/api/schedules/content-options*", (route) => route.fulfill({
    json: {
      version: 1,
      title: "康乐一生2026癌症特药金四项限制",
      publish_copy: "",
      cover: "cover.png",
      cover_meta: { id: "cov-1", filename: "cover.png", storage_mode: "server" },
      images: ["对比表配图.png", "理赔流程图.png"],
      image_metas: [
        { id: "img-1", filename: "对比表配图.png", storage_mode: "server" },
        { id: "img-2", filename: "理赔流程图.png", storage_mode: "server" },
      ],
      wechat_layout: { article_type: "news", blocks: [{ id: "b1", type: "mplink" }] },
    },
  }));
  await page.route("**/api/ops/schedule-accounts*", (route) => route.fulfill({
    json: [{
      id: "acc-oa-default",
      nickname: "森系奶爸",
      node_name: "服务端直连微信官方 API",
      wechat_configured: true,
      wechat_certified: false,
      is_default_personal: true,
    }],
  }));
  await page.route("**/api/ops/publish-options/GongZhongHao*", (route) => route.fulfill({
    json: { platform: "GongZhongHao", contentTypes: ["wechat_draft"], high_freq_fields: [] },
  }));
  await page.route("**/api/schedules", (route) => {
    if (route.request().method() === "POST") {
      lastSchedulePayload = route.request().postDataJSON();
      return route.fulfill({ json: { id: "sch-multi-1", publish_task_id: "att-multi-1" } });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto("/#ops-tasks");
  await page.getByRole("button", { name: /新建发布任务/ }).click();
  const modal = page.locator(".modal").last();
  await modal.getByLabel("当前批准稿件").selectOption("d-gzh-1");
  await expect(modal.getByLabel("明确发布账号")).toHaveValue("acc-oa-default");
  await expect(modal.getByLabel("明确发布账号")).toContainText("默认个人号");
  await expect(modal).toContainText("已编排 1 个内容积木");

  // Toggle comment + only_fans_can_comment + select 1 secondary draft
  await modal.getByLabel("开启公众号文章留言功能").check();
  await modal.getByLabel(/仅粉丝可留言/).check();
  await modal.getByText(/多图文次条打包/).click();
  await modal.getByRole("checkbox", { name: /超级玛丽18号次条补充解析/ }).check();
  await modal.getByRole("button", { name: "创建发布任务" }).click();

  await expect.poll(() => lastSchedulePayload?.platform_options?.article_type).toBe("news");
  expect(lastSchedulePayload?.platform_options?.need_open_comment).toBe(true);
  expect(lastSchedulePayload?.platform_options?.only_fans_can_comment).toBe(true);
  expect(lastSchedulePayload?.platform_options?.extra_draft_ids).toEqual(["d-gzh-2"]);
});
