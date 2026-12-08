import { expect, test, type Page } from "@playwright/test";

async function openFramevideoSettings(page: Page, mockPerson = true, mockVoice = true) {
  await page.route("**/api/auth/me", route => route.fulfill({
    json: { id: "settings-admin", name: "验收管理员", role: "admin", features: [] },
  }));
  await page.route("**/api/ops/nodes", route => route.fulfill({ json: { nodes: [] } }));
  await page.route("**/api/ops/agent/deploy-config", route => route.fulfill({ json: { custom_urls: {} } }));
  if (mockPerson) await page.route("**/api/settings/framevideo/person", route => route.fulfill({ json: { person: null } }));
  if (mockVoice) await page.route("**/api/settings/framevideo/voice", route => route.fulfill({ json: { voice: null } }));
  await page.route("**/api/assets/pixel/config", route => route.fulfill({
    json: { framevideo_runtime_ready: false, chanjing_agent_runtime_ready: false },
  }));
  await page.goto("/#settings");
  await expect(page.getByRole("button", { name: "数字人口播", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "蝉镜数字人", exact: true }).click();
}

test("管理员可统一保存、保留和清除蝉镜数字人与 Agent 凭据", async ({ page }) => {
  let saved = { enabled: false, app_id: "saved-app", secret_key_configured: true };
  let agentSaved = { enabled: false, app_id: "saved-app", secret_key_configured: true };
  const updates: object[] = [];
  await page.route("**/api/settings", route => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      updates.push(body);
      const patch = body.framevideo || {};
      const agentPatch = body.chanjing_agent || {};
      saved = {
        enabled: patch.enabled ?? saved.enabled,
        app_id: patch.app_id ?? saved.app_id,
        secret_key_configured: patch.secret_key === undefined ? saved.secret_key_configured : Boolean(patch.secret_key),
      };
      agentSaved = {
        enabled: agentPatch.enabled ?? agentSaved.enabled,
        app_id: saved.app_id,
        secret_key_configured: saved.secret_key_configured,
      };
    }
    return route.fulfill({ json: { framevideo: saved, chanjing_agent: agentSaved } });
  });
  await openFramevideoSettings(page);

  await expect(page.getByLabel("Agent App ID")).toHaveCount(0);
  await expect(page.getByLabel(/^Agent Secret Key/)).toHaveCount(0);
  const appId = page.getByLabel("App ID", { exact: true });
  const secret = page.getByLabel(/^Secret Key/);
  await expect(appId).toHaveValue("saved-app");
  await expect(secret).toHaveAttribute("type", "password");
  await expect(secret).toHaveValue("");
  await expect(page.getByText("Secret Key · 已配置", { exact: true })).toBeVisible();

  await appId.fill("updated-app");
  await expect(page.getByRole("checkbox", { name: /蝉镜 Agent/ })).toHaveCount(0);
  await page.getByRole("checkbox", { name: "启用蝉镜数字人", exact: true }).check();
  const save = page.getByRole("button", { name: "保存设置", exact: true });
  await save.click();
  await expect.poll(() => updates[0]).toEqual({
    framevideo: { app_id: "updated-app", enabled: true },
    chanjing_agent: { enabled: true },
  });
  await expect(save).toBeEnabled();
  await expect(page.getByText("Secret Key · 已配置", { exact: true })).toBeVisible();

  await secret.fill("replacement-fixture");
  await save.click();
  await expect.poll(() => updates[1]).toEqual({
    framevideo: { app_id: "updated-app", enabled: true, secret_key: "replacement-fixture" },
    chanjing_agent: { enabled: true },
  });
  await expect(secret).toHaveValue("");

  await page.getByRole("button", { name: "清除该组凭证", exact: true }).click();
  await expect.poll(() => updates[2]).toEqual({ framevideo: { secret_key: null } });
  await expect(page.getByText("Secret Key · 未配置", { exact: true })).toBeVisible();
  await expect(appId).toHaveValue("updated-app");
});

test("测试连接使用统一已保存凭据同时验证蝉镜直连和 Agent", async ({ page }) => {
  await page.route("**/api/settings", route => {
    expect(route.request().method()).toBe("GET");
    return route.fulfill({
      json: {
        framevideo: { enabled: true, app_id: "saved-app", secret_key_configured: true },
        chanjing_agent: { enabled: true, app_id: "saved-app", secret_key_configured: true },
      },
    });
  });
  let directChecks = 0;
  let agentChecks = 0;
  await page.route("**/api/settings/framevideo/check", route => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().postDataJSON()).toEqual({});
    directChecks++;
    return directChecks === 1
      ? route.fulfill({ status: 422, json: { detail: "蝉镜凭据验证失败" } })
      : route.fulfill({ json: { ok: true } });
  });
  await page.route("**/api/settings/chanjing-agent/check", route => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().postDataJSON()).toEqual({});
    agentChecks++;
    return route.fulfill({ json: { ok: true } });
  });
  await openFramevideoSettings(page);

  await page.getByLabel("App ID", { exact: true }).fill("unsaved-app");
  await page.getByLabel(/^Secret Key/).fill("unsaved-fixture");
  const check = page.getByRole("button", { name: "测试连接", exact: true });
  await check.click();
  await expect(page.getByRole("alert")).toContainText("开放平台直连失败：蝉镜凭据验证失败");
  await expect(page.getByRole("alert")).toContainText("蝉镜 Agent MCP 正常");

  await check.click();
  await expect(page.getByText("蝉镜连接测试通过（开放平台直连正常 · 蝉镜 Agent MCP 正常）")).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(directChecks).toBe(2);
  expect(agentChecks).toBe(2);
  await expect(page.getByLabel("App ID", { exact: true })).toHaveValue("unsaved-app");
  await expect(page.getByLabel(/^Secret Key/)).toHaveValue("unsaved-fixture");
});

test("本人数字人只允许绑定蝉镜可用形象", async ({ page }) => {
  await page.route("**/api/settings", route => route.fulfill({
    json: { framevideo: { enabled: true, app_id: "saved-app", secret_key_configured: true } },
  }));
  await page.route("**/api/settings/framevideo/person", route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { person: null } });
    expect(route.request().postDataJSON()).toEqual({ person_id: "C-ready", confirmed: true });
    return route.fulfill({ json: { person: { id: "C-ready", name: "完成认证的讲师" } } });
  });
  await page.route("**/api/settings/framevideo/person/catalog?*", route => route.fulfill({ json: {
    people: [
      { id: "C-pending", name: "制作中的讲师", status: 1, ready: false },
      { id: "C-ready", name: "完成认证的讲师", status: 2, ready: true },
    ], has_more: false,
  } }));
  await openFramevideoSettings(page, false);
  await expect(page.getByRole("link", { name: "前往蝉镜官方办理" })).toHaveAttribute("href", "https://www.chanjing.cc/");
  await page.getByRole("button", { name: "查询蝉镜认证状态" }).click();
  const picker = page.getByLabel("蝉镜主站形象");
  await expect(picker.getByRole("option", { name: /制作中的讲师/ })).toBeDisabled();
  await picker.selectOption("C-ready");
  const bind = page.getByRole("button", { name: "绑定本人形象" });
  await expect(bind).toBeDisabled();
  await page.getByRole("checkbox", { name: /我确认这是本人/ }).check();
  await bind.click();
  await expect(page.getByText("已绑定本人形象：完成认证的讲师")).toBeVisible();
});

test("蝉镜本人声音与 MiniMax 声音克隆可在系统设置中查询与配置", async ({ page }) => {
  let settingsData: Record<string, any> = {
    framevideo: { enabled: true, app_id: "saved-app", secret_key_configured: true },
    minimax_tts: { enabled: false, base_url: "https://api.minimaxi.com/v1", model: "speech-2.8-hd", api_key_configured: false },
  };
  await page.route("**/api/settings", route => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      if (body.minimax_tts) {
        settingsData = {
          ...settingsData,
          minimax_tts: {
            ...settingsData.minimax_tts,
            ...body.minimax_tts,
            api_key_configured: body.minimax_tts.api_key === null ? false : Boolean(body.minimax_tts.api_key || settingsData.minimax_tts.api_key_configured),
          },
        };
      }
    }
    return route.fulfill({ json: settingsData });
  });
  await page.route("**/api/settings/framevideo/voice", route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { voice: null } });
    expect(route.request().postDataJSON()).toEqual({ voice_id: "C-VoiceClone-1", confirmed: true });
    return route.fulfill({ json: { voice: { id: "C-VoiceClone-1", name: "声韵融合" } } });
  });
  await page.route("**/api/settings/framevideo/voice/catalog?*", route => route.fulfill({ json: {
    voices: [{ id: "C-VoiceClone-1", name: "声韵融合", status: 2, ready: true }],
    has_more: false,
  } }));
  await page.route("**/api/settings/minimax-tts/check", route => route.fulfill({ json: {
    ok: true,
    cloned_voices: [{ voice_id: "mm_voice_01", voice_name: "张伟MiniMax声" }],
  } }));

  await openFramevideoSettings(page, true, false);
  await page.getByRole("button", { name: "查询蝉镜定制音色" }).click();
  await page.getByLabel("蝉镜主站定制音色").selectOption("C-VoiceClone-1");
  await page.getByRole("checkbox", { name: /我确认这是本人在蝉镜完成授权克隆的声音/ }).check();
  await page.getByRole("button", { name: "绑定蝉镜本人声音" }).click();
  await expect(page.getByText("已绑定蝉镜本人声音：声韵融合")).toBeVisible();

  await page.getByRole("button", { name: "MiniMax 声音克隆", exact: true }).click();
  await page.getByLabel(/^API Key/).fill("sk-minimax-demo-123");
  await page.getByRole("checkbox", { name: /启用 MiniMax 声音克隆/ }).check();
  await page.getByRole("button", { name: "保存设置" }).click();
  await expect(page.getByText(/API Key · 已配置/)).toBeVisible();

  await page.getByRole("button", { name: "测试连接并读取已有音色" }).click();
  await expect(page.getByText(/共读取到 1 个可用音色/)).toBeVisible();
  await page.getByRole("button", { name: /使用：张伟MiniMax声/ }).click();
  await expect(page.getByText(/当前默认 MiniMax 音色：张伟MiniMax声/)).toBeVisible();
});
