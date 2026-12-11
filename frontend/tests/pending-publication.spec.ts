import { expect, test } from "@playwright/test";
import { createServer } from "node:http";
import { type AddressInfo } from "node:net";

test("通过已审批稿件生成子项，并分别上传短视频和多张图文配图", async ({ page, request }) => {
  test.skip(!process.env.E2E_DATA_DIR, "需要隔离数据库以配置模拟模型");
  const prompts: string[] = [];
  let finishGeneration = () => {};
  const waitForGeneration = new Promise<void>(resolve => { finishGeneration = resolve; });
  const model = createServer((req, res) => {
    let input = "";
    req.on("data", chunk => { input += chunk; });
    req.on("end", async () => {
      const prompt = JSON.parse(input).messages[1].content as string;
      prompts.push(prompt);
      await waitForGeneration;
      const title = prompt.includes("文体：原创口播") ? "先核对已有保障" : "一张图读懂保单";
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ choices: [{ message: { content: JSON.stringify({
        title, body: prompt.includes("文体：图文贴")
          ? "## 先读合同\n\n合同约定需要逐项核对。"
          : "合同约定需要逐项核对。",
        extras: "首图｜画面用途：展示文件；搜图词：insurance policy；中文搜图词：保险合同",
      }) } }] }));
    });
  });
  await new Promise<void>(resolve => model.listen(0, "127.0.0.1", resolve));
  try {
    await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } });
    const ip = await (await request.post("/api/ips", { data: { name: "待发布验收IP" } })).json();
    const parent = await (await request.post("/api/drafts", { data: {
      ip_id: ip.id, title: "先看保单里的责任", body: "逐项对照合同中实际写明的保障责任。",
    } })).json();
    const approval = await request.post(`/api/drafts/${parent.id}/approve`, { data: { version: 1 } });
    expect(approval.ok()).toBe(true);
    const { approved_at: approvedAt } = await approval.json();
    const port = (model.address() as AddressInfo).port;
    expect((await request.put("/api/settings", { data: { model: {
      base_url: `http://127.0.0.1:${port}/v1`, model: "browser-test", api_key: "test", enabled: true,
    } } })).ok()).toBe(true);
    await page.goto("/#assets");
    await page.getByLabel("用户名").fill("admin");
    await page.getByLabel("密码", { exact: true }).fill("admin");
    await page.getByRole("button", { name: "进入工作台" }).click();
    await expect(page.getByRole("heading", { name: "待发布内容", exact: true })).toBeVisible();
    const group = page.getByRole("row").filter({ has: page.getByRole("button", { name: parent.title, exact: true }) });
    await expect(group.locator("time")).toHaveAttribute("datetime", approvedAt);
    await expect(page.locator(".pending-content-table").getByRole("columnheader", { name: "操作" })).toBeVisible();
    await expect(group.getByRole("button", { name: "选择上传", exact: true })).toHaveCount(0);
    const upload = page.getByRole("dialog", { name: "媒体上传" });
    await expect(upload).toBeHidden();
    const expand = group.getByRole("button", { name: /的子项$/ });
    await expect(expand).toBeDisabled();
    await group.getByRole("button", { name: parent.title, exact: true }).click();
    const dialog = page.getByRole("dialog", { name: parent.title });
    await expect(dialog).toContainText(parent.body);
    await expect(dialog).not.toContainText(/\bv\d+\b/i);
    await expect(dialog.getByRole("checkbox")).toHaveCount(4);
    const checkboxTops = await dialog.getByRole("checkbox").evaluateAll(items =>
      items.map(item => Math.round(item.getBoundingClientRect().top)));
    expect(new Set(checkboxTops).size).toBe(1);
    await dialog.getByRole("checkbox", { name: "原创口播视频（短视频）", exact: true }).check();
    await dialog.getByRole("checkbox", { name: "图文贴写手", exact: true }).check();
    await dialog.getByRole("button", { name: "继续生成", exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByRole("row").filter({ hasText: "图文贴写手" })).toBeVisible();
    await expect.soft(expand).toBeDisabled({ timeout: 3000 });
    await expand.hover();
    await expect.soft(expand).toHaveCSS("cursor", "not-allowed", { timeout: 2000 });
    finishGeneration();
    const infographic = page.locator(".pending-content-table").getByRole("row").filter({ hasText: "一张图读懂保单" });
    await expect(infographic).toBeVisible({ timeout: 15000 });
    await expect(expand).toBeEnabled();
    expect(prompts).toHaveLength(2);
    expect(prompts.every(prompt => prompt.includes(parent.body))).toBe(true);
    await group.getByRole("button", { name: `收起${parent.title}的子项` }).click();
    await expect(infographic).toHaveCount(0);
    await group.getByRole("button", { name: `展开${parent.title}的子项` }).click();
    const childTitle = infographic.getByRole("button", { name: "一张图读懂保单-图文贴写手", exact: true });
    await childTitle.click();
    const childReview = page.getByRole("dialog", { name: "一张图读懂保单" });
    await expect(childReview).toContainText("合同约定需要逐项核对。");
    await expect(childReview.getByRole("region", { name: "规则体检" })).toBeVisible();
    await expect(childReview.getByRole("button", { name: "批准通过" })).toBeDisabled();
    const image = {
      page_id: 42, title: "保险合同示意图", creator: "示例作者", license: "CC BY 4.0",
      license_url: "https://creativecommons.org/licenses/by/4.0/",
      source_url: "https://commons.wikimedia.org/wiki/File:Policy.jpg",
      preview_url: "https://upload.wikimedia.org/wikipedia/commons/a/a0/Policy.jpg",
    };
    await page.route("**/image-search", async route => {
      expect(route.request().postDataJSON()).toEqual({ query: "保险合同" });
      await route.fulfill({ json: { images: [image] } });
    });
    const pixel = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/bZsAAAAASUVORK5CYII=", "base64");
    await page.route(image.preview_url, route => route.fulfill({ body: pixel, contentType: "image/png" }));
    const photo = (await (await request.get("/api/assets/pending-content")).json())
      .find((group: { id: string }) => group.id === parent.id).children
      .find((child: { skill: string }) => child.skill === "tietu-writer");
    const draftApi = `/api/drafts/${photo.id}`;
    const insertions: unknown[] = [];
    const placedImages: Array<typeof image & { id: string; after_paragraph: number }> = [];
    await page.route(`**${draftApi}/images/preview`, route => route.fulfill({ body: pixel, contentType: "image/png" }));
    for (const endpoint of ["", "/approve", "/images"]) {
      await page.route(`**${draftApi}${endpoint}`, async route => {
        let response;
        if (endpoint === "/images") {
          const placement = route.request().postDataJSON();
          insertions.push(placement);
          response = await route.fetch({
            url: new URL(draftApi, route.request().url()).href, method: "PATCH",
            postData: { version: placement.version },
          });
          expect(response.ok()).toBe(true);
          placedImages.push({ ...image, id: "preview", after_paragraph: placement.after_paragraph });
        } else {
          response = await route.fetch();
        }
        await route.fulfill({ response, json: { ...(await response.json()), review_images: placedImages } });
      });
    }
    await expect(childReview.getByLabel("配图搜索关键词")).toHaveValue("insurance policy");
    await childReview.getByRole("button", { name: "保险合同", exact: true }).click();
    await expect(childReview.getByLabel("配图搜索关键词")).toHaveValue("保险合同");
    await childReview.getByRole("button", { name: "搜索配图" }).click();
    await childReview.getByRole("button", { name: "预览 保险合同示意图" }).click();
    await expect(childReview.getByRole("link", { name: "CC BY 4.0" })).toHaveAttribute("href", image.license_url);
    await expect(childReview.getByRole("img", { name: image.title })).toBeVisible();
    expect(insertions).toHaveLength(0);
    await childReview.getByLabel("插入位置").selectOption("1");
    await childReview.getByRole("button", { name: "插入稿件" }).click();
    await expect(childReview.getByRole("button", { name: "移除 保险合同示意图" })).toBeVisible();
    expect(insertions).toEqual([{ page_id: 42, version: 1, after_paragraph: 1 }]);
    await childReview.getByRole("button", { name: "关闭", exact: true }).click();
    await childTitle.click();
    const insertedImage = childReview.getByRole("img", { name: "保险合同示意图" });
    await expect(insertedImage).toHaveAttribute("src", /\/api\/drafts\/.+\/images\//);
    await expect(insertedImage).toHaveJSProperty("naturalWidth", 1);
    await expect(childReview.locator(".review-illustrated-body > p + figure")).toContainText("CC BY 4.0");
    const rules = childReview.getByRole("region", { name: "规则体检" });
    await expect(rules).toContainText("正文第 1 行");
    await rules.getByRole("button", { name: "清理排版标记" }).click();
    await expect(childReview.getByLabel("正文", { exact: true })).toHaveValue("先读合同\n\n合同约定需要逐项核对。");
    await childReview.getByLabel("事实核验状态").selectOption("none");
    await childReview.getByRole("button", { name: "保存新版本" }).click();
    await expect(childReview.locator(".review-illustrated-body > p").first()).toHaveText("先读合同");
    await childReview.getByRole("button", { name: "批准通过" }).click();
    await expect(childReview).toContainText("已批准");
    await expect(childReview.getByRole("img", { name: "保险合同示意图" })).toBeVisible();
    await expect(childReview.getByRole("button", { name: "移除 保险合同示意图" })).toHaveCount(0);
    await childReview.getByRole("button", { name: "关闭", exact: true }).click();
    await expect(childTitle).toBeFocused();
    await expect(infographic).toContainText("已批准");
    await expect(infographic.getByRole("button", { name: "审核", exact: true })).toHaveCount(0);
    await expect(page).toHaveURL(/#assets$/);
    const uploadImages = infographic.getByRole("button", { name: "选择上传", exact: true });
    await uploadImages.click();
    await expect(upload).toBeVisible();
    await expect(upload).toContainText("一张图读懂保单");
    await expect(upload).toHaveCSS("animation-name", "media-upload-slide-in");

    const pictureChooser = page.waitForEvent("filechooser");
    await page.getByRole("button", { name: /^选择配图/ }).click();
    await (await pictureChooser).setFiles(["图一.png", "图二.png"].map(name => ({
      name, mimeType: "image/png", buffer: Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    })));
    await expect(upload.getByRole("status").filter({ hasText: "已关联" })).toHaveCount(2);
    await upload.getByRole("button", { name: "关闭", exact: true }).click();
    await expect(upload).toBeHidden();
    await expect(infographic).toContainText("已完成");
    await expect(infographic.getByRole("button", { name: "管理媒体", exact: true })).toBeFocused();
    await expect(page.getByRole("row").filter({ hasText: "图二.png" })).toContainText("一张图读懂保单");

    const video = page.locator(".pending-content-table").getByRole("row").filter({ hasText: "先核对已有保障" });
    await video.getByRole("button", { name: "选择上传", exact: true }).click();
    await expect(upload).toContainText("先核对已有保障");
    const videoChooser = page.waitForEvent("filechooser");
    await page.getByRole("button", { name: /^选择视频与封面/ }).click();
    await (await videoChooser).setFiles({
      name: "子稿视频.mp4", mimeType: "video/mp4", buffer: Buffer.from("\x00\x00\x00\x18ftypmp42"),
    });
    await expect(upload.getByRole("status").filter({ hasText: "已关联" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(upload).toBeHidden();
    await expect(video).toContainText("已完成");
    await expect(page.getByRole("row").filter({ hasText: "子稿视频.mp4" })).toContainText("先核对已有保障");
    const assets = await (await request.get("/api/assets")).json();
    const png = assets.filter((asset: { filename: string }) => /^图[一二]/.test(asset.filename));
    const mp4 = assets.find((asset: { filename: string }) => asset.filename === "子稿视频.mp4");
    expect(png).toHaveLength(2);
    expect(png[0].draft_id).toBe(png[1].draft_id);
    expect(mp4.draft_id).not.toBe(png[0].draft_id);
    await expect(page.getByRole("link", { name: "下载核对" })).toHaveCount(0);
    await expect(page.getByRole("row").filter({ hasText: "子稿视频.mp4" })
      .getByRole("button", { name: "删除媒体", exact: true })).toBeVisible();
    const openReview = video.getByRole("button", { name: "审核", exact: true });
    await openReview.click();
    const videoReview = page.getByRole("dialog", { name: "先核对已有保障" });
    await expect(videoReview).toBeVisible();
    await expect(page).toHaveURL(/#assets$/);
    await videoReview.getByRole("button", { name: "关闭", exact: true }).click();
    await infographic.getByRole("button", { name: "发送到发布任务", exact: true }).click();
    await expect(page).toHaveURL(/#ops-tasks$/);
    const publish = page.getByRole("dialog", { name: "新建发布任务" });
    const draftPicker = publish.getByLabel("当前批准稿件");
    await expect(draftPicker).toHaveValue(png[0].draft_id);
    await expect(draftPicker.getByRole("option", { name: /先核对已有保障/ })).toHaveCount(0);
    await expect(publish.getByLabel("发布标题")).toHaveValue("一张图读懂保单");
    await expect(publish.getByRole("button", { name: "图文 / 长图发布", exact: true })).toHaveClass(/primary/);
    await expect(publish).toContainText("图一.png、图二.png");
    await publish.getByRole("button", { name: "切换为人工发布" }).click();
    await expect(publish.getByLabel("执行方式")).toHaveValue("manual");
    await expect(publish).toContainText("图一.png、图二.png");
    await publish.getByLabel("发布账号名称").fill("图文测试账号");
    const tomorrowInBeijing = new Date(Date.now() + 32 * 3_600_000).toISOString().slice(0, 16);
    await publish.getByLabel("计划时间（北京时间）").fill(tomorrowInBeijing);
    await publish.getByRole("button", { name: "创建发布任务" }).click();
    await expect(publish).toBeHidden();
    const manualTask = page.getByRole("row").filter({ hasText: "图文测试账号" });
    await expect(manualTask).toContainText("人工发布");
    await manualTask.getByRole("button", { name: "详情" }).click();
    const detail = page.getByRole("dialog", { name: "人工发布 · 一张图读懂保单" });
    await expect(detail.getByLabel("发布正文")).toHaveValue(/合同约定需要逐项核对/);
    await expect(detail).toContainText("图一.png、图二.png");
    await detail.getByLabel("实际执行状态").selectOption("published");
    await detail.getByLabel("发表链接或人工核验凭证").fill("https://example.com/published-image-post");
    await detail.getByRole("button", { name: "保存执行结果" }).click();
    await expect(manualTask).toContainText("已发表");
    const records = await (await request.get("/api/schedules/options?unlinked_only=true")).json();
    expect(records).toEqual(expect.arrayContaining([expect.objectContaining({
      draft_id: png[0].draft_id, status: "published", evidence: "https://example.com/published-image-post",
    })]));
  } finally {
    finishGeneration();
    await request.put("/api/settings", { data: { model: { enabled: false, api_key: null, base_url: "", model: "" } } });
    await new Promise<void>(resolve => model.close(() => resolve()));
  }
});
