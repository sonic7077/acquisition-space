import { test, expect, type Page } from '@playwright/test';

test('选题库提交有界采集、展示视频作者和研究评论、管理员配置TikHub', async ({page, request}) => {
  const errors: string[]=[]; page.on('pageerror', e=>errors.push(e.message));
  await request.post('/api/auth/login',{data:{username:'admin',password:'admin'}});
  const team=await (await request.post('/api/teams',{data:{name:'采集验收组'}})).json();
  const ip=await (await request.post('/api/ips',{data:{name:'采集验收IP',team_id:team.id}})).json();
  let submitted: any;
  await page.route('**/api/collection/status',r=>r.fulfill({json:{configured:true,enabled:true,daily_budget:100,today_calls:3,feishu_enabled:false}}));
  await page.route('**/api/collection/runs',r=>r.fulfill({json:[]}));
  await page.route('**/api/collection/search',async r=>{submitted=r.request().postDataJSON();await r.fulfill({json:{id:'preview-run',status:'queued'}})});
  await page.route('**/api/records/materials',r=>r.fulfill({json:[
    {id:'test-work',ip_id:ip.id,title:'先问清楚服务范围',collected_at:'2026-12-04T00:00:00Z',body:'原视频描述',platform_id:'v1',author_id:'test-author',author:'样例博主',likes:500,duration:45,comments_count:2,collected_comments:1,source_type:'tikhub',eligible:true,source:'https://www.douyin.com/video/v1',status:'new',keyword:'咨询服务',transcript_status:'completed',transcript_feishu_status:'synced',feishu_synced_at:'2026-12-05T00:00:00Z'},
    {id:'unsynced-work',ip_id:ip.id,title:'逐字稿等待回写',collected_at:'2026-12-05T00:00:00Z',transcript_status:'completed',transcript_feishu_status:'pending',feishu_synced_at:'2026-12-05T00:00:00Z'},
    {id:'image-work',ip_id:ip.id,title:'图文作品已入表',feishu_synced_at:'2026-12-05T00:00:00Z'},
  ]}));
  await page.route('**/api/records/authors',r=>r.fulfill({json:[{id:'test-author',ip_id:ip.id,title:'样例博主',followers:6000,sample_count:1,platform_id:'u1',source_type:'tikhub'}]}));
  await page.route('**/api/records/leads',r=>r.fulfill({json:[{id:'test-comment',ip_id:ip.id,title:'评论用户',body:'请问多少钱？',work_title:'先问清楚服务范围',source_type:'platform_comment',contactable:false,intent:'问价格',material_id:'test-work'}]}));
  await page.goto('/');await page.getByLabel("用户名").fill("admin");await page.getByLabel("密码",{exact:true}).fill("admin");await page.getByRole('button',{name:'进入工作台'}).click();
  await page.getByRole('button',{name:'选题库',exact:true}).click();
  await expect(page.getByRole('heading',{name:'按关键词找对标内容'})).toBeVisible();
  const cards = page.locator('.card-head h2');
  await expect(cards.nth(0)).toHaveText('按关键词找对标内容');
  await expect(cards.nth(1)).toHaveText('爆款素材');
  await expect(page.getByRole('button',{name:'关键词搜索',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'同步到飞书',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'手工新增素材',exact:true})).toBeVisible();
  await expect(page.getByRole('row',{name:/先问清楚服务范围/}).locator('.topic-actions')).toHaveText('调用写手不要已同步数据复盘');
  await expect(page.getByRole('row',{name:/逐字稿等待回写/}).getByText('同步中',{exact:true})).toBeVisible();
  await expect(page.getByRole('row',{name:/图文作品已入表/}).getByText('已同步',{exact:true})).toBeVisible();
  const workRow = page.getByRole('row', { name: /先问清楚服务范围/ });
  await expect(page.getByRole('row').nth(1)).toContainText('逐字稿等待回写');
  await expect(page.getByRole('row', { name: /图文作品已入表/ }).getByRole('button', { name: '数据复盘' })).toHaveCount(0);
  await page.route('**/api/reports?material_id=test-work', route => route.fulfill({ json: {
    material: { id: 'test-work', title: '先问清楚服务范围', transcript: '素材复盘逐字稿' }, metrics: [], sections: [],
  }}));
  await workRow.getByRole('button', { name: '数据复盘' }).click();
  await expect(page).toHaveURL(/#reports\?material=test-work/);
  await expect(page.getByRole('heading', { name: '先问清楚服务范围' })).toBeVisible();
  await expect(page.getByLabel('目标IP', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: '返回选题库' }).click();
  await expect(page.getByRole('button',{name:'采集评论',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'全部',exact:true})).toHaveClass(/active/);
  await page.getByLabel('搜索关键词').fill('咨询服务');
  const searchCard = page.locator('section.card').filter({has:page.getByRole('heading',{name:'按关键词找对标内容',exact:true})});
  await expect(searchCard).not.toContainText(/TikHub/i);
  await page.getByLabel('视频号',{exact:true}).check();
  await expect(page.getByLabel('归属IP（可选）',{exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'搜索并自动入库',exact:true}).click();
  await expect.poll(()=>submitted?.keywords).toBe('咨询服务');
  expect(submitted.platforms).toEqual(['douyin','xiaohongshu','wechat_channels']);
  expect(submitted.comment_pages).toBeGreaterThan(0);
  expect(submitted.ip_id).toBeUndefined(); expect(submitted.pages).toBeLessThanOrEqual(5);
  await expect(page.getByText('先问清楚服务范围',{exact:true})).toBeVisible();
  await expect(page.getByText('样例博主',{exact:true})).toBeVisible();
  const sourceKeyword = page.getByRole('row').filter({hasText:'先问清楚服务范围'}).getByText('咨询服务',{exact:true});
  await expect(sourceKeyword).toHaveCSS('font-weight','700');
  await expect(sourceKeyword).toHaveCSS('background-color','rgb(255, 240, 184)');
  await page.screenshot({path:'/tmp/acquisition-topics.png',fullPage:true});
  await page.getByRole('button',{name:'对标博主',exact:true}).click();
  await expect(page.getByText('样例博主',{exact:true})).toBeVisible();
  await expect(page.getByText('平台ID：u1')).toHaveCount(0);
  await expect(page.getByRole('button',{name:'客户线索',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'选题库',exact:true}).click();
  const testWorkRow = page.getByRole('row', { name: /先问清楚服务范围/ });
  await testWorkRow.getByRole('button', { name: /查看客户线索/ }).click();
  const commentModal = page.getByRole('dialog', { name: '客户线索与回复评论' });
  await expect(commentModal).toBeVisible();
  await expect(commentModal.getByText('请问多少钱？', { exact: true })).toBeVisible();
  await expect(commentModal.getByRole('button', { name: '转为选题' })).toBeVisible();
  await commentModal.getByRole('button', { name: '关闭' }).click();
  await page.getByRole('button',{name:'系统设置',exact:true}).click();
  await page.getByRole('button',{name:'TikHub采集',exact:true}).click();
  await page.getByLabel('API Key · 未配置').fill('e2e-fake-key');
  await page.getByLabel('启用TikHub采集').check();
  await page.getByRole('button',{name:'保存设置',exact:true}).click();
  await expect(page.getByLabel('API Key · 已配置')).toHaveValue('');
  await expect(page.getByLabel('启用TikHub采集')).toBeChecked();
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('button',{name:'选题库',exact:true}).click();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  expect(errors).toEqual([]);
});

test('飞书三表字段预览与准备入口只展示映射结果',async({page})=>{
  await page.route('**/api/integrations/feishu/schema',r=>r.fulfill({json:{ready:false,tables:{authors:{name:'博主',table_id:'tbl-a',fields:[{field_name:'标题'}],mapping:{title:{field_name:'标题',type:1}}}},warnings:['作品缺少文本字段：获客空间ID、内容结构；请检查并准备同步字段']}}));
  await page.route('**/api/integrations/feishu/prepare',r=>r.fulfill({json:{ready:true,tables:Object.fromEntries([['authors','博主'],['works','作品'],['comments','评论']].map(([k,name])=>[k,{name,table_id:'tbl-'+k,fields:[{field_name:'获客空间ID'},{field_name:'内容结构'}],mapping:{local_id:{field_name:'获客空间ID',type:1},structure:{field_name:'内容结构',type:1}}}])),warnings:[]}}));
  await page.goto('/');await page.getByLabel("用户名").fill("admin");await page.getByLabel("密码",{exact:true}).fill("admin");await page.getByRole('button',{name:'进入工作台'}).click();
  await page.getByRole('button',{name:'系统设置',exact:true}).click();
  await page.getByRole('button',{name:'飞书',exact:true}).click();
  await expect(page.getByLabel('多维表格 / 知识空间链接')).toHaveValue('');
  await page.getByRole('button',{name:'读取三表与字段'}).click();
  await expect(page.getByText('请完成目标表与字段配置',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'检查并准备同步字段'}).click();
  await expect(page.getByText('三表结构可同步',{exact:true})).toBeVisible();
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.screenshot({path:'/tmp/acquisition-feishu-schema.png',fullPage:true});
});

test('默认全部和平台过滤，搜索无需IP，未归属素材直接调用写手',async({page,request})=>{
  await request.post('/api/auth/login',{data:{username:'admin',password:'admin'}});
  let submitted:any,transcriptRequests=0;
  await page.route('**/api/collection/status',r=>r.fulfill({json:{enabled:true,configured:true,today_calls:0,daily_budget:100}}));
  await page.route('**/api/collection/runs',r=>r.fulfill({json:[]}));
  await page.route('**/api/records/materials',r=>r.fulfill({json:[{id:'unassigned-xhs',ip_id:null,platform:'小红书',transcript_supported:true,title:'低赞笔记也展示',likes:1,eligible:false,comments_status:'completed',collected_comments:2,status:'new'},{id:'wx-work',ip_id:null,platform:'视频号',title:'视频号内容',likes:200,status:'excluded'}]}));
  await page.route('**/api/collection/search',async r=>{submitted=r.request().postDataJSON();await r.fulfill({json:{id:'unassigned-run'}})});
  await page.route(/\/api\/materials\/unassigned-xhs\/transcript(?:\?|$)/,r=>{
    if (r.request().method() === 'GET') return r.fulfill({json:{status:'idle',progress:0,stage:''}});
    transcriptRequests++;
    return r.fulfill({json:{text:'这段话来自原视频的转写。',source:'speech_recognition',cached:false}});
  });
  await page.goto('/');await page.getByLabel("用户名").fill("admin");await page.getByLabel("密码",{exact:true}).fill("admin");await page.getByRole('button',{name:'进入工作台'}).click();await page.getByRole('button',{name:'选题库',exact:true}).click();
  await expect(page.getByText('低赞笔记也展示',{exact:true})).toBeVisible();
  await expect(page.getByText('视频号内容',{exact:true})).toBeVisible();
  await page.getByLabel('素材来源').selectOption('小红书');
  await expect(page.getByText('视频号内容',{exact:true})).toHaveCount(0);
  await expect(page.getByText(/已入库评论 2 条/)).toBeVisible();
  await page.getByLabel('搜索关键词').fill('职场沟通,咨询服务');
  await page.getByLabel('抖音',{exact:true}).uncheck();
  await expect(page.getByLabel('归属IP（可选）',{exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'搜索并自动入库',exact:true}).click();
  await expect.poll(()=>submitted?.keywords==='职场沟通,咨询服务').toBe(true);expect(submitted.platforms).toEqual(['xiaohongshu']);
  await expect(page.getByRole('button',{name:'加入写稿',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'调用写手',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'素材调用写手'});
  await expect(dialog.getByLabel('调用目标IP',{exact:true})).toHaveCount(0);
  await expect(dialog.getByLabel('对标逐字稿',{exact:true})).toHaveValue('这段话来自原视频的转写。');
  await expect(dialog.getByRole('checkbox',{name:/已核对逐字稿/})).toHaveCount(0);
  expect(transcriptRequests).toBe(1);
});

test('自动转写失败可重试，返回结果保留用户手工录入', async ({page, request}) => {
  await request.post('/api/auth/login', {data:{username:'admin',password:'admin'}});
  const team = await (await request.post('/api/teams', {data:{name:'转写重试验收'}})).json();
  const ip = await (await request.post('/api/ips', {data:{name:'转写重试IP',team_id:team.id}})).json();
  await page.route('**/api/records/materials', route => route.fulfill({json:[
    {id:'video-retry',ip_id:ip.id,title:'转写重试素材',platform:'视频号',transcript_supported:true},
  ]}));
  let calls = 0;
  await page.route(/\/api\/materials\/video-retry\/transcript(?:\?|$)/, route => {
    if (route.request().method() === 'GET') {
      return route.fulfill({ json: calls < 2
        ? { status: 'idle', progress: 0, stage: '' }
        : { status: 'completed', progress: 100, stage: '逐字稿已保存', text: '后台辨识到的原始语音。' },
      });
    }
    expect(new URL(route.request().url()).searchParams.get('background')).toBe('true');
    calls++;
    return calls === 1
      ? route.fulfill({status:422,json:{detail:'本次未能读取视频音轨'}})
      : route.fulfill({status:202,json:{status:'queued',progress:0,stage:'已排队'}});
  });
  await openTopicCollection(page);
  await page.getByRole('button',{name:'调用写手',exact:true}).click();
  const dialog = page.getByRole('dialog',{name:'素材调用写手'});
  const reference = dialog.getByLabel('对标逐字稿',{exact:true});
  await expect(dialog).toContainText('本次未能读取视频音轨');
  await reference.fill('手工核对后的对标逐字稿。');
  await dialog.getByRole('button',{name:'重试提取',exact:true}).click();
  await expect(dialog.getByRole('button',{name:'填入自动转写结果',exact:true})).toBeVisible();
  await expect(reference).toHaveValue('手工核对后的对标逐字稿。');
  await dialog.getByRole('button',{name:'填入自动转写结果',exact:true}).click();
  await expect(reference).toHaveValue('后台辨识到的原始语音。');
  expect(calls).toBe(2);
});

test('逐字稿展示真实进度，飞书回写失败后可单独重试', async ({ page }) => {
  await page.route('**/api/records/materials', route => route.fulfill({ json: [
    { id: 'video-progress', ip_id: null, title: '进度验收素材', platform: '抖音', transcript_supported: true },
  ] }));
  let extractionCalls = 0, syncCalls = 0;
  let progress = 24, stage = '正在下载视频', syncReady = false;
  await page.route(/\/api\/materials\/video-progress\/transcript(?:\?|$)/, async route => {
    if (route.request().method() === 'POST') {
      extractionCalls++;
      return route.fulfill({ status: 202, json: { status: 'queued', progress: 0, stage: '已排队' } });
    }
    if (progress < 100) return route.fulfill({ json: { status: 'running', progress, stage } });
    return route.fulfill({ json: {
      status: 'completed', progress, stage, text: '后台转写的逐字稿。', cached: false,
      feishu: syncReady ? { status: 'failed', message: '飞书暂时无法写入' } : { status: 'pending' },
    } });
  });
  await page.route('**/api/materials/video-progress/transcript/feishu', route => {
    syncCalls++;
    return route.fulfill({ json: { status: 'synced', message: '已同步到飞书作品表' } });
  });
  await openTopicCollection(page);
  await page.getByRole('button', { name: '调用写手', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '素材调用写手' });
  const bar = dialog.getByRole('progressbar', { name: '逐字稿提取进度' });
  await expect(bar).toHaveAttribute('value', '24');
  await expect(dialog).toContainText('正在下载视频');
  const reference = dialog.getByLabel('对标逐字稿', { exact: true });
  await reference.fill('等待转写时输入的手工原话。');
  progress = 72;
  stage = '正在转写语音';
  await expect(bar).toHaveAttribute('value', '72');
  await expect(dialog).toContainText('正在转写语音');
  progress = 100;
  stage = '逐字稿已保存';
  await expect(bar).toHaveAttribute('value', '100');
  await expect(dialog).toContainText('正在同步');
  syncReady = true;
  await expect(dialog).toContainText('飞书暂时无法写入');
  await expect(reference).toHaveValue('等待转写时输入的手工原话。');
  await dialog.getByRole('button', { name: '重新同步' }).click();
  await expect(dialog).toContainText('已同步到飞书作品表');
  await dialog.getByRole('button', { name: '填入自动转写结果' }).click();
  await expect(reference).toHaveValue('后台转写的逐字稿。');
  expect(extractionCalls).toBe(0);
  expect(syncCalls).toBe(1);
});

async function openTopicCollection(page: Page) {
  await page.route('**/api/collection/status', route => route.fulfill({
    json: { enabled: true, configured: true, today_calls: 0, daily_budget: 100 },
  }));
  await page.goto('/');
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole('button', { name: '进入工作台' }).click();
  await page.getByRole('button', { name: '选题库', exact: true }).click();
}

test('采集表单使用爆款系统的默认设置', async ({ page }) => {
  await page.route('**/api/collection/search', route => route.fulfill({ json: { id: 'preview-run' } }));
  await openTopicCollection(page);
  await expect(page.getByLabel('我的搜索方案')).toHaveCount(0);
  await expect(page.getByLabel('搜索方案名称')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /保存搜索方案|删除方案/ })).toHaveCount(0);
  await expect(page.getByLabel('搜索排序')).toHaveCount(0);
  await expect(page.getByLabel('补充抖音作者详情')).toHaveCount(0);
  await expect(page.getByText('小红书支持图文和视频笔记。')).toHaveCount(0);
  await expect(page.getByRole('button', { name: '采集范围 · 收起', exact: true })).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator('.topic-search-footer .topic-search-submit button.primary')).toContainText('搜索并自动入库');
  await page.locator('[data-tip-for="pages"]').hover();
  await expect(page.getByRole('tooltip')).toHaveText('每页约 10–20 条');
  await page.locator('[data-tip-for="comment_pages"]').hover();
  await expect(page.getByRole('tooltip')).toHaveText('每页约 10–20 条');
  await page.locator('[data-tip-for="max_videos"]').hover();
  await expect(page.getByRole('tooltip')).toContainText('控制本次在每个平台总共最多入库的作品数量');
  await page.getByLabel('搜索关键词').fill('咨询服务');
  const request = page.waitForRequest('**/api/collection/search');
  await page.getByRole('button', { name: '搜索并自动入库' }).click();
  expect((await request).postDataJSON()).toEqual({
    keywords: '咨询服务',
    platforms: ['douyin', 'xiaohongshu'],
    pages: 1,
    per_word_limit: 20,
    max_videos: 20,
    comment_pages: 1,
    enrich_authors: true,
    sort_type: '0',
    publish_time: '30',
  });
  await expect(page.getByLabel('视频号', { exact: true })).not.toBeChecked();
  await expect(page.getByLabel('发布时间')).toHaveAttribute('data-value', '30');
  await expect(page.getByLabel('发布时间')).toContainText('最近一个月');
  await expect(page.getByRole('textbox', { name: /最低点赞|最低时长/ })).toHaveCount(0);
  await expect(page.getByText('作品入库后，按系统设置中的作品推荐规则统一计算。')).toBeVisible();
});

test('发布时间默认最近一个月、移除平台默认与不限并支持底部自定义天数', async ({ page }) => {
  const submitted: Array<Record<string, unknown>> = [];
  await page.route('**/api/collection/search', route => {
    submitted.push(route.request().postDataJSON());
    return route.fulfill({ json: { id: 'custom-time-run' } });
  });
  await openTopicCollection(page);
  await page.getByLabel('搜索关键词').fill('获客方法');

  const trigger = page.getByLabel('发布时间');
  await expect(trigger).toContainText('最近一个月');
  await expect(trigger).toHaveAttribute('data-value', '30');
  await expect(page.getByText('自动精准筛选最近 30 天内发布的作品')).toBeVisible();

  await trigger.click();
  await expect(page.getByRole('option', { name: '按平台默认' })).toHaveCount(0);
  await expect(page.getByRole('option', { name: '时间不限' })).toHaveCount(0);
  await page.getByRole('option', { name: '最近一个月' }).click();

  await page.getByRole('button', { name: '搜索并自动入库' }).click();
  await expect.poll(() => submitted.length).toBe(1);
  expect(submitted[0]).toMatchObject({ publish_time: '30', enrich_authors: true });

  await trigger.click();
  const customInput = page.getByLabel('自定义发布天数');
  await customInput.fill('400');
  await page.getByRole('button', { name: '确定', exact: true }).click();
  await expect(page.getByRole('alert')).toHaveText('请输入 1–365 的整数');

  await customInput.fill('45');
  await customInput.press('Enter');
  await expect(trigger).toContainText('最近 45 天');
  await expect(trigger).toHaveAttribute('data-value', '45');
  expect(submitted.length).toBe(1);

  await page.getByRole('button', { name: '搜索并自动入库' }).click();
  await expect.poll(() => submitted.length).toBe(2);
  expect(submitted[1]).toMatchObject({ publish_time: '45' });
});

test('素材调用写手默认选中初始化写手且无需提前自建老板档案', async ({ page }) => {
  await page.route('**/api/writers', route => route.fulfill({ json: [] }));
  await page.route('**/api/records/materials', route => route.fulfill({ json: [
    { id: 'mat-init-1', title: '默认初始化写手验证素材', body: '原作品正文内容', platform: '小红书', status: 'new' },
  ] }));
  await page.route('**/api/materials/mat-init-1/writing/context', async route => {
    const body = route.request().postDataJSON();
    expect(body.writer_id).toBe('default:ip-writer-skill-builder');
    await route.fulfill({
      json: {
        writer_snapshot: { id: 'default:ip-writer-skill-builder', name: '初始化写手' },
        sources: [],
        prompt: '使用初始化写手生成口播稿提示包',
      },
    });
  });
  await openTopicCollection(page);
  await page.getByRole('row', { name: /默认初始化写手验证素材/ }).getByRole('button', { name: '调用写手' }).click();
  const modal = page.getByRole('dialog', { name: '素材调用写手' });
  const select = modal.getByLabel('选择写手');
  await expect(select).toHaveValue('default:ip-writer-skill-builder');
  await expect(select.locator('option[value="default:ip-writer-skill-builder"]')).toHaveText('初始化写手');
  await modal.getByLabel('对标逐字稿').fill('先理清需求再看产品，避免盲目跟风踩坑。');
  await modal.getByRole('button', { name: '预览上下文' }).click();
  await expect(modal.getByLabel('素材写手提示包')).toContainText('使用初始化写手生成口播稿提示包');
  // Clicking backdrop outside dialog must NOT close 素材调用写手; only top-right 关闭 closes it
  await page.locator('.modal-backdrop').click({ position: { x: 10, y: 10 } });
  await expect(modal).toBeVisible();
  await modal.getByRole('button', { name: '关闭', exact: true }).click();
  await expect(modal).toHaveCount(0);
});

test('可用素材按作品规则判断历史记录', async ({ page }) => {
  await page.route('**/api/records/materials', route => route.fulfill({ json: [
    { id: 'legacy-available', title: '历史入库的低赞作品', likes: 5, status: 'new', eligible: false,
      discovery: { available: true, recommended: false } },
    { id: 'unavailable', title: '来源不可用的作品', likes: 900, status: 'new', eligible: true,
      discovery: { available: false, recommended: false } },
    { id: 'recommended', title: '推荐参考的作品', likes: 1000, status: 'new',
      discovery: { available: true, recommended: true, candidate: true } },
  ] }));
  await openTopicCollection(page);
  await expect(page.getByText('历史入库的低赞作品', { exact: true })).toBeVisible();
  await expect(page.getByText('来源不可用的作品', { exact: true })).toBeVisible();

  await page.getByRole('button', { name: '可用素材', exact: true }).click();
  await expect(page.getByText('历史入库的低赞作品', { exact: true })).toBeVisible();
  await expect(page.getByText('推荐参考的作品', { exact: true })).toBeVisible();
  await expect(page.getByText('来源不可用的作品', { exact: true })).toHaveCount(0);
  await expect(page.getByText('未达可用素材筛选条件', { exact: true })).toHaveCount(0);

  await page.getByRole('button', { name: '推荐', exact: true }).click();
  await expect(page.getByText('推荐参考的作品', { exact: true })).toBeVisible();
  await expect(page.getByText('历史入库的低赞作品', { exact: true })).toHaveCount(0);
});

test('采集表单的数字可清空、逐字输入和粘贴', async ({ page, context }) => {
  await page.route('**/api/collection/search', route => route.fulfill({ json: { id: 'preview-run' } }));
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await openTopicCollection(page);
  await page.getByLabel('搜索关键词').fill('保障范围，理赔咨询');

  const maxWorks = page.getByLabel('每平台最多采集作品数');
  await maxWorks.fill('');
  await expect(maxWorks).toHaveValue('');
  await maxWorks.pressSequentially('015');
  await expect(maxWorks).toHaveValue('015');
  await maxWorks.press('Tab');
  await expect(maxWorks).toHaveValue('15');

  const pages = page.getByLabel('每词每平台搜索页数');
  await page.evaluate(() => navigator.clipboard.writeText('3'));
  await pages.selectText();
  await pages.press('ControlOrMeta+V');
  await expect(pages).toHaveValue('3');

  const request = page.waitForRequest('**/api/collection/search');
  await page.getByRole('button', { name: '搜索并自动入库' }).click();
  expect((await request).postDataJSON()).toMatchObject({ max_videos: 15, per_word_limit: 8, pages: 3 });
});

for (const { label, value } of [{ label: '空值', value: '' }, { label: '越界值', value: '21' }]) {
  test(`搜索时展开采集参数并指向${label}`, async ({ page }) => {
    let submitted = false;
    await page.route('**/api/collection/search', route => {
      submitted = true;
      return route.fulfill({ json: { id: 'unexpected-request' } });
    });
    await openTopicCollection(page);
    await page.getByLabel('搜索关键词').fill('保障范围');
    const advanced = page.getByRole('button', { name: /^采集范围 · / });
    await expect(advanced).toHaveAttribute('aria-expanded', 'true');
    const maxWorks = page.getByLabel('每平台最多采集作品数');
    await maxWorks.fill(value);
    await advanced.click();
    await expect(advanced).toHaveAttribute('aria-expanded', 'false');

    await page.getByRole('button', { name: '搜索并自动入库', exact: true }).click();

    await expect(advanced).toHaveAttribute('aria-expanded', 'true');
    await expect(page.getByRole('alert')).toHaveText('请检查采集范围中的数字。');
    await expect(maxWorks).toHaveAttribute('aria-invalid', 'true');
    await expect(maxWorks).toBeFocused();
    expect(submitted).toBe(false);
  });
}

test('区分 TikHub 每日预算、任务实际调用和飞书调用，刷新失败时保留上次统计', async ({ page }) => {
  let refreshes = 0;
  await page.route('**/api/collection/status', route => {
    refreshes++;
    if (refreshes === 2) return route.fulfill({ status: 503, json: {} });
    return route.fulfill({ json: {
      configured: true, enabled: true, daily_budget: 100, today_calls: refreshes === 1 ? 0 : 4,
      budget_date: '2026-11-28',
    } });
  });
  await page.route('**/api/collection/runs', route => route.fulfill({ json: [
    { id: 'a', task: 'collection', status: 'partial', calls: 59, estimated_calls: 76,
      options: { keywords: '保障范围', platforms: ['douyin'] } },
    { id: 'b', task: 'feishu_sync', status: 'partial', calls: 470, processed: 232 },
  ] }));

  await page.goto('/');
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole('button', { name: '进入工作台' }).click();
  await page.getByRole('button', { name: '选题库', exact: true }).click();
  await expect(page.getByText('采集服务今日已用 0 / 100 次', { exact: true })).toBeVisible();
  await expect(page.getByText('2026-11-28（北京时间）')).toHaveCount(0);
  await expect(page.getByText('当前账号独立配额')).toHaveCount(0);
  await expect(page.getByText('TikHub 已调用 59 次', { exact: true })).toBeVisible();
  await expect(page.getByText('飞书 API 已调用 470 次', { exact: true })).toBeVisible();
  await expect(page.getByRole('row', { name: /飞书三表同步/ })).not.toContainText('抖音');
  const refresh = page.getByRole('button', { name: '刷新采集记录' });
  await refresh.click();
  await expect(page.getByText('调用统计暂时无法刷新，显示上次结果。')).toBeVisible();
  await expect(page.getByText('采集服务今日已用 0 / 100 次', { exact: true })).toBeVisible();
  await refresh.click();
  await expect(page.getByText('采集服务今日已用 4 / 100 次', { exact: true })).toBeVisible();
});

test('当前任务与 TikHub 调用统计在后台运行时自动刷新', async ({ page }) => {
  await page.clock.install();
  let calls = 0;
  await page.route('**/api/collection/status', route => route.fulfill({
    json: { configured: true, enabled: true, today_calls: calls, daily_budget: 100 },
  }));
  await page.route('**/api/collection/runs', route => route.fulfill({ json: [
    { id: 'active', task: 'collection', status: calls ? 'completed' : 'running', calls,
      options: { keywords: '保障范围', platforms: ['douyin'] } },
  ] }));
  await page.goto('/');
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole('button', { name: '进入工作台' }).click();
  await page.getByRole('button', { name: '选题库', exact: true }).click();
  await expect(page.getByText('TikHub 已调用 0 次', { exact: true })).toBeVisible();
  calls = 2;
  await page.clock.fastForward(3000);
  await expect(page.getByText('TikHub 已调用 2 次', { exact: true })).toBeVisible();
  await expect(page.getByText('采集服务今日已用 2 / 100 次', { exact: true })).toBeVisible();
});

test('非管理员可见并点击同步飞书按钮，支持按是否同步逐字稿时间倒序排序与展示重试状态', async ({ page, request }) => {
  await request.post('/api/auth/login', { data: { username: 'admin', password: 'admin' } });
  const team = await (await request.post('/api/teams', { data: { name: '选题飞书组' } })).json();
  const created = await request.post('/api/users', { data: {
    username: 'topics-leader', name: '选题团队长', password: 'Leader-123456!', role: 'leader', team_id: team.id,
  } });
  expect(created.ok()).toBeTruthy();

  let syncPayload: any = null;
  await page.route('**/api/collection/status', route => route.fulfill({
    json: { configured: true, enabled: true, daily_budget: 100, today_calls: 2, feishu_enabled: true, feishu_ready: true },
  }));
  await page.route('**/api/collection/runs', route => route.fulfill({ json: [] }));
  await page.route('**/api/integrations/feishu/sync', async route => {
    syncPayload = route.request().postDataJSON();
    await route.fulfill({ json: { id: 'leader-sync-run', status: 'queued' } });
  });
  await page.route('**/api/records/materials', route => route.fulfill({ json: [
    {
      id: 'unsynced-latest', title: '未同步最新素材', collected_at: '2026-12-09T14:20:00Z',
      transcript_status: 'queued', transcript_retries: 1, transcript_max_retries: 3,
      transcript_stage: '等待自动重试提取（1/3）',
    },
    {
      id: 'synced-older', title: '已同步较早逐字稿', collected_at: '2026-12-09T10:00:00Z',
      transcript_status: 'completed', transcript_feishu_status: 'synced',
      transcript_synced_at: '2026-12-09T11:00:00Z', feishu_synced_at: '2026-12-09T11:00:00Z',
    },
    {
      id: 'synced-newer', title: '已同步最新逐字稿', collected_at: '2026-12-09T11:00:00Z',
      transcript_status: 'completed', transcript_feishu_status: 'synced',
      transcript_synced_at: '2026-12-09T13:00:00Z', feishu_synced_at: '2026-12-09T13:00:00Z',
    },
  ] }));

  await page.goto('/');
  await page.getByLabel('用户名').fill('topics-leader');
  await page.getByLabel('密码', { exact: true }).fill('Leader-123456!');
  await page.getByRole('button', { name: '进入工作台' }).click();
  await page.getByRole('button', { name: '选题库', exact: true }).click();

  // Non-admin sees and can click 同步数据 (no 飞书 wording)
  const syncBtn = page.getByRole('button', { name: '同步数据', exact: true });
  await expect(syncBtn).toBeVisible();
  await expect(syncBtn).toBeEnabled();
  await expect(page.getByRole('button', { name: /同步飞书/ })).toHaveCount(0);
  await syncBtn.click();
  await expect.poll(() => syncPayload).toEqual({ writable_scopes: true });

  // Retrying transcript shows waiting status, not failure
  const retryRow = page.getByRole('row', { name: /未同步最新素材/ });
  await expect(retryRow).toContainText('等待自动重试提取（1/3）');
  await expect(retryRow).not.toContainText('逐字稿提取失败');

  // Switch sort to 是否同步逐字稿按时间倒序
  await page.getByLabel('列表排序').selectOption('transcript_sync');
  const titles = page.locator('.topics-table tbody tr .table-title');
  await expect(titles.nth(0)).toHaveText('已同步最新逐字稿');
  await expect(titles.nth(1)).toHaveText('已同步较早逐字稿');
  await expect(titles.nth(2)).toHaveText('未同步最新素材');
});

test('消息铃铛过滤异常类信息、结构化展示同步数据并与待发布任务红点角标实时联动', async ({ page }) => {
  let pendingCount = 3;
  let unread = 2;
  let readAllCalled = false;
  await page.route(/\/api\/notifications(?:\/read)?(?:\?|$)/, async route => {
    if (route.request().method() === 'POST') {
      readAllCalled = true;
      unread = 0;
      return route.fulfill({ json: { ok: true } });
    }
    return route.fulfill({ json: {
      unread_count: unread,
      pending_publish: { count: pendingCount, need_media: pendingCount > 0 ? 1 : 0, need_publish: Math.max(0, pendingCount - 1) },
      items: [
        {
          id: 'n-err', category: 'transcript', level: 'error', read: false,
          title: '逐字稿提取失败：示例视频', message: '多次重试后仍提取失败',
          created_at: '2026-12-09T15:05:00Z', page: 'materials', target_id: null,
        },
        {
          id: 'n-sync', category: 'sync', level: 'success', read: unread === 0,
          title: '数据同步已完成', message: '共完成 154 条数据同步',
          metrics: [
            { label: '同步总计', value: '154 条' },
            { label: '对标博主', value: '12 位' },
            { label: '爆款作品', value: '30 条' },
            { label: '客户评论', value: '112 条' },
          ],
          created_at: '2026-12-09T15:00:00Z', page: 'materials', target_id: null,
        },
        {
          id: 'n2', category: 'review', level: 'info', read: unread === 0,
          title: '待审核稿件：保险获客脚本', message: '等待审阅批准',
          created_at: '2026-12-09T14:50:00Z', page: 'drafts', target_id: null,
        },
      ],
    } });
  });
  await page.route('**/api/collection/status', route => route.fulfill({
    json: { configured: true, enabled: true, daily_budget: 100, today_calls: 1, budget_date: '2026-12-10', feishu_enabled: true, feishu_ready: true },
  }));
  await page.route('**/api/collection/usage-log*', route => route.fulfill({ json: {
    date: '2026-12-10', scope: 'all', daily_budget: 100,
    summary: [{ user_id: 'u1', user_name: '张伟组长', role: 'leader', calls: 7, daily_budget: 100, first_call_at: '2026-12-10T02:10:00Z', last_call_at: '2026-12-10T03:05:00Z' }],
    items: [{ at: '2026-12-10T03:05:00Z', user_id: 'u1', user_name: '张伟组长', role: 'leader', feature: '逐字稿提取', api_path: '/api/materials/m1/transcript', target_id: 'm1', target_label: '[抖音] 强爆款样例', calls: 1, status: '已计次', source: 'recorded' }],
  } }));
  await page.route('**/api/collection/runs', route => route.fulfill({ json: [] }));
  await page.route('**/api/records/materials', route => route.fulfill({ json: [
    {
      id: 'failed-but-synced', title: '作品已入表但逐字稿失败',
      collected_at: '2026-12-09T14:00:00Z',
      transcript_status: 'failed', transcript_error: '音频下载超时',
      feishu_synced_at: '2026-12-09T14:05:00Z',
    },
  ] }));

  await page.goto('/');
  await page.getByLabel('用户名').fill('admin');
  await page.getByLabel('密码', { exact: true }).fill('admin');
  await page.getByRole('button', { name: '进入工作台' }).click();

  // Red warning numeric badge on 待发布任务
  const badge = page.getByTestId('pending-publish-badge');
  await expect(badge).toBeVisible();
  await expect(badge).toHaveText('3');

  // Top-right Notification Bell hides exception items, renders structured sync metrics, and marks all read
  const bell = page.getByRole('button', { name: '消息通知' });
  await expect(bell).toBeVisible();
  await expect(bell.locator('.notif-badge')).toHaveText('2');
  await bell.click();
  const popover = page.getByRole('dialog', { name: '系统消息通知中心' });
  await expect(popover.getByRole('button', { name: '告警' })).toHaveCount(0);
  await expect(popover).not.toContainText('逐字稿提取失败：示例视频');
  await expect(popover).toContainText('数据同步已完成');
  await expect(popover.locator('.notif-metrics-grid')).toContainText('154 条');
  await expect(popover.locator('.notif-metrics-grid')).toContainText('12 位');
  await expect(popover.locator('.notif-metrics-grid')).toContainText('30 条');
  await expect(popover.locator('.notif-metrics-grid')).toContainText('112 条');
  await expect(popover).toContainText('待审核稿件：保险获客脚本');
  await popover.getByRole('button', { name: '全部已读' }).click();
  await expect.poll(() => readAllCalled).toBe(true);
  await expect(bell.locator('.notif-badge')).toHaveCount(0);

  // Topics row shows 作品信息已同步（缺逐字稿） rather than contradictory 已同步
  await page.getByRole('button', { name: '选题库', exact: true }).click();
  const row = page.getByRole('row', { name: /作品已入表但逐字稿失败/ });
  await expect(row).toContainText('逐字稿提取失败');
  await expect(row).toContainText('作品信息已同步（缺逐字稿）');
  await expect(row.getByText('已同步', { exact: true })).toHaveCount(0);

  // When pending publish tasks all finish, red badge disappears
  pendingCount = 0;
  await page.getByRole('button', { name: '刷新', exact: true }).click();
  await expect(badge).toHaveCount(0);
});

test('爆款指标小白可读、互动融入评论、获取人仅管理员可见且支持按爆款指标排序与监控告警通知', async ({ page, request }) => {
  await request.post('/api/auth/login', { data: { username: 'admin', password: 'admin' } });
  const team = await (await request.post('/api/teams', { data: { name: '爆款测试组' } })).json();
  await request.post('/api/users', { data: {
    username: 'viral-leader', name: '张伟组长', password: 'Leader-123456!', role: 'leader', team_id: team.id,
  } });

  await page.route(/\/api\/notifications(?:\?|$)/, route => route.fulfill({ json: {
    unread_count: 1,
    pending_publish: { count: 0, need_media: 0, need_publish: 0 },
    items: [{
      id: 'mon-1', category: 'monitor', level: 'error', read: false,
      title: '账号登录异常：张伟视频号', message: '视频号当前状态为「登录失效」',
      created_at: '2026-12-10T10:00:00Z', page: 'ops-monitors', target_id: null,
    }],
  } }));
  await page.route('**/api/collection/status', route => route.fulfill({
    json: { configured: true, enabled: true, daily_budget: 100, today_calls: 1, budget_date: '2026-12-10', feishu_enabled: true, feishu_ready: true },
  }));
  await page.route('**/api/collection/usage-log*', route => route.fulfill({ json: {
    date: '2026-12-10', scope: 'all', daily_budget: 100,
    summary: [{ user_id: 'u1', user_name: '张伟组长', role: 'leader', calls: 7, daily_budget: 100, first_call_at: '2026-12-10T02:10:00Z', last_call_at: '2026-12-10T03:05:00Z' }],
    items: [{ at: '2026-12-10T03:05:00Z', user_id: 'u1', user_name: '张伟组长', role: 'leader', feature: '逐字稿提取', api_path: '/api/materials/m1/transcript', target_id: 'm1', target_label: '[抖音] 强爆款样例', calls: 1, status: '已计次', source: 'recorded' }],
  } }));
  await page.route('**/api/collection/runs', route => route.fulfill({ json: [] }));
  await page.route('**/api/records/materials', route => route.fulfill({ json: [
    {
      id: 'plain-1', title: '普通素材样例', likes: 96, comments_count: 1, collected_comments: 1,
      comments_fetched_at: '2026-12-10T09:00:00Z', collector_name: '张伟组长',
      author_sample_count: 1, discovery: { recommended: false, reference_score: 0.12, comment_ratio: 0.01, reasons: [] },
    },
    {
      id: 'strong-1', title: '强爆款样例', likes: 3000, comments_count: 240, collected_comments: 30,
      comments_fetched_at: '2026-12-10T09:05:00Z', collector_name: '管理员',
      author_sample_count: 5, author_sample_median_likes: 200,
      discovery: {
        recommended: true, multiplier: 15.0, denominator: 200, comment_ratio: 0.08,
        comment_ratio_level: '高', low_fan_hit: true, low_fan_ratio: 6.0, reference_score: 3.55,
        reasons: ['超基线倍数达标', '低粉高赞', '高评赞比'],
      },
    },
  ] }));

  // Admin view: sees 获取人, 爆款指标, no 评论自动入库, comments merged in 互动数据, 监控告警 in bell
  await page.goto('/');
  await page.getByLabel('用户名').fill('admin');
  await page.getByLabel('密码', { exact: true }).fill('admin');
  await page.getByRole('button', { name: '进入工作台' }).click();

  await page.getByRole('button', { name: '消息通知' }).click();
  const popover = page.getByRole('dialog', { name: '系统消息通知中心' });
  await expect(popover).not.toContainText('账号登录异常：张伟视频号');
  await popover.getByRole('button', { name: '关闭' }).click();

  await page.getByRole('button', { name: '选题库', exact: true }).click();
  const headers = page.locator('.topics-table thead th');
  await expect(headers).toContainText(['素材 / 来源博主', '获取人', '发布时间', '互动数据', '爆款指标', '操作']);
  await expect(page.locator('.topics-table thead')).not.toContainText('评论自动入库');
  await expect(page.locator('.topics-table thead')).not.toContainText('爆款参考');

  const strongRow = page.getByRole('row', { name: /强爆款样例/ });
  await expect(strongRow).toContainText('强爆款 · 建议复刻');
  await expect(strongRow).toContainText('点赞超该博主平时 15.0 倍');
  await expect(strongRow).toContainText('赞 3,000 · 评 240');
  await expect(strongRow).toContainText('已入库评论 30 条');
  await expect(strongRow.getByRole('button', { name: '查看客户线索' })).toBeVisible();
  await expect(page.getByRole('row', { name: /普通素材样例/ })).toContainText('张伟组长');

  // Admin can inspect usage-log modal from 查看调用明细
  await page.getByRole('button', { name: '查看调用明细' }).click();
  const usageModal = page.getByRole('dialog');
  await expect(usageModal).toContainText('张伟组长');
  await expect(usageModal).toContainText('逐字稿提取');
  await expect(usageModal).toContainText('[抖音] 强爆款样例');
  await usageModal.getByRole('button', { name: '关闭' }).click();

  // Sort option 按爆款指标 puts strong viral first
  const sortSelect = page.getByLabel('列表排序');
  await expect(sortSelect.getByRole('option', { name: '按爆款指标' })).toHaveCount(1);
  await expect(sortSelect.getByRole('option', { name: '按样本倍数' })).toHaveCount(0);
  await sortSelect.selectOption('multiplier');
  await expect(page.locator('.topics-table tbody tr .table-title').first()).toHaveText('强爆款样例');

  // Non-admin (leader) view: 获取人 column and 采集与同步记录 card are hidden
  await page.getByRole('button', { name: '退出' }).click();
  await page.getByLabel('用户名').fill('viral-leader');
  await page.getByLabel('密码', { exact: true }).fill('Leader-123456!');
  await page.getByRole('button', { name: '进入工作台' }).click();
  await page.getByRole('button', { name: '选题库', exact: true }).click();
  await expect(page.locator('.topics-table thead')).not.toContainText('获取人');
  await expect(page.getByRole('heading', { name: '采集与同步记录', exact: true })).toHaveCount(0);
});

test('新增博主与手工新增素材支持粘贴来源链接点击加入自动匹配加载入库', async ({ page }) => {
  const importedAuthors: any[] = [];
  const importedMaterials: any[] = [];
  let postedAuthorBody: any = null;
  let postedMaterialBody: any = null;

  await page.route('**/api/auth/me', (route) =>
    route.fulfill({ json: { id: 'admin-1', name: '管理员', role: 'admin', features: ['authors', 'materials', 'leads', 'drafts'] } }),
  );
  await page.route('**/api/ops/nodes', (route) => route.fulfill({ json: { nodes: [], my_node: null } }));
  await page.route(/\/api\/notifications(?:\?|$)/, (route) =>
    route.fulfill({ json: { unread_count: 0, items: [], pending_publish: { count: 0 }, unread_dm: { count: 0 } } }),
  );
  await page.route('**/api/collection/status', (route) =>
    route.fulfill({ json: { configured: true, enabled: true, daily_budget: 100, today_calls: 2, budget_date: '2026-12-12', platforms: ['抖音', '小红书', '视频号'], platform_ids: ['douyin', 'xiaohongshu', 'wechat_channels'] } }),
  );
  await page.route('**/api/discovery/rules', (route) => route.fulfill({ json: {} }));
  await page.route('**/api/discovery/searches', (route) => route.fulfill({ json: [] }));
  await page.route('**/api/collection/runs', (route) => route.fulfill({ json: [] }));
  await page.route('**/api/records/authors', (route) => route.fulfill({ json: importedAuthors }));
  await page.route('**/api/records/materials', (route) => route.fulfill({ json: importedMaterials }));

  await page.route('**/api/authors/import-link', async (route) => {
    postedAuthorBody = route.request().postDataJSON();
    const author = {
      id: 'auth-link-1',
      title: '养宠张大夫',
      platform: '抖音',
      platform_id: '9988776655',
      followers: 48500,
      tier: postedAuthorBody.tier || '未分层',
      note: postedAuthorBody.note || '',
      enabled: postedAuthorBody.enabled,
      is_own: postedAuthorBody.is_own,
      source: 'https://www.douyin.com/user/MS4wLjABAAAA_PET_EXPERT_01',
      collected_at: '2026-12-12T09:50:00Z',
    };
    importedAuthors.push(author);
    await route.fulfill({ json: { author, platform: '抖音', resolve_mode: 'tikhub_profile', notice: '已通过链接匹配并加入抖音博主「养宠张大夫」' } });
  });

  await page.route('**/api/materials/import-link', async (route) => {
    postedMaterialBody = route.request().postDataJSON();
    const material = {
      id: 'mat-link-1',
      title: '幼猫疫苗和驱虫全周期避坑表',
      body: '新手养猫必存时间表',
      author: '小刺猬宠物课',
      platform: '小红书',
      likes: 2300,
      comments_count: 185,
      source: 'https://www.xiaohongshu.com/explore/67a1b2c30000000012345678',
      collected_at: '2026-12-12T09:51:00Z',
    };
    importedMaterials.push(material);
    await route.fulfill({ json: { material, platform: '小红书', resolve_mode: 'tikhub_detail', transcript_queued: false, notice: '已通过链接匹配并加入小红书素材「幼猫疫苗和驱虫全周期避坑表」' } });
  });

  // 1. 新增对标博主 via source link
  await page.goto('/#authors');
  await page.getByRole('button', { name: '新增对标博主', exact: true }).click();
  const authDlg = page.getByRole('dialog', { name: '新增博主' });
  await authDlg.getByLabel('来源链接').fill('https://www.douyin.com/user/MS4wLjABAAAA_PET_EXPERT_01');
  await expect(authDlg.getByText('已识别来源：抖音')).toBeVisible();
  await authDlg.getByLabel('博主分层').first().selectOption('头部同行');
  await authDlg.getByRole('button', { name: '加入', exact: true }).click();
  await expect(page.getByText('养宠张大夫', { exact: true })).toBeVisible();
  expect(postedAuthorBody).toMatchObject({
    source: 'https://www.douyin.com/user/MS4wLjABAAAA_PET_EXPERT_01',
    tier: '头部同行',
    enabled: true,
  });

  // 2. 手工新增素材 via source link
  await page.goto('/#materials');
  await page.getByRole('button', { name: '手工新增素材', exact: true }).click();
  const matDlg = page.getByRole('dialog', { name: '新增素材' });
  await matDlg.getByLabel('来源链接', { exact: true }).fill('https://www.xiaohongshu.com/explore/67a1b2c30000000012345678');
  await expect(matDlg.getByText('已识别来源：小红书')).toBeVisible();
  await matDlg.getByRole('button', { name: '加入', exact: true }).click();
  await expect(page.getByText('幼猫疫苗和驱虫全周期避坑表', { exact: true })).toBeVisible();
  expect(postedMaterialBody).toEqual({ source: 'https://www.xiaohongshu.com/explore/67a1b2c30000000012345678' });
});

