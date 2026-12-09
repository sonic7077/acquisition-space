import { expect, test } from '@playwright/test';

test('素材写手只按作品选择有权限的有效需求', async ({ page, request }) => {
  await request.post('/api/auth/login', { data: { username: 'admin', password: 'admin' } });
  const team = await (await request.post('/api/teams', { data: { name: '素材线索验收组' } })).json();
  const first = await (await request.post('/api/ips', { data: { team_id: team.id, name: '素材线索甲' } })).json();
  const second = await (await request.post('/api/ips', { data: { team_id: team.id, name: '素材线索乙' } })).json();
  const material = await (await request.post('/api/records/materials', {
    data: { title: '跨 IP 线索验证素材', body: '家庭保障咨询' },
  })).json();
  async function createLead(ipId: string, body: string) {
    const response = await request.post('/api/records/leads', {
      data: { ip_id: ipId, material_id: material.id, work_title: material.title, title: '保险咨询', contactable: false, body },
    });
    expect(response.ok()).toBeTruthy();
    return response.json();
  }
  const lead = await createLead(first.id, '保险一年多少钱？');
  const other = await createLead(second.id, '给父母买保险怎么选？');

  const writer = await (await request.post('/api/writers/generate', { data: {
    ip_id: first.id, name: '需求改写测试', industry: '保险',
    answers: ['顾问','家庭','咨询','待核实','预算','不承诺','无','直说','无','你','1000','抖音'],
  } })).json();
  await page.goto('/#materials');
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole('button', { name: '进入工作台' }).click();
  await page.getByRole('row').filter({ hasText: material.title }).getByRole('button', { name: '调用写手' }).click();
  const modal = page.getByRole('dialog', { name: '素材调用写手' });
  await expect(modal.getByLabel('调用目标IP', { exact: true })).toHaveCount(0);
  await modal.getByLabel('选择写手').selectOption(writer.id);
  await modal.getByLabel('对标逐字稿').fill('买保险之前，先理清家里现有的保障。');
  const demand = modal.getByLabel('关联需求', { exact: true });
  await expect(demand.locator(`option[value="${lead.id}"]`)).toHaveText(/^[^·]+ · 保险一年多少钱？$/);
  await expect(demand.locator(`option[value="${other.id}"]`)).toHaveCount(1);
  await demand.selectOption(lead.id);
  const requestSent = page.waitForRequest(r => r.url().endsWith(`/materials/${material.id}/writing/context`));
  await modal.getByRole('button', { name: '预览上下文' }).click();
  const payload = (await requestSent).postDataJSON();
  expect(payload).toMatchObject({ need_id: lead.id, writer_id: writer.id });
  expect(payload).not.toHaveProperty('ip_id');
  await expect(modal.getByLabel('素材写手提示包')).toContainText('保险一年多少钱？');
});

test('素材写手只列当前作品的有效需求，审稿改编仍可查看原作品评论', async ({ page, request }) => {
  await request.post('/api/auth/login', { data: { username: 'admin', password: 'admin' } });
  async function create(path: string, data: Record<string, unknown>) {
    const response = await request.post('/api' + path, { data });
    expect(response.ok()).toBeTruthy();
    return response.json();
  }
  const team = await create('/teams', { name: '作品评论验收组' });
  const ip = await create('/ips', { name: '作品评论验收IP', team_id: team.id });
  const author = await create('/records/authors', { ip_id: ip.id, title: '同一保险博主', platform: '抖音' });
  const first = await create('/records/materials', {
    ip_id: ip.id, author_id: author.id, title: '家庭保障预算', platform: '抖音',
    source: 'https://www.douyin.com/video/101',
  });
  const second = await create('/records/materials', {
    ip_id: ip.id, author_id: author.id, title: '家庭医疗规划', platform: '抖音',
    source: 'https://www.douyin.com/video/102',
  });
  const budget = await create('/records/leads', { ip_id: ip.id, material_id: first.id, title: '预算评论用户', body: '家庭保障先列多少预算？' });
  const medical = await create('/records/leads', { ip_id: ip.id, material_id: second.id, title: '医疗评论用户', body: '医疗险的免赔额怎么理解？' });
  const ordinary = await create('/records/leads', { ip_id: ip.id, material_id: first.id, title: '普通评论用户', body: '讲得很好，支持！' });
  const independent = await create('/records/leads', { ip_id: ip.id, title: '独立咨询', body: '可以发一份投保清单吗？' });
  const draft = await create(`/materials/${first.id}/adopt`, {});

  await page.goto('/');
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole('button', { name: '进入工作台' }).click();
  await page.getByRole('button', { name: '选题库', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '素材调用写手' });
  const demand = dialog.getByLabel('关联需求', { exact: true });
  await page.getByRole('row').filter({ hasText: first.title }).getByRole('button', { name: '调用写手' }).click();
  await expect(demand.locator(`option[value="${budget.id}"]`)).toContainText('家庭保障先列多少预算？');
  for (const lead of [medical, ordinary, independent]) {
    await expect(demand.locator(`option[value="${lead.id}"]`)).toHaveCount(0);
  }
  await expect(dialog.getByRole('region', { name: '原作品评论' })).toHaveCount(0);
  await demand.selectOption(budget.id);
  await dialog.getByRole('button', { name: '关闭' }).click();

  await page.getByRole('row').filter({ hasText: second.title }).getByRole('button', { name: '调用写手' }).click();
  await expect(demand.locator(`option[value="${medical.id}"]`)).toContainText('医疗险的免赔额怎么理解？');
  await expect(demand.locator(`option[value="${budget.id}"]`)).toHaveCount(0);
  await expect(demand).toHaveValue('');
  await dialog.getByRole('button', { name: '关闭' }).click();

  await page.getByRole('button', { name: '审稿', exact: true }).click();
  await page.locator('.draft-item').filter({ has: page.getByText(draft.title, { exact: true }) }).click();
  await page.getByRole('button', { name: '适配改写' }).click();
  const rewrite = page.getByRole('dialog', { name: '适配改写' });
  const rewriteComments = rewrite.getByRole('region', { name: '原作品评论' });
  await expect(rewriteComments.getByRole('link', { name: '查看原作品' })).toHaveAttribute('href', first.source);
  await expect(rewriteComments.getByRole('checkbox', { name: /家庭保障先列多少预算/ })).toBeVisible();
  await expect(rewriteComments.getByRole('checkbox', { name: /医疗险的免赔额/ })).toHaveCount(0);
});
