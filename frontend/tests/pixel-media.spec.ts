import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const draft = {
  id: "short-draft", title: "先查保障", body: "先查已有的保障责任。",
  skill: "original-video-writer", version: 2, approved_version: 2,
  publish_derivative: true, parent_version: 1, status: "approved", ip_id: "test-ip",
};
const job = { id: "pixel-job", draft_id: draft.id, version: draft.version };

async function openMedia(page: Page, request: APIRequestContext, cloneAvailable: boolean, {
  mediaStatus = () => null, referenceConfigured = false, cloneUnavailableReason, schemes, ipId = draft.ip_id, transitionAvailable = false, personalAvatar, personalVoice, minimaxAvailable = false, minimaxVoiceConfigured = false, minimaxVoiceName = "", imageCoverEnabled = false,
}: {
  mediaStatus?: () => "generated" | "generated_incomplete" | "complete" | null;
  schemes?: Array<{ id: string; name: string; aspect: string; variants: Array<{ id: string; name: string; description: string; available?: boolean; demo_url?: string; aspect?: string }> }>;
  referenceConfigured?: boolean;
  transitionAvailable?: boolean;
  personalAvatar?: { name: string };
  personalVoice?: { id: string; name: string };
  minimaxAvailable?: boolean;
  minimaxVoiceConfigured?: boolean;
  minimaxVoiceName?: string;
  ipId?: string | null;
  cloneUnavailableReason?: "spark_disabled" | "clone_runtime_missing";
  imageCoverEnabled?: boolean;
} = {}) {
  expect((await request.post("/api/auth/login", { data: { username: "admin", password: "admin" } })).ok()).toBe(true);
  await page.route("**/api/assets/pending-content", route => route.fulfill({
    json: [{
      id: "parent-draft", version: 1, approved_version: 1, title: "已审批原稿",
      status: "approved", children: [{ ...draft, ip_id: ipId, media_status: mediaStatus() }], jobs: [],
    }],
  }));
  await page.route("**/api/assets/pixel/config", route => route.fulfill({
    json: { enabled: true, clone_available: cloneAvailable, reference_configured: referenceConfigured,
      clone_unavailable_reason: cloneUnavailableReason, schemes, image_cover_enabled: imageCoverEnabled,
      transition_available: transitionAvailable, personal_avatar: personalAvatar, personal_voice: personalVoice,
      minimax_available: minimaxAvailable, minimax_voice_configured: minimaxVoiceConfigured,
      minimax_voice_name: minimaxVoiceName, minimax_model: minimaxAvailable ? "speech-2.8-hd" : "" },
  }));
  await page.goto("/#assets");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.getByRole("button", { name: "展开已审批原稿的子项" }).click();
  const row = page.getByRole("row").filter({ hasText: draft.title });
  const upload = row.getByRole("button", { name: "选择上传", exact: true });
  if (!mediaStatus()) await upload.click();
  return { upload, row, drawer: page.getByRole("dialog", { name: "媒体上传" }) };
}

test("风格 Demo 使用当前方案与风格，关闭后保留媒体上传表单", async ({ page, request }) => {
  const demoPrefix = "/api/assets/pixel/demos";
  await page.route(/\/api\/assets\/pixel\?/, route => route.fulfill({ json: { job: null } }));
  await page.route(`**${demoPrefix}/**`, route => route.fulfill({ status: 404 }));
  const { drawer } = await openMedia(page, request, false, { schemes: [
    { id: "pixel", name: "像素风讲解", aspect: "9:16", variants: [
      { id: "arcade", name: "街机闯关", description: "街机", demo_url: `${demoPrefix}/pixel/arcade` },
    ] },
    { id: "lanshu", name: "蓝书讲解", aspect: "16:9", variants: [
      { id: "editorial", name: "留白", description: "留白" },
      { id: "drafting", name: "图纸与注脚", description: "制图网格", demo_url: `${demoPrefix}/lanshu/drafting` },
    ] },
  ] });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  const scheme = drawer.getByRole("combobox", { name: "生成方案" });
  const style = drawer.getByRole("combobox", { name: "生成风格" });
  const link = drawer.getByRole("button", { name: "查看 Demo" });
  await link.click();
  const arcade = page.getByRole("dialog", { name: "像素风讲解 · 街机闯关 Demo" });
  await expect(arcade.locator("video")).toHaveAttribute("src", `${demoPrefix}/pixel/arcade`);
  const player = await arcade.locator("video").elementHandle();
  await arcade.getByRole("button", { name: "关闭" }).click();
  await expect(page.locator(".pixel-style-demo video")).toHaveCount(0);
  expect(await player.getAttribute("src")).toBeNull();
  await player.dispose();
  await expect(link).toBeFocused();

  await expect(scheme).toHaveValue("animation");
  await expect(style).toHaveValue("pixel:arcade");
  await style.selectOption("lanshu:editorial");
  await expect(style).toHaveValue("lanshu:editorial");
  await expect(link).toHaveCount(0);
  await expect(style.getByRole("option", { name: /数字人口播/ })).toHaveCount(0);
  await style.selectOption("lanshu:drafting");
  await expect(page.getByRole("dialog", { name: /Demo$/ })).toHaveCount(0);
  await link.click();
  const drafting = page.getByRole("dialog", { name: "蓝书讲解 · 图纸与注脚 Demo" });
  await expect(drafting.locator("video")).toHaveAttribute("src", `${demoPrefix}/lanshu/drafting`);
  await page.keyboard.press("Escape");
  await expect(page.locator(".pixel-style-demo video")).toHaveCount(0);
  await expect(drawer).toBeVisible();
  await expect(style).toHaveValue("lanshu:drafting");
});

test("切换至蝉镜数字人时只提交公共音色，并保留重新生成和封面预览", async ({ page, request }) => {
  const previous = { ...job, status: "failed", progress: 0, scheme: "pixel", variant: "arcade" };
  const next = { ...job, id: "framevideo-job", status: "ready", progress: 100,
    scheme: "framevideo", variant: "presenter", voice: "female" };
  let submitted = false;
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { job: submitted ? next : previous } });
    const body = route.request().postData()!;
    expect(body).toMatch(/name="scheme"\r\n\r\nframevideo/);
    expect(body).toMatch(/name="variant"\r\n\r\npresenter/);
    expect(body).toMatch(/name="voice"\r\n\r\nfemale/);
    expect(body).toMatch(/name="replace_job_id"\r\n\r\npixel-job/);
    expect(body).toMatch(/name="prompt"\r\n\r\n大字幕/);
    expect(body).not.toMatch(/name="(?:reference_audio|reference_text|use_saved_reference|authorized|presenter_image)"/);
    submitted = true;
    return route.fulfill({ status: 202, json: next });
  });
  const { drawer } = await openMedia(page, request, true, { referenceConfigured: true, schemes: [
    { id: "pixel", name: "像素风讲解", aspect: "9:16", variants: [
      { id: "arcade", name: "街机闯关", description: "街机" },
    ] },
    { id: "framevideo", name: "蝉镜数字人 · FrameVideo", aspect: "9:16", variants: [
      { id: "presenter", name: "公共数字人口播", description: "蝉镜公共数字人" },
    ] },
  ] });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  const voice = drawer.getByRole("combobox", { name: "配音" });
  await voice.selectOption("clone");
  await drawer.getByRole("radio", { name: "临时上传参考音频" }).check();
  await drawer.getByLabel("参考音频", { exact: true }).setInputFiles({
    name: "voice.wav", mimeType: "audio/wav", buffer: Buffer.from("RIFF sample"),
  });
  await drawer.getByRole("textbox", { name: "参考音频原文（可选）" }).fill("本机专用语音");
  await drawer.getByRole("checkbox", { name: /已获得声音权利人授权/ }).check();
  await drawer.getByRole("combobox", { name: "生成方案" }).selectOption("framevideo");
  await expect(drawer.getByRole("combobox", { name: "生成风格" })).toHaveCount(0);
  await expect(voice.getByRole("option")).toHaveText([
    "蝉镜公共男声",
    "蝉镜公共女声",
    "蝉镜本人声音（请先在系统设置绑定）",
    "MiniMax 声音克隆（请在系统设置配置并启用）",
  ]);
  await expect(voice).toHaveValue("male");
  await expect(drawer.getByText(/稿件正文.*蝉镜.*蝉豆/)).toBeVisible();
  await expect(drawer.getByText("配音语速 1.2 倍")).toBeVisible();
  await expect(drawer.getByText("本人录音已保存。")).toHaveCount(0);
  await expect(drawer.getByLabel("数字人照片", { exact: true })).toHaveCount(0);
  await expect(drawer.getByLabel("参考音频", { exact: true })).toHaveCount(0);
  await expect(drawer.getByText(/支持暖色、冷色和大字幕/)).toBeVisible();
  await voice.selectOption("female");
  await drawer.getByRole("textbox", { name: "调整提示词（可选）" }).fill("大字幕");
  await drawer.getByRole("button", { name: "提交重新生成" }).click();
  await expect(drawer.getByLabel("视频预览")).toHaveAttribute("src", "/api/assets/pixel/framevideo-job/video");
  await expect(drawer.getByRole("checkbox", { name: "3∶4 竖版封面" })).toBeVisible();
  await expect(drawer.getByRole("checkbox", { name: "4∶3 横版封面" })).toBeVisible();
});

test("系统设置中不再显示数字人口播页签", async ({ page }) => {
  await page.route("**/api/settings", route => route.fulfill({
    json: { framevideo: { enabled: false, app_id: "", secret_key_configured: false } },
  }));
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.getByRole("button", { name: "系统设置", exact: true }).click();
  await expect(page.getByRole("button", { name: "蝉镜数字人", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "数字人口播", exact: true })).toHaveCount(0);
});

test("短视频侧栏可选默认配音，轮询成片并关联横版封面", async ({ page, request }) => {
  let status: string | undefined;
  let apiListReads = 0;
  await page.route("**/api/assets", route => {
    apiListReads++;
    return route.fulfill({ json: [] });
  });
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, async route => {
    const request = route.request();
    if (request.method() === "POST") {
      const body = request.postData()!;
      expect(body).toMatch(/name="draft_id"\r\n\r\nshort-draft/);
      expect(body).toMatch(/name="version"\r\n\r\n2/);
      expect(body).toMatch(/name="voice"\r\n\r\nfemale/);
      expect(body).not.toContain("reference_audio");
      status = "queued";
      return route.fulfill({ json: { ...job, status, progress: 0 } });
    }
    const query = new URL(request.url()).searchParams;
    expect(query.get("draft_id")).toBe(draft.id);
    expect(query.get("version")).toBe("2");
    return route.fulfill({ json: { job: status ? { ...job, status, progress: status === "ready" ? 100 : 0 } : null } });
  });
  await page.route("**/api/assets/pixel/pixel-job/attach", route => {
    expect(route.request().postDataJSON()).toEqual({ covers: ["landscape"] });
    status = "attached";
    return route.fulfill({ json: { ...job, status, progress: 100, cover: "landscape", covers: ["landscape"] } });
  });
  await page.route(/\/api\/assets\/pixel\/pixel-job\/(?:video|portrait|landscape)$/,
    route => route.fulfill({ status: 404 }));
  await page.route("**/api/drafts/options", route => route.fulfill({ json: [draft] }));
  await page.route("**/api/schedules/content-options?*", route => {
    expect(new URL(route.request().url()).searchParams.get("draft_id")).toBe(draft.id);
    return route.fulfill({ json: { title: draft.title, publish_copy: "先核对保障责任。",
      video: "生成视频.mp4", cover: "生成封面.png" } });
  });

  const { upload, row, drawer } = await openMedia(page, request, false, {
    mediaStatus: () => status === "attached" ? "generated" : null,
  });
  await expect(drawer.getByRole("radio", { name: "自主上传" })).toBeChecked();
  await expect(drawer.getByRole("button", { name: /^选择视频与封面/ })).toBeVisible();
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  const voice = drawer.getByRole("combobox", { name: "配音" });
  await expect(voice.getByRole("option", { name: /音色克隆/ })).toBeDisabled();
  await voice.selectOption("female");
  await drawer.getByRole("button", { name: "生成视频和封面" }).click();
  await expect(drawer.getByRole("progressbar")).toBeVisible();
  await drawer.getByRole("button", { name: "关闭" }).click();
  await expect(upload).toBeFocused();
  status = "ready";
  await upload.click();
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  await expect(drawer.locator("video")).toHaveAttribute("src", "/api/assets/pixel/pixel-job/video");
  await expect(drawer.getByRole("img", { name: "3∶4 竖版封面" })).toBeVisible();
  await expect(drawer.getByRole("img", { name: "4∶3 横版封面" })).toBeVisible();
  await drawer.getByRole("checkbox", { name: "3∶4 竖版封面" }).uncheck();
  await drawer.getByRole("checkbox", { name: "4∶3 横版封面" }).check();
  const callsBeforeAttach = apiListReads;
  await drawer.getByRole("button", { name: "关联视频和所选封面" }).click();
  await expect(drawer.getByRole("status")).toContainText("已关联视频和 4∶3 横版封面");
  await expect(drawer.getByRole("radio", { name: "自主上传" })).toBeEnabled();
  await expect.poll(() => apiListReads).toBeGreaterThan(callsBeforeAttach);
  await drawer.getByRole("button", { name: "关闭" }).click();
  await expect(row).toContainText("已完成");
  await expect(upload).toHaveCount(0);
  const view = row.getByRole("button", { name: "查看媒体", exact: true });
  await view.click();
  await expect(drawer.locator("video")).toBeVisible();
  await expect(drawer.getByRole("radio", { name: "自主上传" })).toBeEnabled();
  await drawer.getByRole("button", { name: "发送到发布任务", exact: true }).click();
  const schedule = page.getByRole("dialog", { name: "新建发布任务" });
  await expect(schedule.getByLabel("当前批准稿件")).toHaveValue(draft.id);
  await expect(schedule).toContainText("视频 生成视频.mp4 · 封面 生成封面.png");
});

test("参考音色先核验上传和授权，失败后可改用默认男声", async ({ page, request }) => {
  let attempts = 0;
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    const request = route.request();
    if (request.method() === "GET") return route.fulfill({ json: { job: null } });
    attempts++;
    const body = request.postData()!;
    if (attempts === 1) {
      expect(body).toMatch(/name="voice"\r\n\r\nclone/);
      expect(body).toContain('name="reference_audio"; filename="voice.wav"');
      expect(body).toMatch(/name="authorized"\r\n\r\ntrue/);
      expect(body).toMatch(/name="reference_text"\r\n\r\n保单生效后/);
      return route.fulfill({ status: 422, json: { detail: "参考音频需要能读出有效音轨" } });
    }
    expect(body).toMatch(/name="voice"\r\n\r\nmale/);
    expect(body).not.toContain("reference_audio");
    return route.fulfill({ json: { ...job, status: "queued", progress: 0 } });
  });
  const { drawer } = await openMedia(page, request, true);
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  const voice = drawer.getByRole("combobox", { name: "配音" });
  await voice.selectOption("clone");
  const start = drawer.getByRole("button", { name: "生成视频和封面" });
  await expect(start).toBeDisabled();
  await drawer.getByLabel("参考音频", { exact: true }).setInputFiles({
    name: "voice.wav", mimeType: "audio/wav", buffer: Buffer.from("RIFFvoice"),
  });
  await drawer.getByLabel("参考音频原文（可选）").fill("保单生效后");
  await expect(start).toBeDisabled();
  await drawer.getByRole("checkbox", { name: /本人音频或已获得/ }).check();
  await start.click();
  await expect(drawer.getByRole("alert")).toContainText("参考音频需要能读出有效音轨");
  await voice.selectOption("male");
  await start.click();
  await expect(drawer.getByRole("progressbar")).toBeVisible();
  expect(attempts).toBe(2);
});

test("已配置本人音色用于生成时无需重复上传音频", async ({ page, request }) => {
  let submitted = false;
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    const request = route.request();
    if (request.method() === "GET") {
      return route.fulfill({ json: { job: submitted ? { ...job, status: "narrating", progress: 10 } : null } });
    }
    const body = request.postData()!;
    expect(body).toMatch(/name="voice"\r\n\r\nclone/);
    expect(body).toMatch(/name="use_saved_reference"\r\n\r\ntrue/);
    expect(body).not.toContain('name="reference_audio"');
    submitted = true;
    return route.fulfill({ json: { ...job, status: "queued", progress: 0 } });
  });
  const { drawer } = await openMedia(page, request, true, { referenceConfigured: true });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  const voice = drawer.getByRole("combobox", { name: "配音" });
  await expect(voice.getByRole("option")).toHaveText([
    "默认男声",
    "默认女声",
    "音色克隆（本地 · 已保存本人声音）",
    "MiniMax 声音克隆（请在系统设置配置并启用）",
  ]);
  await voice.selectOption("clone");
  await expect(drawer.getByRole("radio", { name: "使用已保存的本人声音" })).toBeChecked();
  await expect(drawer.getByText("音色克隆引擎：Spark-TTS")).toBeVisible();
  await expect(drawer.getByLabel("参考音频", { exact: true })).toHaveCount(0);
  await drawer.getByRole("button", { name: "生成视频和封面" }).click();
  await expect(drawer.getByRole("progressbar")).toBeVisible();
  expect(submitted).toBe(true);
});

test("克隆环境缺失时仍显示已保存的本人音色和原因", async ({ page, request }) => {
  await page.route(/\/api\/assets\/pixel\?/,
    route => route.fulfill({ json: { job: null } }));
  const { drawer } = await openMedia(page, request, false, {
    referenceConfigured: true, cloneUnavailableReason: "clone_runtime_missing",
  });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  const voice = drawer.getByRole("combobox", { name: "配音" });
  await expect(voice.getByRole("option")).toHaveText([
    "默认男声",
    "默认女声",
    "音色克隆（本地 · 已保存本人声音，暂不可用）",
    "MiniMax 声音克隆（请在系统设置配置并启用）",
  ]);
  await expect(voice.getByRole("option", { name: /音色克隆（本地 · 已保存本人声音，暂不可用）/ })).toBeDisabled();
  await expect(drawer.getByRole("status")).toContainText("本人录音已保存");
  await expect(drawer.getByRole("status")).toContainText("运行主机尚未配置 Spark-TTS");
  await expect(voice).toHaveValue("male");
  await voice.selectOption("female");
  await expect(voice).toHaveValue("female");
});

test("自主上传完成的稿件状态可回读并继续补充媒体", async ({ page, request }) => {
  const { row, drawer } = await openMedia(page, request, false, { mediaStatus: () => "complete" });
  await expect(row).toContainText("已完成");
  await row.getByRole("button", { name: "管理媒体", exact: true }).click();
  await expect(drawer.getByRole("radio", { name: "自主上传" })).toBeChecked();
  await expect(drawer.getByRole("button", { name: /^选择视频与封面/ })).toBeVisible();
});

test("无目标 IP 的已关联视频可直接排期并选择账号", async ({ page, request }) => {
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => route.fulfill({ json: {
    job: { ...job, status: "attached", progress: 100, cover: "portrait" },
  } }));
  await page.route("**/api/drafts/options", route => route.fulfill({ json: [{ ...draft, ip_id: null }] }));
  await page.route("**/api/schedules/content-options?*", route => route.fulfill({
    json: { title: draft.title, publish_copy: "核对保障责任", video: "视频.mp4", cover: "封面.png" },
  }));
  await page.route("**/api/ops/schedule-accounts?*", route => {
    const query = new URL(route.request().url()).searchParams;
    expect(query.has("ip_id")).toBe(false);
    expect(query.get("platform")).toBe("抖音");
    return route.fulfill({ json: [{ id: "test-account", nickname: "测试抖音号" }] });
  });
  const { row, drawer } = await openMedia(page, request, false, { mediaStatus: () => "generated", ipId: null });
  await row.getByRole("button", { name: "查看媒体" }).click();
  await expect(drawer.getByText("请在审稿中适配目标 IP，再安排发布。")).toHaveCount(0);
  await drawer.getByRole("button", { name: "发送到发布任务" }).click();
  const schedule = page.getByRole("dialog", { name: "新建发布任务" });
  await expect(schedule.getByLabel("当前批准稿件")).toHaveValue(draft.id);
  await expect(schedule).toContainText("视频 视频.mp4 · 封面 封面.png");
  await schedule.getByLabel("明确发布账号").selectOption("test-account");
  await schedule.getByLabel("执行方式").selectOption("immediate_draft");
  await expect(schedule.getByRole("button", { name: "创建发布任务" })).toBeEnabled();

  await schedule.getByRole("button", { name: "关闭" }).click();
  await page.getByRole("button", { name: "发布日历", exact: true }).click();
  await page.getByRole("button", { name: "新建发布任务", exact: true }).click();
  const calendar = page.getByRole("dialog", { name: "新建发布任务" });
  await calendar.getByLabel("当前批准稿件").selectOption(draft.id);
  await calendar.getByLabel("明确发布账号").selectOption("test-account");
});

test("已关联的生成媒体缺件后保持生成入口且暂停排期", async ({ page, request }) => {
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => route.fulfill({ json: {
    job: { ...job, status: "failed", progress: 100, error: "已关联媒体已被删除，可以重新生成" },
  } }));
  const { row, drawer } = await openMedia(page, request, false, { mediaStatus: () => "generated_incomplete" });
  await expect(row).toContainText("媒体待补齐");
  await expect(row).not.toContainText("已完成");
  await row.getByRole("button", { name: "查看媒体", exact: true }).click();
  await expect(drawer.getByRole("radio", { name: "自主上传" })).toBeEnabled();
  await expect(drawer.getByRole("button", { name: "发送到发布任务", exact: true })).toHaveCount(0);
  await expect(drawer.getByRole("button", { name: "提交重新生成" })).toBeEnabled();
  await drawer.getByRole("radio", { name: "自主上传" }).check();
  await expect(drawer.getByRole("button", { name: /^选择视频与封面/ })).toBeVisible();
});

test("已关联视频可以带提示重新生成，并在等待时预览原版", async ({ page, request }) => {
  const first = { ...job, status: "attached", progress: 100, cover: "portrait", voice: "female" };
  const next = { ...job, id: "lanshu-job", scheme: "lanshu", variant: "casefile" };
  let status: "attached" | "queued" | "ready" = "attached";
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    if (route.request().method() === "POST") {
      const body = route.request().postData()!;
      expect(body).toMatch(/name="replace_job_id"\r\n\r\npixel-job/);
      expect(body).toMatch(/name="scheme"\r\n\r\nlanshu/);
      expect(body).toMatch(/name="variant"\r\n\r\ncasefile/);
      expect(body).toMatch(/name="voice"\r\n\r\nfemale/);
      expect(body).toMatch(/name="prompt"\r\n\r\n大字幕/);
      status = "queued";
      return route.fulfill({ status: 202, json: { ...next, status, progress: 0 } });
    }
    return route.fulfill({ json: status === "attached" ? { job: first } : {
      job: { ...next, status, progress: status === "ready" ? 100 : 0 }, previous: first,
    } });
  });
  const { row, drawer } = await openMedia(page, request, false, {
    mediaStatus: () => "generated",
    schemes: [
      { id: "pixel", name: "像素风讲解", aspect: "9:16", variants: [
        { id: "arcade", name: "街机闯关", description: "角色与章节" },
      ] },
      { id: "lanshu", name: "蓝书讲解", aspect: "16:9", variants: [
        { id: "editorial", name: "留白", description: "暖白纸" },
        { id: "casefile", name: "案卷", description: "证据卡与线索" },
      ] },
    ],
  });
  await row.getByRole("button", { name: "查看媒体" }).click();
  await drawer.getByRole("button", { name: "重新生成", exact: true }).click();
  await expect(drawer.getByRole("combobox", { name: "生成方案" })).toHaveValue("animation");
  const styles = drawer.getByRole("combobox", { name: "生成风格" });
  await expect(styles.getByRole("option", { name: /数字人口播/ })).toHaveCount(0);
  await styles.selectOption("lanshu:casefile");
  await drawer.getByRole("textbox", { name: "调整提示词（可选）" }).fill("大字幕");
  await drawer.getByRole("button", { name: "提交重新生成" }).click();
  await expect(drawer.getByRole("progressbar")).toBeVisible();
  await expect(drawer.getByText("上一版预览")).toBeVisible();
  await expect(drawer.locator("video")).toHaveAttribute("src", "/api/assets/pixel/pixel-job/video");
  status = "ready";
  await expect(drawer.locator("video")).toHaveAttribute("src", "/api/assets/pixel/lanshu-job/video");
  await expect(drawer.getByRole("button", { name: "关联视频和所选封面" })).toBeVisible();
});

test("选用本人形象转场时保留讲解风格和自主上传入口", async ({ page, request }) => {
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { job: null } });
    const payload = route.request().postData()!;
    expect(payload).toMatch(/name="scheme"\r\n\r\npixel/);
    expect(payload).toMatch(/name="variant"\r\n\r\narcade/);
    expect(payload).toMatch(/name="transition_person"\r\n\r\nself/);
    return route.fulfill({ status: 202, json: { ...job, status: "queued", progress: 0 } });
  });
  const { drawer } = await openMedia(page, request, false, {
    transitionAvailable: true, personalAvatar: { name: "已认证讲师" },
  });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  const transition = drawer.getByRole("checkbox", { name: "使用数字人转场" });
  await expect(transition).not.toBeChecked();
  await expect(drawer.getByLabel("数字人形象")).toHaveCount(0);
  await transition.check();
  await drawer.getByLabel("数字人形象").selectOption("self");
  await expect(drawer.getByLabel("数字人形象")).toContainText("本人数字人 · 已认证讲师");
  await drawer.getByRole("button", { name: "生成视频和封面" }).click();
  await expect(drawer.getByRole("progressbar")).toBeVisible();
  await drawer.getByRole("radio", { name: "自主上传" }).check();
  await expect(drawer.getByRole("button", { name: /^选择视频与封面/ })).toBeVisible();
});

test("蝉镜云端成片已生成时恢复原任务并显示视频和封面", async ({ page, request }) => {
  let recoveryRequests = 0;
  let newRequests = 0;
  const failed = { ...job, status: "failed", progress: 75, scheme: "framevideo", variant: "agent",
    error: "FrameVideo 本地渲染失败", recoverable: true, video_task_id: "existing-cloud-video" };
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    if (route.request().method() === "POST") {
      newRequests++;
      return route.fulfill({ status: 409 });
    }
    return route.fulfill({ json: { job: recoveryRequests ? { ...job, status: "ready", progress: 100 } : failed } });
  });
  await page.route(`**/api/assets/pixel/${job.id}/recover`, route => {
    expect(route.request().method()).toBe("POST");
    recoveryRequests++;
    return route.fulfill({ status: 202, json: { ...job, status: "queued", progress: 0 } });
  });
  const { drawer } = await openMedia(page, request, false);
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  await expect(drawer.getByText(/existing-cloud-video/)).toBeVisible();
  await expect(drawer.getByRole("button", { name: "提交重新生成" })).toHaveCount(0);
  await drawer.getByRole("button", { name: "恢复已生成视频" }).click();
  await expect(drawer.getByLabel("视频预览")).toHaveAttribute("src", `/api/assets/pixel/${job.id}/video`);
  await expect(drawer.getByRole("checkbox", { name: "3∶4 竖版封面" })).toBeChecked();
  await expect(drawer.getByRole("checkbox", { name: "4∶3 横版封面" })).toBeChecked();
  expect(recoveryRequests).toBe(1);
  expect(newRequests).toBe(0);
});

test("蓝书的公共数字人转场使用本地默认配音", async ({ page, request }) => {
  let submits = 0;
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { job: null } });
    const payload = route.request().postData()!;
    expect(payload).toMatch(/name="scheme"\r\n\r\nlanshu/);
    expect(payload).toMatch(/name="transition_person"\r\n\r\npublic/);
    expect(payload).toMatch(/name="voice"\r\n\r\nfemale/);
    submits++;
    return route.fulfill({ status: 202, json: { ...job, status: "queued", progress: 0 } });
  });
  const { drawer } = await openMedia(page, request, true, { transitionAvailable: true, schemes: [
    { id: "lanshu", name: "蓝书讲解", aspect: "16:9", variants: [
      { id: "notebook", name: "手帐", description: "方格纸与便签" },
    ] },
  ] });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  await drawer.getByRole("checkbox", { name: "使用数字人转场" }).check();
  await expect(drawer.getByText(/右上角圆框.*直到结尾/)).toBeVisible();
  const voice = drawer.getByRole("combobox", { name: "配音" });
  await expect(drawer.getByText(/仅将生成的音频发送给蝉镜做口型同步/)).toBeVisible();
  await expect(voice.getByRole("option")).toHaveText([
    "本地默认男声",
    "本地默认女声",
    "音色克隆（本地 · 本人/参考音频）",
    "MiniMax 声音克隆（请在系统设置配置并启用）",
  ]);
  const male = drawer.getByLabel("试听默认男声");
  await expect(male).toHaveAttribute("src", /\.mp3$/);
  const maleSrc = await male.getAttribute("src");
  await male.evaluate((player: HTMLAudioElement) => player.load());
  await expect.poll(() => male.evaluate((player: HTMLAudioElement) => player.duration)).toBeGreaterThan(5);
  await voice.selectOption("female");
  const female = drawer.getByLabel("试听默认女声");
  await expect(female).toHaveAttribute("src", /\.mp3$/);
  const femaleSrc = await female.getAttribute("src");
  await female.evaluate((player: HTMLAudioElement) => player.load());
  await expect.poll(() => female.evaluate((player: HTMLAudioElement) => player.duration)).toBeGreaterThan(5);
  expect(femaleSrc).not.toBe(maleSrc);
  for (const src of [maleSrc!, femaleSrc!]) {
    const response = await request.get(src);
    expect(response.status()).toBe(200);
    expect(response.headers()["content-type"]).toContain("audio/mpeg");
    expect((await response.body()).length).toBeGreaterThan(1000);
  }
  await drawer.getByRole("button", { name: "生成视频和封面" }).click();
  await expect(drawer.getByRole("progressbar")).toBeVisible();
  expect(submits).toBe(1);
});

test("公共数字人转场可以搭配已保存的本人声音", async ({ page, request }) => {
  await page.route("**/api/assets/pixel/public-avatars", route => route.fulfill({ json: [
    { id: "portrait-male", name: "男讲师", gender: "male", thumbnail: "https://res.chanjing.cc/m.png" },
    { id: "portrait-female", name: "女讲师", gender: "female", thumbnail: "https://res.chanjing.cc/f.png" },
  ] }));
  await page.route("https://res.chanjing.cc/*.png", route => route.fulfill({ status: 404 }));
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { job: null } });
    const payload = route.request().postData()!;
    expect(payload).toMatch(/name="transition_person"\r\n\r\npublic/);
    expect(payload).toMatch(/name="transition_gender"\r\n\r\nfemale/);
    expect(payload).toMatch(/name="public_avatar_id"\r\n\r\nportrait-female/);
    expect(payload).toMatch(/name="voice"\r\n\r\nclone/);
    expect(payload).toMatch(/name="use_saved_reference"\r\n\r\ntrue/);
    return route.fulfill({ status: 202, json: { ...job, status: "queued", progress: 0 } });
  });
  const { drawer } = await openMedia(page, request, true, { transitionAvailable: true, referenceConfigured: true });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  await drawer.getByRole("combobox", { name: "配音" }).selectOption("clone");
  await drawer.getByRole("checkbox", { name: "使用数字人转场" }).check();
  await expect(drawer.getByRole("combobox", { name: "配音" })).toHaveValue("clone");
  await expect(drawer.getByRole("radio", { name: "使用已保存的本人声音" })).toBeChecked();
  await expect(drawer.getByRole("radio", { name: "男讲师" })).toBeVisible();
  await drawer.getByRole("combobox", { name: "公共数字人形象性别" }).selectOption("female");
  await expect(drawer.getByRole("radio", { name: "男讲师" })).toHaveCount(0);
  await drawer.getByRole("radio", { name: "女讲师" }).check();
  await drawer.getByRole("button", { name: "生成视频和封面" }).click();
  await expect(drawer.getByRole("progressbar")).toBeVisible();
});

test("蝉镜数字人选择公共形象时按配音性别展示排重后的人物，且支持不选封面", async ({ page, request }) => {
  await page.route("**/api/assets/pixel/public-avatars", route => route.fulfill({ json: [
    { id: "m1", name: "海城-休闲", gender: "male", thumbnail: "https://res.chanjing.cc/m1.png" },
    { id: "m2", name: "海城", gender: "male", thumbnail: "https://res.chanjing.cc/m2.png" },
    { id: "m3", name: "文昊", gender: "male", thumbnail: "https://res.chanjing.cc/m3.png" },
    { id: "f1", name: "晓洁", gender: "female", thumbnail: "https://res.chanjing.cc/f1.png" },
    { id: "f1", name: "晓洁-气质", gender: "female", thumbnail: "https://res.chanjing.cc/f1.png" },
    { id: "f2", name: "\u200c晓静-休闲", gender: "female", thumbnail: "https://res.chanjing.cc/f2.png" },
  ] }));
  await page.route("https://res.chanjing.cc/*.png", route => route.fulfill({ status: 404 }));
  let submitted = false;
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { job: submitted ? { ...job, status: "ready", progress: 100, cover_ratios: [], cover_source: "none" } : null } });
    const body = route.request().postData()!;
    expect(body).toMatch(/name="scheme"\r\n\r\nframevideo/);
    expect(body).toMatch(/name="voice"\r\n\r\nfemale/);
    expect(body).toMatch(/name="public_avatar_id"\r\n\r\nf2/);
    expect(body).toMatch(/name="cover_ratios"\r\n\r\nnone/);
    submitted = true;
    return route.fulfill({ status: 202, json: { ...job, status: "ready", progress: 100, cover_ratios: [], cover_source: "none" } });
  });
  await page.route(`**/api/assets/pixel/${job.id}/attach`, route => {
    expect(route.request().postDataJSON()).toEqual({ covers: [] });
    return route.fulfill({ json: { ...job, status: "attached", progress: 100, cover: null, covers: [], cover_ratios: [], cover_source: "none" } });
  });
  const { drawer } = await openMedia(page, request, false, {
    schemes: [
      { id: "framevideo", name: "蝉镜数字人 · FrameVideo", aspect: "9:16", variants: [
        { id: "presenter", name: "蝉镜直连口播", description: "公共形象口播", available: true },
      ] },
    ],
  });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  await expect(drawer.getByRole("radio", { name: "海城", exact: true })).toBeVisible();
  await expect(drawer.getByRole("radio", { name: "海城-休闲" })).toHaveCount(0);
  await expect(drawer.getByRole("radio", { name: "文昊", exact: true })).toBeVisible();
  await drawer.getByRole("combobox", { name: "配音" }).selectOption("female");
  await expect(drawer.getByRole("radio", { name: "海城" })).toHaveCount(0);
  await expect(drawer.getByRole("radio", { name: "晓洁", exact: true })).toBeVisible();
  await expect(drawer.getByRole("radio", { name: "晓洁-气质" })).toHaveCount(0);
  await drawer.getByRole("radio", { name: "晓静-休闲", exact: true }).check();
  await drawer.getByRole("checkbox", { name: "3∶4 竖版封面" }).uncheck();
  await drawer.getByRole("checkbox", { name: "4∶3 横版封面" }).uncheck();
  await drawer.getByRole("button", { name: "生成视频", exact: true }).click();
  await expect(drawer.getByRole("button", { name: "生成高清封面" })).toHaveCount(0);
  await expect(drawer.getByText("本次未生成封面，可直接关联视频。")).toBeVisible();
  await drawer.getByRole("button", { name: "仅关联视频", exact: true }).click();
  await expect(drawer.getByRole("status")).toContainText("已关联视频（未附带封面）。");
});

test("已有旧版成片在启用高清封面时自动补生成封面且支持多选比例关联", async ({ page, request }) => {
  let coverRequested = 0;
  let coverReady = false;
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => route.fulfill({ json: {
    job: {
      ...job, status: "ready", progress: 100, cover_ratios: ["portrait", "landscape"],
      cover_source: coverReady ? "image_api" : null,
    },
  } }));
  await page.route(`**/api/assets/pixel/${job.id}/covers`, route => {
    coverRequested += 1;
    coverReady = true;
    return route.fulfill({ status: 202, json: {
      ...job, status: "ready", progress: 100, cover_ratios: ["portrait", "landscape"], cover_source: "image_api",
    } });
  });
  await page.route(`**/api/assets/pixel/${job.id}/attach`, route => {
    expect(route.request().postDataJSON()).toEqual({ covers: ["portrait", "landscape"] });
    return route.fulfill({ json: {
      ...job, status: "attached", progress: 100, cover: "portrait",
      covers: ["portrait", "landscape"], cover_ratios: ["portrait", "landscape"], cover_source: "image_api",
    } });
  });
  const { drawer } = await openMedia(page, request, false, { imageCoverEnabled: true });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  await expect(drawer.getByRole("button", { name: "生成高清封面" })).toHaveCount(0);
  await expect(drawer.getByRole("checkbox", { name: "3∶4 竖版封面" })).toBeChecked();
  await expect(drawer.getByRole("checkbox", { name: "4∶3 横版封面" })).toBeChecked();
  expect(coverRequested).toBe(1);
  await drawer.getByRole("button", { name: "关联视频和所选封面", exact: true }).click();
  await expect(drawer.getByRole("status")).toContainText("已关联视频和 3∶4 竖版封面、4∶3 横版封面。");
});

test("蝉镜数字人支持选择蝉镜本人声音与 MiniMax 声音克隆", async ({ page, request }) => {
  const submittedVoices: string[] = [];
  await page.route(/\/api\/assets\/pixel(?:\?.*)?$/, route => {
    const req = route.request();
    if (req.method() === "GET") return route.fulfill({ json: { job: null } });
    const body = req.postData() || "";
    const match = body.match(/name="voice"\r\n\r\n([^\r\n]+)/);
    if (match) submittedVoices.push(match[1]);
    return route.fulfill({ status: 202, json: { ...job, status: "queued", progress: 0 } });
  });
  await page.route("**/api/assets/pixel/public-avatars", route => route.fulfill({ json: [
    { id: "m-1", name: "文昊", gender: "male", thumbnail: "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" },
    { id: "f-1", name: "林溪", gender: "female", thumbnail: "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" },
  ] }));
  const { drawer } = await openMedia(page, request, false, {
    personalVoice: { id: "C-VoiceClone-1", name: "声韵融合" },
    minimaxAvailable: true,
    minimaxVoiceConfigured: true,
    minimaxVoiceName: "张伟MiniMax",
    schemes: [
      { id: "framevideo", name: "蝉镜数字人 · FrameVideo", aspect: "9:16", variants: [
        { id: "presenter", name: "蝉镜数字人口播", description: "统一口播", available: true },
      ] },
    ],
  });
  await drawer.getByRole("radio", { name: "根据文案生成" }).check();
  const voice = drawer.getByRole("combobox", { name: "配音" });
  await expect(voice.getByRole("option")).toHaveText([
    "蝉镜公共男声",
    "蝉镜公共女声",
    "蝉镜本人声音 · 声韵融合",
    "MiniMax 声音克隆 · 张伟MiniMax",
  ]);
  await voice.selectOption("chanjing_self");
  await expect(drawer.getByRole("combobox", { name: "公共数字人形象性别" })).toBeVisible();
  await voice.selectOption("minimax");
  await expect(drawer.getByText(/音色克隆引擎：MiniMax（speech-2\.8-hd）/)).toBeVisible();
  await expect(drawer.getByRole("radio", { name: /使用默认音色（张伟MiniMax）/ })).toBeChecked();
  await drawer.getByRole("button", { name: "生成视频和封面" }).click();
  expect(submittedVoices).toEqual(["minimax"]);
});
