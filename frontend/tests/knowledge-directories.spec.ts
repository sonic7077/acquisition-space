import {test,expect} from '@playwright/test';

test('知识目录树、强制末级导入、预览目的地、目录移动与检索',async({page,request})=>{
  await request.post('/api/auth/login',{data:{username:'admin',password:'admin'}});
  await page.route('**/api/ips', route => route.fulfill({json:[]}));
  await page.goto('/');await page.getByLabel("用户名").fill("admin");await page.getByLabel("密码",{exact:true}).fill("admin");await page.getByRole('button',{name:'进入工作台'}).click();await page.getByRole('button',{name:'知识库',exact:true}).click();
  await expect(page.getByLabel('目标IP',{exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'上传文件 / ZIP',exact:true})).toBeDisabled();
  const tree=page.getByRole('navigation',{name:'知识库目录'});
  await expect(tree).toContainText('2-产品库');
  await expect(tree).toContainText('5-方法论库');
  await tree.getByRole('button',{name:/^2-产品库/}).click();
  await expect(page.getByLabel('导入末级目录',{exact:true})).toHaveValue('');
  await tree.getByRole('button',{name:/^重疾险/}).click();
  await expect(page.getByLabel('导入末级目录',{exact:true})).toHaveValue('');
  await expect(page.getByRole('button',{name:'上传知识库目录',exact:true})).toBeDisabled();
  await page.getByRole('button',{name:'目录 2-产品库/重疾险/长期/终身重疾险',exact:true}).click();
  await expect(page.getByLabel('导入末级目录',{exact:true})).toHaveValue('product-critical-long-term');
  await expect(page.getByRole('button',{name:'上传文件 / ZIP',exact:true})).toBeEnabled();
  const chooser=page.waitForEvent('filechooser');await page.getByRole('button',{name:'上传文件 / ZIP',exact:true}).click();
  const previewRequest=page.waitForRequest(r=>r.url().endsWith('/api/knowledge/preview'));
  await(await chooser).setFiles({name:'保障说明.md',mimeType:'text/markdown',buffer:Buffer.from('重疾险保障责任必须核对实际合同条款。')});
  expect((await previewRequest).postData()).not.toContain('name="ip_id"');
  const modal=page.getByRole('dialog',{name:'确认知识库导入'});
  await expect(modal).toContainText('2-产品库/重疾险/长期/终身重疾险');
  await expect(modal).not.toContainText('所属IP');
  await modal.getByRole('button',{name:'确认导入',exact:true}).click();
  await expect(page.getByRole('dialog')).not.toBeVisible();
  await expect(page.getByRole('table').getByText('保障说明',{exact:true})).toBeVisible();
  await expect(page.getByRole('columnheader',{name:'IP',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'查看内容',exact:true}).click();
  await page.getByRole('button',{name:'核验通过',exact:true}).click();
  await page.getByRole('button',{name:'查看内容',exact:true}).click();
  await page.getByLabel('调整归档末级目录',{exact:true}).selectOption('product-life-increasing');
  await page.getByRole('button',{name:'更新归档目录',exact:true}).click();
  await expect(page.getByRole('dialog')).toContainText('归档目录：2-产品库/终身寿险/增额终身寿险');
  await expect(page.getByRole('dialog').getByText('已核验',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'关闭',exact:true}).click();
  await expect(page.getByRole('table').getByText('保障说明',{exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'目录 2-产品库/终身寿险/增额终身寿险',exact:true}).click();
  await expect(page.getByRole('table').getByText('保障说明',{exact:true})).toBeVisible();
  await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:'/tmp/acquisition-knowledge-directories.png',fullPage:true});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  expect((await page.locator('.kb-directory-tree').boundingBox())!.width).toBeGreaterThan(250);
  await page.screenshot({path:'/tmp/acquisition-knowledge-directories-mobile.png',fullPage:true});
});

test('自定义增减知识库目录并支持单条与批量转移已导入文件目录', async ({ page, request }) => {
  await request.post('/api/auth/login', { data: { username: 'admin', password: 'admin' } });
  const team = await (await request.post('/api/teams', { data: { name: '自定义目录验收组' } })).json();
  const uname = `kb_custom_${Date.now()}`;
  await request.post('/api/users', {
    data: { username: uname, password: 'Password123!', name: '目录体验官', role: 'leader', team_id: team.id },
  });

  await page.goto('/');
  await page.getByLabel('用户名').fill(uname);
  await page.getByLabel('密码', { exact: true }).fill('Password123!');
  await page.getByRole('button', { name: '进入工作台' }).click();
  await page.getByRole('button', { name: '知识库', exact: true }).click();

  const tree = page.getByRole('navigation', { name: '知识库目录' });

  // 1. Add a custom sub-directory under 2-产品库
  await tree.getByRole('button', { name: '新建目录', exact: true }).click();
  const addDlg = page.getByRole('dialog', { name: '新建知识库目录' });
  await addDlg.getByLabel('上级目录', { exact: true }).selectOption('products');
  await addDlg.getByLabel('目录名称', { exact: true }).fill('宠物主粮');
  await addDlg.getByRole('button', { name: '确认新建', exact: true }).click();
  await expect(page.getByRole('button', { name: '目录 2-产品库/宠物主粮', exact: true })).toBeVisible();

  // 2. Import 2 files into the newly created custom directory
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: '上传文件 / ZIP', exact: true }).click();
  await (await chooser).setFiles([
    { name: '猫粮配料指南.md', mimeType: 'text/markdown', buffer: Buffer.from('猫粮配料表前三位优先鲜肉。') },
    { name: '幼犬喂养手册.md', mimeType: 'text/markdown', buffer: Buffer.from('幼犬少食多餐防软便。') },
  ]);
  await page.getByRole('dialog', { name: '确认知识库导入' }).getByRole('button', { name: '确认导入', exact: true }).click();
  await expect(page.getByRole('table').getByText('猫粮配料指南', { exact: true })).toBeVisible();
  await expect(page.getByRole('table').getByText('幼犬喂养手册', { exact: true })).toBeVisible();

  // 3. Direct row transfer: move 猫粮配料指南 to 5-方法论库/服务交付
  const row1 = page.getByRole('row', { name: /猫粮配料指南/ });
  await row1.getByRole('button', { name: '转移目录', exact: true }).click();
  const moveDlg = page.getByRole('dialog', { name: '转移知识目录' });
  await moveDlg.getByLabel('目标末级目录', { exact: true }).selectOption('methods-service');
  await moveDlg.getByRole('button', { name: '确认转移', exact: true }).click();
  await expect(page.getByRole('table').getByText('猫粮配料指南', { exact: true })).toHaveCount(0);

  // 4. Delete custom directory 2-产品库/宠物主粮 (still has 幼犬喂养手册) -> transfer remaining file & delete
  await tree.getByRole('button', { name: '目录 2-产品库/宠物主粮', exact: true }).hover();
  await tree.getByRole('button', { name: '删除目录 宠物主粮', exact: true }).click();
  const delDlg = page.getByRole('dialog', { name: '删除知识库目录' });
  await expect(delDlg).toContainText('共有 1 份已导入资料');
  await delDlg.getByLabel('资料转移目标目录', { exact: true }).selectOption('methods-service');
  await delDlg.getByRole('button', { name: '转移资料并删除目录', exact: true }).click();
  await expect(page.getByRole('button', { name: '目录 2-产品库/宠物主粮', exact: true })).toHaveCount(0);
  await expect(page.getByRole('table').getByText('猫粮配料指南', { exact: true })).toBeVisible();
  await expect(page.getByRole('table').getByText('幼犬喂养手册', { exact: true })).toBeVisible();

  // 5. Batch transfer both files from 5-方法论库/服务交付 to 4-素材案例库/客户案例
  await page.getByLabel('全选当前页可转移资料', { exact: true }).check();
  await page.getByRole('button', { name: '批量转移目录', exact: true }).click();
  const batchDlg = page.getByRole('dialog', { name: '转移知识目录' });
  await batchDlg.getByLabel('目标末级目录', { exact: true }).selectOption('cases-customers');
  await batchDlg.getByRole('button', { name: '确认转移', exact: true }).click();
  await page.getByRole('button', { name: '目录 4-素材案例库/客户案例', exact: true }).click();
  await expect(page.getByRole('table').getByText('猫粮配料指南', { exact: true })).toBeVisible();
  await expect(page.getByRole('table').getByText('幼犬喂养手册', { exact: true })).toBeVisible();
});

