import { test, expect } from "@playwright/test";

test("工作台平行系统卡片入口、CRM全流程、微信归纳入7-客户档案及双系统切换", async ({ page }) => {
  test.setTimeout(90000);
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole("button", { name: "进入工作台" }).click();

  // 1. Workbench shows both parallel system entry cards
  await expect(page.getByTestId("entry-card-acquisition")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("entry-card-crm")).toBeVisible();
  await expect(page.getByTestId("entry-card-crm")).toContainText("客户关系管理系统（CRM）");

  // 2. Click CRM entry card -> enters parallel CRM system with CRM sidebar navigation
  await page.getByTestId("entry-card-crm").getByRole("button", { name: /进入客户管理系统/ }).click();
  await expect(page.getByRole("heading", { name: "客户看板" })).toBeVisible();
  await expect(page.getByRole("button", { name: "客户档案与跟进", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "微信与 WorkBuddy 同步", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "知识库", exact: true })).toBeVisible();

  // 3. Go to WeChat / WorkBuddy sync page, verify simplified 3-step flow, and paste a WeChat chat
  await page.getByRole("button", { name: "微信与 WorkBuddy 同步", exact: true }).click();
  await expect(page.getByText(/第 1 步：一键安装微信 4\.x 导出技能到本机 WorkBuddy/)).toBeVisible();
  await expect(page.getByText(/第 2 步：设定导出目录与范围/)).toBeVisible();
  await expect(page.getByText(/第 3 步：一键实时读取文件夹/)).toBeVisible();
  await expect(page.getByTestId("wb-pick-dir-btn")).toBeVisible();
  await expect(page.getByTestId("wb-run-command-btn")).toBeVisible();
  await page.getByText(/展开快速粘贴单段聊天记录/).click();
  await page.getByRole("button", { name: /生成个人同步密钥|重置同步密钥/ }).click();
  await expect(page.getByText(/crmwx_/)).toBeVisible();

  await page.getByPlaceholder("客户微信名称（必填，如：张敏）").fill("陈女士_抖音");
  await page.getByPlaceholder("微信标签（如：抖音,重疾）").fill("抖音,百万医疗");
  await page
    .getByPlaceholder(/粘贴微信聊天记录正文/)
    .fill("[2026-12-19 20:10] 陈女士_抖音: 你好，从抖音加的你，想给一家三口买百万医疗和重疾险，老公去年体检查出甲状腺结节3级，预算1万左右。");
  await page.getByRole("button", { name: /立即归纳并写入知识库/ }).click();
  await expect(page.getByText(/7-客户档案\/陈女士_抖音/)).toBeVisible({ timeout: 15000 });

  // 4. Approve in AI Review Inbox
  await page.getByRole("button", { name: "AI 检阅审批", exact: true }).click();
  await expect(page.getByText("陈女士_抖音", { exact: true })).toBeVisible({ timeout: 10000 });
  await page.getByRole("button", { name: /采纳并更新客户档案/ }).first().click();

  // 5. Open CRM Customers 360 view and verify customer + tabs
  await page.getByRole("button", { name: "客户档案与跟进", exact: true }).click();
  await expect(page.getByRole("heading", { name: "陈女士_抖音" })).toBeVisible({ timeout: 10000 });
  await page.getByRole("button", { name: /产品智能推荐与方案/ }).click();
  await page.getByRole("button", { name: /AI 智能匹配产品并出方案/ }).click();
  await expect(page.getByText(/家庭保障配置建议方案/).first()).toBeVisible({ timeout: 15000 });

  // 6. Verify Shared Knowledge Base ends with `7-客户档案` containing `陈女士_抖音`
  await page.getByRole("button", { name: "知识库", exact: true }).click();
  const tree = page.getByRole("navigation", { name: "知识库目录" });
  await expect(tree).toContainText("7-客户档案");
  await expect(tree).toContainText("陈女士_抖音");
  await tree.getByRole("button", { name: "目录 7-客户档案/陈女士_抖音", exact: true }).click();
  await expect(page.getByText("7-客户档案 · 获客空间与客户关系管理系统（CRM）共享主目录")).toBeVisible();
  await expect(page.getByRole("table")).toContainText("陈女士_抖音-微信沟通归纳");

  // 7. Switch back to Acquisition System via top parallel switcher
  await page.getByRole("tablist", { name: "平行系统切换" }).getByRole("tab", { name: "获客系统" }).click();
  await expect(page.getByRole("button", { name: "选题库", exact: true })).toBeVisible();
});
