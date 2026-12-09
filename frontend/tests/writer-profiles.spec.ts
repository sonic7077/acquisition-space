import {test,expect} from '@playwright/test';

test('从飞书学习口吻后在当前写手中展示待采纳语感', async ({page, request}) => {
  test.skip(!process.env.E2E_DATA_DIR, '需要隔离数据库执行器');
  expect((await request.post('/api/auth/login', {data: {username: 'admin', password: 'admin'}})).ok()).toBe(true);
  const ip = await (await request.post('/api/ips', {data: {name: '飞书口吻验收 IP'}})).json();
  const writerResponse = await request.post('/api/writers/generate', {data: {
    ip_id: ip.id, name: '口吻学习验收写手', industry: '保险咨询',
    answers: ['顾问', '家庭', '咨询', '待核实', '预算', '不承诺', '无', '直说', '无', '你', '1000', '视频号'],
  }});
  expect(writerResponse.ok()).toBe(true);
  const writer = await writerResponse.json();
  const url = 'https://example.feishu.cn/docx/ExampleDocument';
  const speaker = '小周';
  const candidate = {
    id: 'candidate-style', title: '先说判断，再给一个理由', kind: 'replace', source: 'feishu_style',
    before: '今天我来谈谈家庭预算。', after: '先定预算，再选方案。', status: 'candidate', source_url: url,
  };
  const untrusted = {...candidate, id: 'malformed-source', title: '以前保存的示例',
    source_url: 'https://example.feishu.cn.untrusted.test/docx/ExampleDocument'};
  const learningPath = `**/api/writers/${writer.id}/style-learning`;
  let updated = false;
  await page.route('**/api/writers', async route => {
    const response = await route.fetch();
    const writers = await response.json();
    await route.fulfill({response, json: updated ? writers.map((item: {id: string}) => item.id === writer.id
      ? {...item, rules: [candidate, untrusted], version: writer.version + 1} : item) : writers});
  });
  await page.route(learningPath, route => {
    updated = true;
    return route.fulfill({json: {rules: [candidate], version: writer.version + 1}});
  });
  await page.route(learningPath, route => route.fulfill({status: 502, json: {detail: '无法读取飞书文档，请检查应用权限'}}), {times: 1});

  await page.goto('/');
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole('button', {name: '进入工作台'}).click();
  await page.getByRole('button', {name: '写手管理', exact: true}).click();
  await page.getByLabel('专属写手', {exact: true}).selectOption(writer.id);
  await page.getByText('查看 Skill 与管理', {exact: true}).click();
  const entry = page.getByRole('button', {name: '从飞书学习口吻', exact: true});
  await expect(entry).toBeVisible();
  await entry.click();
  const modal = page.getByRole('dialog', {name: '从飞书学习口吻'});
  await expect(modal).toContainText('若配置了外部模型，所选人物的发言会发送给该服务商。');
  const submit = modal.getByRole('button', {name: '分析口吻', exact: true});
  await expect(submit).toBeDisabled();
  await modal.getByLabel('飞书文档链接').fill(url);
  await modal.getByLabel('人物名称或称呼').fill(` ${speaker} `);
  await submit.click();
  await expect(modal.getByRole('alert')).toHaveText('无法读取飞书文档，请检查应用权限');
  await expect(modal.getByLabel('飞书文档链接')).toHaveValue(url);
  await expect(modal.getByLabel('人物名称或称呼')).toHaveValue(` ${speaker} `);
  const requested = page.waitForRequest(request => request.url().endsWith(`/writers/${writer.id}/style-learning`));
  await submit.click();
  expect((await requested).postDataJSON()).toEqual({url, speaker, version: writer.version});
  await expect(modal).toBeHidden();
  await expect(page.getByText('已生成 1 条候选语感，请核对后采纳。', {exact: true})).toBeVisible();
  const result = page.locator('.writer-rules > div').filter({has: page.getByText(candidate.title, {exact: true})});
  await expect(result).toContainText('飞书口吻学习 · 候选');
  const source = result.getByRole('link', {name: '查看飞书来源', exact: true});
  await expect(source).toHaveAttribute('href', url);
  await expect(source).toHaveAttribute('target', '_blank');
  await expect(source).toHaveAttribute('rel', 'noopener noreferrer');
  const legacy = page.locator('.writer-rules > div').filter({has: page.getByText(untrusted.title, {exact: true})});
  await expect(legacy.getByRole('link')).toHaveCount(0);
  await expect(result.getByRole('button', {name: '采纳语感', exact: true})).toBeEnabled();
  await page.unrouteAll({behavior: 'wait'});
});

test('编辑专属写手 Skill 正文，保存后可重载并查看旧正文',async({page,request})=>{
  await request.post('/api/auth/login',{data:{username:'admin',password:'admin'}});
  const ipResponse=await request.post('/api/ips',{data:{name:'手动编辑验收IP'}});
  expect(ipResponse.ok()).toBe(true);
  const ip=await ipResponse.json();
  const answers=['顾问','家庭','咨询','待核实','预算','不承诺','无','直说','无','你','1000','视频号'];
  const writerResponse=await request.post('/api/writers/generate',{data:{
    ip_id:ip.id,name:'可编辑专属写手',industry:'保险咨询',answers,
  }});
  expect(writerResponse.ok()).toBe(true);
  const writer=await writerResponse.json();
  const revised=writer.skill_text+'\n\n## 通用稿表达规则\n先列出读者可以当场完成的一步。';

  await page.goto('/');
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole('button',{name:'进入工作台'}).click();
  await page.getByRole('button',{name:'写手管理',exact:true}).click();
  await page.getByLabel('专属写手',{exact:true}).selectOption(writer.id);
  const edit=page.getByRole('button',{name:'编辑 Skill',exact:true});
  await expect(edit).toBeVisible();
  await page.getByLabel('写手名称',{exact:true}).fill('未保存的问卷修改');
  await expect(edit).toBeDisabled();
  await page.reload();
  await page.getByLabel('专属写手',{exact:true}).selectOption(writer.id);
  await edit.click();
  const editor=page.getByRole('dialog',{name:'编辑写手 Skill'});
  const body=editor.getByRole('textbox',{name:'Skill 正文（Markdown）'});
  const save=editor.getByRole('button',{name:'保存 Skill'});
  await expect(body).toHaveValue(writer.skill_text);
  await body.fill('   ');
  await expect(save).toBeDisabled();
  await body.fill(revised);
  const route='**/api/writers/'+writer.id+'/skill';
  await page.route(route, intercept=>intercept.fulfill({status:503,json:{detail:'服务暂不可用'}}),{times:1});
  await save.click();
  await expect(editor.getByRole('alert')).toHaveText('服务暂不可用');
  await expect(body).toHaveValue(revised);
  const saved=page.waitForResponse(response=>response.url().endsWith('/writers/'+writer.id+'/skill'));
  await save.click();
  const response=await saved;
  expect(response.ok()).toBe(true);
  expect(response.request().postDataJSON()).toEqual({version:writer.version,skill_text:revised});
  expect(await response.json()).toMatchObject({status:'active',skill_text:revised});
  await expect(editor).not.toBeVisible();

  await page.reload();
  await page.getByLabel('专属写手',{exact:true}).selectOption(writer.id);
  await expect(edit).toBeVisible();
  await page.getByText('查看 Skill 与管理',{exact:true}).click();
  await expect(page.getByLabel('生成的SKILL',{exact:true})).toHaveValue(revised);
  await page.getByText(/^历史版本 ·/).click();
  await page.getByText(`第 ${writer.version} 版 · ${writer.name} · 可用`,{exact:true}).click();
  await expect(page.locator('.writer-history:visible')).toHaveText(writer.skill_text);
});

test('一键生成关联知识的写手 Skill，再适配改写',async({page,request})=>{
  await request.post('/api/auth/login',{data:{username:'admin',password:'admin'}});
  const team=await(await request.post('/api/teams',{data:{name:'写手页面验收'}})).json();
  const ip=await(await request.post('/api/ips',{data:{name:'写手验收IP',team_id:team.id}})).json();
  const draft=await(await request.post('/api/drafts',{data:{ip_id:ip.id,title:'预算先怎么考虑',body:'先列出家庭预算，再核对保障缺口。',skill:'original-video-writer',fact_status:'none'}})).json();
  const material=await(await request.post('/api/records/materials',{data:{title:'未归属的预算选题',body:'先看家庭预算，再梳理已有保障。'}})).json();
  async function importKnowledge(name:string, body:string) {
    const preview=await(await request.post('/api/knowledge/preview',{multipart:{category_id:'product-medical-standard',files:{name,mimeType:'text/markdown',buffer:Buffer.from(body)}}})).json();
    const {items}=await(await request.post('/api/knowledge/confirm',{data:{batch_id:preview.id}})).json();
    return items[0];
  }
  const doc=await importKnowledge('实用业务证据.md','保障项与免责条款均以具体合同记载为准。');
  await importKnowledge('未核验业务材料.md','此文件保留待核验。');
  expect((await request.patch('/api/knowledge/'+doc.id,{data:{status:'verified'}})).ok()).toBe(true);
  await page.goto('/');await page.getByLabel("用户名").fill("admin");await page.getByLabel("密码",{exact:true}).fill("admin");await page.getByRole('button',{name:'进入工作台'}).click();await page.getByRole('button',{name:'写手管理',exact:true}).click();
  const form=page.getByRole('form',{name:'写手 Skill 配置'});
  await expect(form.getByRole('button',{name:'生成写手 Skill',exact:true})).toBeVisible();
  await page.getByRole('button',{name:'新建写手',exact:true}).click();
  await form.getByLabel('写手名称',{exact:true}).fill('主号 · 理性顾问');
  await expect(form.getByLabel('所属行业',{exact:true})).toBeVisible();
  const baseSkill=form.getByRole('combobox',{name:'基础 Skill',exact:true});
  await expect(baseSkill).toHaveCount(0);
  await expect(form.getByRole('button',{name:'生成参考样例',exact:true})).toBeVisible();
  await expect(form.getByLabel('第1问',{exact:true})).toHaveCount(1);
  await expect(form.getByLabel('第1问',{exact:true})).toBeHidden();
  await form.getByText('写手内容完善',{exact:true}).click();
  const answers=['保险顾问，服务年限待核实','预算有限的家庭','咨询服务，价格待核实','资质与案例待核实','预算怎么分配；保障怎么选','不承诺收益','不讲未经核实的产品信息','先把责任核对清楚，再决定是否适合你。','我是你的保障顾问','称呼你，不叫家人们','1500','视频号优先，小红书补充'];
  for(let i=0;i<12;i++)await form.getByLabel(`第${i+1}问`,{exact:true}).fill(answers[i]);
  await form.getByText('关联知识',{exact:true}).click();
  await expect(form.getByRole('checkbox',{name:/未核验业务材料/})).toHaveCount(0);
  await form.getByRole('checkbox',{name:/实用业务证据/}).check();
  const generated=page.waitForResponse('**/api/writers/generate');
  await form.getByRole('button',{name:'生成写手 Skill',exact:true}).click();
  const response=await generated;
  expect(response.ok()).toBe(true);
  let writer=await response.json();
  expect(writer).toMatchObject({status:'active',skill:null,knowledge_ids:[doc.id]});
  await expect(form.getByText('可用',{exact:true})).toBeVisible();
  expect(writer.knowledge_sources.some((source:{id:string})=>source.id===doc.id)).toBe(true);
  await expect(form.getByText(`生成时匹配 ${writer.knowledge_sources.length} 条`,{exact:true})).toBeVisible();
  await form.getByText('关联知识',{exact:true}).click();
  const sources=form.getByRole('list',{name:'本次生成匹配的知识'});
  await expect(sources).toContainText(doc.title);
  await expect(sources).toContainText(doc.category_path);
  await page.getByText('查看 Skill 与管理',{exact:true}).click();
  await page.getByRole('button',{name:'加一条语感',exact:true}).click();
  const rule=page.getByRole('dialog',{name:'新增语感规则'});
  await rule.getByLabel('规则说明',{exact:true}).fill('开头直接给判断');
  await rule.getByLabel('改前例句',{exact:true}).fill('今天我们聊保险');
  await rule.getByLabel('改后例句',{exact:true}).fill('先核对合同里的免责');
  await rule.getByRole('button',{name:'保存候选语感',exact:true}).click();
  await page.getByRole('button',{name:'采纳语感',exact:true}).click();
  await expect(form.getByText('需更新',{exact:true})).toBeVisible();
  const regenerated=page.waitForResponse('**/api/writers/generate');
  await form.getByRole('button',{name:'生成写手 Skill',exact:true}).click();
  writer=await(await regenerated).json();
  expect(writer).toMatchObject({status:'active',knowledge_ids:[doc.id]});
  const persisted=await(await request.get(`/api/writers/${writer.id}`)).json();
  expect(persisted.knowledge_ids).toEqual([doc.id]);
  await expect(page.getByLabel('生成的SKILL',{exact:true})).toHaveValue(/开头直接给判断/);
  await page.screenshot({path:'/tmp/acquisition-writer-profiles.png',fullPage:true});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  await page.screenshot({path:'/tmp/acquisition-writer-profiles-mobile.png',fullPage:true});
  await page.setViewportSize({width:1440,height:1050});
  await page.getByRole('button',{name:'去选题库改写',exact:true}).click();
  await page.getByRole('row').filter({hasText:material.title}).getByRole('button',{name:'调用写手',exact:true}).click();
  const call=page.getByRole('dialog',{name:'素材调用写手'});
  await expect(call.getByLabel('调用目标IP',{exact:true})).toHaveCount(0);
  await expect(call.getByLabel('任务要求',{exact:true})).toHaveCount(0);
  await expect(call.getByLabel('选择写手').locator('option[value^="default:"]')).toHaveCount(0);
  await expect(call.getByLabel('选择写手',{exact:true})).toHaveValue(writer.id);
  await expect(call.getByLabel('选择写手',{exact:true}).locator('option:checked')).toHaveText(writer.name);
  await call.getByLabel('对标逐字稿',{exact:true}).fill('购买保险前先列预算、对照已有保障，再确认合同中的具体条件。');
  await expect(call.getByRole('checkbox',{name:/已核对逐字稿/})).toHaveCount(0);
  await call.getByRole('button',{name:'预览上下文',exact:true}).click();
  await expect(call.getByLabel('素材写手提示包',{exact:true})).toHaveValue(/实用业务证据/);
  await page.setViewportSize({width:390,height:450});
  const body = call.locator('.modal-body');
  const header = call.locator('.modal-header');
  const close = call.getByRole('button',{name:'关闭',exact:true});
  const headerY = (await header.boundingBox())?.y;
  const closeY = (await close.boundingBox())?.y;
  await body.evaluate(node => { node.scrollTop = node.scrollHeight; });
  expect(await body.evaluate(node => node.scrollTop)).toBeGreaterThan(0);
  expect((await header.boundingBox())?.y).toBe(headerY);
  expect((await close.boundingBox())?.y).toBe(closeY);
  await close.click();
  await expect(call).toBeHidden();
  await page.setViewportSize({width:1440,height:1050});
  await page.getByRole('button',{name:'审稿',exact:true}).click();
  await page.locator('.draft-item').filter({hasText:draft.title}).click();
  await page.getByRole('button',{name:'适配改写',exact:true}).click();
  const rewrite=page.getByRole('dialog',{name:'适配改写'});
  await rewrite.getByLabel('专属写手',{exact:true}).selectOption(writer.id);
  await expect(rewrite.getByRole('button',{name:'预览改编上下文',exact:true})).toBeDisabled();
  await rewrite.getByLabel('对标逐字稿',{exact:true}).fill('买保险前，先问清楚保障什么，再问什么情况下不赔，最后看家庭长期预算能不能承担。');
  await rewrite.getByLabel('我确认这是已核对的逐字稿',{exact:true}).check();
  await rewrite.getByRole('button',{name:'预览改编上下文',exact:true}).click();
  await expect(rewrite.getByLabel('改编提示包',{exact:true})).toContainText('主号 · 理性顾问');
  await expect(rewrite.getByLabel('改编提示包',{exact:true})).toContainText('开头直接给判断');
  await expect(rewrite.getByLabel('改编提示包',{exact:true})).toHaveValue(/实用业务证据/);
  await page.screenshot({path:'/tmp/acquisition-writer-rewrite.png',fullPage:true});
  await rewrite.getByRole('button',{name:'关闭',exact:true}).click();
  const original=await(await request.get('/api/drafts/'+draft.id)).json();expect(original.body).toBe(draft.body);expect(original.version).toBe(1);
});

test('真实队列的受控改编候选保留原稿，发布信息与正文分离',async({page,request})=>{
  const {createServer}=await import('node:http');
  const dataDir=process.env.E2E_DATA_DIR;test.skip(!dataDir,'此流程需要显式提供隔离数据库目录');
  let prompt = '';
  const summary = '先看需求再做选择 #家庭保障';
  const server=createServer((req,res)=>{let input='';req.on('data',chunk=>input+=chunk);req.on('end',()=>{prompt=JSON.parse(input).messages[1].content;res.setHeader('Content-Type','application/json');res.end(JSON.stringify({choices:[{message:{content:JSON.stringify({title:'预算怎么安排',cover:'先看缺口',body:'先核对家庭已有保障，再结合预算安排优先顺序。',publish_copy:summary,tags:['预算','保障'],fact_check:'具体产品责任需核对合同',comment_insights:'没有选中评论'})}}]}))})});
  await new Promise<void>(resolve=>server.listen(0,'127.0.0.1',resolve));
  try{
    const address=server.address() as {port:number};
    await request.post('/api/auth/login',{data:{username:'admin',password:'admin'}});
    const team=await(await request.post('/api/teams',{data:{name:'候选验收组'}})).json();const ip=await(await request.post('/api/ips',{data:{name:'候选验收IP',team_id:team.id}})).json();
    const answers=['顾问，经历待核实','家庭客户','咨询服务','资质待核实','怎么买合适','不承诺收益','无','直说判断','无','你','1200','视频号'];
    let w=await(await request.post('/api/writers',{data:{ip_id:ip.id,name:'候选专属写手',answers,skill:'viral-rewrite-writer'}})).json();
    w=await(await request.post(`/api/writers/${w.id}/compile`,{data:{version:w.version}})).json();w=await(await request.post(`/api/writers/${w.id}/activate`,{data:{version:w.version}})).json();
    const original=await(await request.post('/api/drafts',{data:{ip_id:ip.id,title:'家庭保障先后',body:'先保障，再考虑其他规划。',skill:'original-video-writer',fact_status:'none'}})).json();
    await request.put('/api/settings',{data:{model:{base_url:`http://127.0.0.1:${address.port}/v1`,model:'controlled-browser-model',api_key:'controlled-local-key',enabled:true}}});
    await page.goto('/');await page.getByLabel("用户名").fill("admin");await page.getByLabel("密码",{exact:true}).fill("admin");await page.getByRole('button',{name:'进入工作台'}).click();await page.getByRole('button',{name:'审稿',exact:true}).click();await page.locator('.draft-item').filter({hasText:original.title}).click();
    await page.getByRole('button',{name:'适配改写',exact:true}).click();const modal=page.getByRole('dialog',{name:'适配改写'});
    await modal.getByLabel('专属写手',{exact:true}).selectOption(w.id);await modal.getByLabel('对标逐字稿',{exact:true}).fill('保障到底先买什么？先把家庭预算算清楚，然后看看已有保障，找出最担心的风险，最后再做决定。');await modal.getByLabel('我确认这是已核对的逐字稿',{exact:true}).check();
    const submitted=page.waitForResponse(r=>r.url().endsWith(`/drafts/${original.id}/rewrite`)&&r.request().method()==='POST');await modal.getByRole('button',{name:'提交AI改编',exact:true}).click();const job=await(await submitted).json();expect(job.id).toBeTruthy();
    const {spawn}=await import('node:child_process');
    await new Promise<void>((resolve,reject)=>{const child=spawn('uv',['run','--project','backend','--python','3.12','python','-c','from backend.app.main import create_app; from backend.app.worker import run_once; run_once(create_app())'],{cwd:process.cwd()+'/..',env:{...process.env,ACQUISITION_DATA_DIR:dataDir},stdio:'pipe'});let error='';child.stderr.on('data',chunk=>error+=chunk);child.on('error',reject);child.on('close',code=>code===0?resolve():reject(new Error(error)))});
    await modal.getByRole('button',{name:'查看改编候选稿',exact:true}).click();
    await expect(modal).not.toBeVisible();await expect(page.locator('.script-body')).toHaveText('先核对家庭已有保障，再结合预算安排优先顺序。');
    await expect(page.getByText('写手：候选专属写手',{exact:false})).toBeVisible();
    await expect(page.getByRole('heading',{name:'简述',exact:true})).toBeVisible();
    await expect(page.getByText(summary,{exact:true})).toBeVisible();
    expect(prompt).toContain('500');
    expect(prompt).toContain('#话题');
    await expect(page.getByRole('button',{name:'提词器',exact:true})).toHaveCount(0);
    await page.getByRole('button',{name:'编辑文案',exact:true}).click();
    const editor = page.getByRole('dialog');
    await expect(editor.getByLabel('简述',{exact:true})).toHaveValue(summary);
    await editor.getByLabel('简述',{exact:true}).fill('字'.repeat(501));
    await expect(editor.getByRole('button',{name:'保存新版本',exact:true})).toBeDisabled();
    await editor.getByLabel('简述',{exact:true}).fill('从家庭保障缺口开始规划 #预算');
    await editor.getByRole('button',{name:'保存新版本',exact:true}).click();
    await expect(editor).not.toBeVisible();
    await expect(page.getByText('从家庭保障缺口开始规划 #预算',{exact:true})).toBeVisible();
    const preserved=await(await request.get('/api/drafts/'+original.id)).json();expect(preserved.body).toBe(original.body);expect(preserved.version).toBe(1);
    await page.screenshot({path:'/tmp/acquisition-writer-candidate.png',fullPage:true});
  }finally{await request.put('/api/settings',{data:{model:{enabled:false}}});await new Promise<void>(resolve=>server.close(()=>resolve()))}
});

test('队员可创建写手草稿，但不能启用或更改团队生效写手',async({page,request})=>{
  await request.post('/api/auth/login',{data:{username:'admin',password:'admin'}});
  const team=await(await request.post('/api/teams',{data:{name:'写手队员组'}})).json();const ip=await(await request.post('/api/ips',{data:{name:'队员写手IP',team_id:team.id}})).json();
  let shared=await(await request.post('/api/writers',{data:{ip_id:ip.id,name:'团队确认写手',answers:['顾问','家庭','咨询','待核实','预算','不承诺','无','直说','无','你','1000','视频号']}})).json();
  shared=await(await request.post(`/api/writers/${shared.id}/compile`,{data:{version:shared.version}})).json();shared=await(await request.post(`/api/writers/${shared.id}/activate`,{data:{version:shared.version}})).json();
  const username='writer_member_'+Date.now();
  await request.post('/api/users',{data:{username,name:'写手队员',password:'Writer-123456!',role:'member',team_id:team.id,ip_ids:[ip.id]}});
  await page.goto('/');await page.getByLabel('用户名').fill(username);await page.getByLabel('密码',{exact:true}).fill('Writer-123456!');await page.getByRole('button',{name:'进入工作台'}).click();await page.getByRole('button',{name:'写手管理',exact:true}).click();
  await expect(page.getByRole('button',{name:'新建写手',exact:true})).toBeVisible();
  const form=page.getByRole('form',{name:'写手 Skill 配置'});
  await expect(form.getByLabel('专属写手',{exact:true}).locator(`option[value="${shared.id}"]`)).toHaveCount(0);
  expect((await page.request.get('/api/writers/'+shared.id)).status()).toBe(403);
  const denied=await page.request.patch(`/api/writers/${shared.id}`,{data:{version:shared.version,name:'非法修改'}});expect(denied.status()).toBe(403);
  const own=await(await page.request.post('/api/writers',{data:{ip_id:ip.id,name:'队员自己的草稿',answers:['顾问','家庭','咨询','待核实','预算','不承诺','无','直说','无','你','1000','视频号']}})).json();
  await page.reload();
  await form.getByLabel('专属写手',{exact:true}).selectOption(own.id);
  await form.getByRole('button',{name:'生成写手 Skill',exact:true}).click();
  await expect(form.getByText('待审核',{exact:true})).toBeVisible();
  const current=await(await page.request.get('/api/writers/'+own.id)).json();
  expect((await page.request.post(`/api/writers/${own.id}/activate`,{data:{version:current.version}})).status()).toBe(403);
  await page.getByText('查看 Skill 与管理',{exact:true}).click();
  await expect(page.getByRole('button',{name:'从飞书学习口吻',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'确认启用写手',exact:true})).toHaveCount(0);await expect(page.getByRole('button',{name:'系统设置',exact:true})).toHaveCount(0);
});

test('只有选择具体写手后才显示该写手的学习文件', async ({ page, request }) => {
  await request.post('/api/auth/login', {data: {username: 'admin', password: 'admin'}});
  const answers = ['顾问', '家庭', '咨询', '待核实', '预算', '不承诺', '无', '直说', '无', '你', '1000', '视频号'];
  async function createWriter(name: string) {
    const response = await request.post('/api/writers/generate', {data: {name, answers}});
    expect(response.ok()).toBe(true);
    return response.json();
  }
  const first = await createWriter('学习文件写手甲');
  const second = await createWriter('学习文件写手乙');
  await page.goto('/#writers');
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码", { exact: true }).fill("admin");
  await page.getByRole('button', {name: '进入工作台'}).click();
  const select = page.getByLabel('专属写手', {exact: true});
  const learning = page.getByRole('heading', {name: '写手学习与规则', exact: true});
  await expect(select).toHaveValue('');
  await expect(learning).toHaveCount(0);
  await select.selectOption(first.id);
  await expect(learning).toBeVisible();
  await page.getByRole('button', {name: '上传学习文件', exact: true}).click();
  const upload = page.getByRole('dialog', {name: '上传学习文件'});
  await upload.getByLabel('学习文件', {exact: true}).setInputFiles({
    name: '甲的表达样本.txt', mimeType: 'text/plain', buffer: Buffer.from('先说明判断，再举一个例子。'),
  });
  await upload.getByRole('button', {name: '上传文件', exact: true}).click();
  await expect(page.getByText('甲的表达样本.txt', {exact: true})).toBeVisible();
  await select.selectOption(second.id);
  await expect(page.getByText('甲的表达样本.txt', {exact: true})).toHaveCount(0);
  await select.selectOption(first.id);
  await expect(page.getByText('甲的表达样本.txt', {exact: true})).toBeVisible();
  await select.selectOption('');
  await expect(learning).toHaveCount(0);
});
