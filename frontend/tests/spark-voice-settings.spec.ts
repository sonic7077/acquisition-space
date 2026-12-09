import { expect, test, type Page } from "@playwright/test";

async function openVoiceSettings(page: Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();
  await page.getByRole("button", { name: "系统设置", exact: true }).click();
  await page.getByRole("button", { name: "像素视频", exact: true }).click();
}

test("管理员上传本人参考音频，保存后可重新读取状态并删除", async ({ page }) => {
  let configured = false;
  let saves = 0;
  await page.route("**/api/settings/pixel-voice", async route => {
    const request = route.request();
    if (request.method() === "PUT") {
      const body = request.postData()!;
      expect(body).toContain('name="reference_audio"; filename="我的录音.wav"');
      expect(body).toMatch(/name="authorized"\r\n\r\ntrue/);
      expect(body).toMatch(/name="reference_text"\r\n\r\n请听我的声音。/);
      saves++;
      if (saves === 1) {
        await route.fulfill({ status: 422, json: { detail: "请检查参考音频" } });
        return;
      }
      configured = true;
    }
    if (request.method() === "DELETE") configured = false;
    await route.fulfill({ json: { configured } });
  });
  await openVoiceSettings(page);
  const section = page.getByRole("region", { name: "本人音频" });
  await expect(section.getByText("未保存本人音频", { exact: true })).toBeVisible();
  await section.getByLabel("上传本人音频").setInputFiles({
    name: "我的录音.wav",
    mimeType: "audio/wav",
    buffer: Buffer.from("audio-settings-test"),
  });
  await section.getByLabel("参考音频原文（可选）").fill("请听我的声音。");
  const save = section.getByRole("button", { name: "保存本人音频" });
  await expect(save).toBeDisabled();
  await section.getByRole("checkbox", { name: /这是本人录音/ }).check();
  await save.click();
  await expect(section.getByRole("alert")).toHaveText("请检查参考音频");
  await expect(section.getByLabel("参考音频原文（可选）")).toHaveValue("请听我的声音。");
  await save.click();
  await expect(section.getByText("已保存本人音频", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "AI模型", exact: true }).click();
  await page.getByRole("button", { name: "像素视频", exact: true }).click();
  await expect(section.getByText("已保存本人音频", { exact: true })).toBeVisible();
  await section.getByRole("button", { name: "删除本人音频", exact: true }).click();
  const confirmation = page.getByRole("dialog", { name: "删除本人音频" });
  await confirmation.getByRole("button", { name: "取消" }).click();
  await expect(section.getByText("已保存本人音频", { exact: true })).toBeVisible();
  await section.getByRole("button", { name: "删除本人音频", exact: true }).click();
  await confirmation.getByRole("button", { name: "确认删除" }).click();
  await expect(section.getByText("未保存本人音频", { exact: true })).toBeVisible();
});

test("返回或刷新时显示已保存录音的授权，替换时重新确认", async ({ page }) => {
  let replacements = 0;
  await page.route("**/api/settings/pixel-voice", async route => {
    const request = route.request();
    if (request.method() === "PUT") {
      expect(request.postData()).toContain('name="reference_audio"; filename="新录音.wav"');
      expect(request.postData()).toMatch(/name="authorized"\r\n\r\ntrue/);
      replacements++;
    }
    await route.fulfill({ json: { configured: true } });
  });
  await openVoiceSettings(page);
  const section = page.getByRole("region", { name: "本人音频" });
  const consent = section.getByRole("checkbox", { name: /这是本人录音/ });
  const save = section.getByRole("button", { name: "保存本人音频", exact: true });

  await page.getByRole("button", { name: "AI模型", exact: true }).click();
  await page.getByRole("button", { name: "像素视频", exact: true }).click();
  await expect(section.getByText("已保存本人音频", { exact: true })).toBeVisible();
  await expect(section.getByText(/已授权.*配音/)).toBeVisible();
  await expect(consent).toHaveCount(0);
  await expect(save).toHaveCount(0);

  await page.reload();
  await page.getByRole("button", { name: "像素视频", exact: true }).click();
  await expect(section.getByText("已保存本人音频", { exact: true })).toBeVisible();
  await expect(section.getByText(/已授权.*配音/)).toBeVisible();
  await expect(consent).toHaveCount(0);

  const upload = section.getByLabel("上传本人音频");
  await upload.setInputFiles({
    name: "新录音.wav",
    mimeType: "audio/wav",
    buffer: Buffer.from("replacement-audio-test"),
  });
  await expect(section.getByText("已保存本人音频", { exact: true })).toBeVisible();
  await expect(consent).not.toBeChecked();
  await expect(save).toBeDisabled();
  expect(replacements).toBe(0);
  await consent.check();
  await save.click();
  await expect.poll(() => replacements).toBe(1);
  await expect(consent).toHaveCount(0);
  await expect(section.getByText(/已授权.*配音/)).toBeVisible();
});

test.describe("浏览器麦克风", () => {
  test("本人参考录音可结束试听，取消和离开设置释放麦克风", async ({ page }) => {
    let configured = false;
    await page.route("**/api/settings/pixel-voice", async route => {
      const request = route.request();
      if (request.method() === "PUT") {
        expect(request.postData()).toContain('name="reference_audio"; filename="本人录音.webm"');
        configured = true;
      }
      await route.fulfill({ json: { configured } });
    });
    await page.addInitScript(() => {
      // Feed the native recorder a deterministic track without opening the host microphone.
      const contexts = new WeakMap<MediaStreamTrack, AudioContext>();
      const stop = MediaStreamTrack.prototype.stop;
      window.sessionStorage.setItem("stopped_microphones", "0");
      MediaStreamTrack.prototype.stop = function () {
        stop.call(this);
        const context = contexts.get(this);
        if (!context) return;
        const count = Number(window.sessionStorage.getItem("stopped_microphones"));
        window.sessionStorage.setItem("stopped_microphones", (count + 1).toString());
        void context.close();
      };
      navigator.mediaDevices.getUserMedia = async () => {
        const context = new AudioContext();
        const destination = context.createMediaStreamDestination();
        const oscillator = context.createOscillator();
        oscillator.connect(destination);
        await context.resume();
        oscillator.start();
        contexts.set(destination.stream.getAudioTracks()[0], context);
        return destination.stream;
      };
    });
    await openVoiceSettings(page);
    const section = page.getByRole("region", { name: "本人音频" });
    const start = section.getByRole("button", { name: "开始录音" });
    const stop = section.getByRole("button", { name: "结束录音" });
    const preview = section.locator("audio");
    const microphonesStopped = () => page.evaluate(() => window.sessionStorage.getItem("stopped_microphones"));
    await start.click();
    await expect(stop).toBeVisible();
    await section.getByRole("button", { name: "取消录音" }).click();
    await expect(preview).toHaveCount(0);
    await expect.poll(microphonesStopped).toBe("1");

    await start.click();
    await expect(stop).toBeVisible();
    await stop.click();
    await expect(preview).toHaveAttribute("src", /^blob:/);
    await expect.poll(microphonesStopped).toBe("2");
    await section.getByRole("checkbox", { name: /这是本人录音/ }).check();
    await section.getByRole("button", { name: "保存本人音频" }).click();
    await expect(section.getByText("已保存本人音频", { exact: true })).toBeVisible();

    await start.click();
    await expect(stop).toBeVisible();
    await page.getByRole("button", { name: "AI模型", exact: true }).click();
    await expect(section).toHaveCount(0);
    await expect.poll(microphonesStopped).toBe("3");
  });
});
