import { useState } from 'react';
import { Card, Notice } from '../components/ui';
import type { Ctx } from '../context';
import DiscoveryRules from './DiscoveryRules';

type RoleKey = 'admin' | 'leader' | 'member';

const MAIN_FLOW = [
  { step: '01', title: '建底座', desc: '上传并核验共享知识，完成写手 12 问启用 Skill', page: 'knowledge' },
  { step: '02', title: '搜爆款', desc: '1–5 关键词采集作品、博主与评论，筛出有效需求', page: 'materials' },
  { step: '03', title: '写与审', desc: '核对逐字稿调用写手，消除红线与核验事实后批准', page: 'drafts' },
  { step: '04', title: '备媒体', desc: '可选衍生 4 类子稿，零上传选片或 AI 生成视频封面', page: 'assets' },
  { step: '05', title: '配对发', desc: '1:1 本机执行端同步账号，三段式定时自动发布', page: 'ops-tasks' },
  { step: '06', title: '做复盘', desc: '看监控告警与导入报表复盘，沉淀规则进化写手', page: 'reports' },
] as const;

const PUBLISH_FLOW = [
  { step: '入队', title: 'QUEUED', desc: '校验账号与媒体后进入队列' },
  { step: '阶段 1', title: '预推草稿', desc: '提前 T-lead 分钟推草稿，窗口内自动重试' },
  { step: '阶段 2', title: '到点发布', desc: '到达计划时间触发正式发布（超窗口记过期）' },
  { step: '阶段 3', title: '远端对账', desc: '轮询确认已上线；超时记未知绝不静默重发' },
] as const;

const ROLE_CARDS: Record<RoleKey, {
  label: string;
  scope: string;
  summary: string;
  steps: string[];
  tips: string[];
}> = {
  admin: {
    label: '管理员',
    scope: '全部团队与全员数据 · 独享系统设置、用户管理、权限控制与操作日志',
    summary: '负责首次初始化外部服务、配置成员账号与权限矩阵、以及定期备份。',
    steps: [
      '首次用 admin / admin 登录后，立即在「用户管理」修改为 10 位以上新密码。',
      '在「系统设置」配置 AI 模型（/v1 地址与 Key）和 TikHub 采集（Key 与日预算）并启用。',
      '按需配置飞书同步、像素/蓝书视频生成、本地音色克隆与发布执行器窗口参数。',
      '在「用户管理 → 账号与团队 / 权限控制」建成员账号，分配团队与角色菜单权限。',
      '协助核验知识库资料、审批写手与稿件，每周在终端运行一次完整数据备份。',
    ],
    tips: [
      '保存外部密钥成功不代表接口已联通，建议用一次小范围任务实测。',
      '修改用户角色、密码或停用账号会立即撤销该用户既有登录会话。',
    ],
  },
  leader: {
    label: '团队长',
    scope: '本人 + 本团队队员数据 · 拥有核验知识、启用写手、批准稿件与采纳规则权限',
    summary: '负责把关团队知识事实与稿件合规质量，并通过「数据分享」协同队员。',
    steps: [
      '在左侧「数据分享」勾选本团队队员，把本人名下数据以只读方式共享给指定队员。',
      '进入「知识库」核查团队上传的保险条款与案例，设置有效期后点击「核验通过」。',
      '在「写手管理」审核启用队员生成的专属写手，或采纳满 3 篇独立改稿证据的规则。',
      '在「审稿」核对数字、条款、重合度与导流红线，确认事实状态后点击「批准通过」。',
      '定期查看「作品与数据」「监控与告警」「数据复盘」，推动团队写手规则持续迭代。',
    ],
    tips: [
      '修改已核验知识正文会撤销引用稿件的批准状态，提醒团队及时复核关联排期。',
      '团队长无权修改系统设置或 API Key，需调整外部服务请联系管理员。',
    ],
  },
  member: {
    label: '队员',
    scope: '本人数据 + 团队长分享的只读数据 · 在管理员开放的功能菜单内开展内容生产与发布',
    summary: '负责日常搜爆款、挖需求、调用写手改稿自检、配对本机执行端与媒体排期。',
    steps: [
      '在「知识库」选对 8 大险种下的末级目录上传资料，提交后联系管理员或团队长核验。',
      '在「写手管理」填写 12 问（可用行业样例填空白）生成写手，待审核启用后即可调用。',
      '在「选题库」用 1–5 关键词搜爆款，或在「客户线索」筛有效需求，点击「调用写手」改写。',
      '在「审稿」消除字数、重合度（≤8%）与导流词阻塞项，提请管理员或团队长核验并批准。',
      '在「待发布任务」配好媒体（推荐配对本机执行端零上传选片），再到「发布任务」安排发布。',
    ],
    tips: [
      '队员不能自行核验知识、启用写手或批准稿件；若缺少某个菜单，请联系管理员授权。',
      '本机路径零上传登记的大视频，在发布完成前请勿移动或删除本机原文件。',
    ],
  },
};

export default function Help(c: Ctx) {
  const initialRole: RoleKey = c.me.role === 'admin' || c.me.role === 'leader' ? c.me.role : 'member';
  const [roleTab, setRoleTab] = useState<RoleKey>(initialRole);
  const link = (page: string, title: string) =>
    c.can(page) ? <button type="button" className="text-button" onClick={() => c.go(page)}>{title} →</button> : null;
  const activeRole = ROLE_CARDS[roleTab];

  return <div className="help-center">
    <Card title="从采集到运营" subtitle="按当前实际能力编写；外部配置保存成功，不代表平台连接已验证。">
      <div className="help-stages">
        <section>
          <span className="badge">1 · 发现</span>
          <h3>找值得研究的内容与需求</h3>
          <p>多平台关键词搜作品，作者入对标库，一级评论自动入库，视频自动排队转写逐字稿。对照推荐理由与真实需求人工选题。</p>
          {link('materials', '选题库')}{link('authors', '对标博主')}{link('leads', '客户线索')}
        </section>
        <section>
          <span className="badge">2 · 生产</span>
          <h3>用自己的知识与写手改编</h3>
          <p>需求辅助选题，核验知识给出事实依据，专属写手决定表达。消除红线与重合度，核验事实后由管理员或团队长批准。</p>
          {link('knowledge', '知识库')}{link('writers', '写手管理')}{link('drafts', '审稿')}
        </section>
        <section>
          <span className="badge">3 · 运营</span>
          <h3>制备媒体、定时发布与复盘</h3>
          <p>已批准稿件可衍生 4 类平台子稿，零上传选片或 AI 生成视频封面，通过 1:1 本机执行端三段式自动发布并复盘迭代。</p>
          {link('assets', '待发布任务')}{link('ops-tasks', '发布任务')}{link('reports', '数据复盘')}
        </section>
      </div>
      <div className="help-flow-wrap">
        <h3 className="help-subheading">端到端操作流程图</h3>
        <ol className="help-flow" aria-label="端到端操作流程图">
          {MAIN_FLOW.map((item) => (
            <li key={item.step} className="help-flow-step">
              <div className="help-flow-head">
                <span className="badge">{item.step}</span>
                <strong>{item.title}</strong>
              </div>
              <p>{item.desc}</p>
              {link(item.page, '去操作')}
            </li>
          ))}
        </ol>
        <p className="muted">闭环回流：每周复盘后，可将人工改稿差异或口语录音文件沉淀到「写手管理」规则中，持续提升后续成稿贴合度。</p>
      </div>
    </Card>

    <Card title="角色一页纸速查卡" subtitle="按角色切换查看起步步骤与权限边界，默认定位到你当前身份。">
      <div className="tabs help-role-tabs" role="tablist" aria-label="角色速查卡切换">
        {(['admin', 'leader', 'member'] as RoleKey[]).map((key) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={roleTab === key}
            className={roleTab === key ? 'active' : ''}
            onClick={() => setRoleTab(key)}
          >
            {ROLE_CARDS[key].label}{c.me.role === key ? '（当前）' : ''}
          </button>
        ))}
      </div>
      <div className="help-role-card" role="tabpanel">
        <p className="help-role-scope"><strong>权限范围：</strong>{activeRole.scope}</p>
        <p className="muted">{activeRole.summary}</p>
        <ol>
          {activeRole.steps.map((step) => <li key={step}>{step}</li>)}
        </ol>
        <ul className="help-role-tips">
          {activeRole.tips.map((tip) => <li key={tip}>{tip}</li>)}
        </ul>
      </div>
    </Card>

    <Card title="首次使用与角色权限">
      <ol>
        <li>首次启动使用默认账号 <code>admin</code> / <code>admin</code> 登录后，管理员应立即在「用户管理」修改为至少 10 位新密码，并配置成员角色与功能权限；团队长在「数据分享」中配置本团队只读共享对象。</li>
        <li>管理员在系统设置配置 AI 模型地址（含 <code>/v1</code>）、模型名与 API Key，以及 TikHub API Key 和每日调用预算；队员与团队长无权读取或修改系统设置。</li>
        <li>成员将业务资料导入共享知识库的末级目录（8 大保险险种、18 个末级目录）。管理员或团队长核验通过后，写手才会按任务检索引用。</li>
        <li>在「写手管理」填写 12 问（支持先按行业生成本地参考样例填补空白）生成专属 Skill；启用后在选题库点「调用写手」核对逐字稿并提交。</li>
      </ol>
      {c.me.role === 'admin'
        ? <button type="button" onClick={() => c.go('settings')}>打开管理员设置</button>
        : <p className="muted">外部服务未配置时，请联系管理员。团队长可核验知识、启用写手与批准稿件，队员可在授权范围内整理素材、生产内容并安排发布。</p>}
    </Card>

    <Card title="找内容、发现博主与采集边界">
      <p>选择抖音、小红书、视频号，可同时搜索 1 至 5 个关键词（建议组合业务词、客户问题词、场景词，用逗号、顿号或换行分隔，英文短语保留空格）。小红书同时支持图文和视频笔记。</p>
      <p>按作品内容发现作者，不等于全平台用户搜索。展开「采集范围」可设页数、作品数与每作品一级评论页数；视频入库后自动在后台排队转写逐字稿，转写完成的素材行可直接点「数据复盘」。重复平台 ID 在同一归属范围去重，昵称相同不合并。</p>
      <p>调用上界包含搜索分页、必要作品详情、评论与可选抖音作者详情。失败请求与逐字稿提取同样计入日预算，实际计费以服务商账单为准。</p>
      <p>博主分层由人工选择，「我的账号」与停用博主不进入对标推荐，但搜索仍可能命中并正常计次。粉丝未知时不推断低粉高赞。</p>
      {link('materials', '开始关键词搜索')}
    </Card>

    <Card title="理解作品推荐">
      <p>关键词搜索按平台、发布时间、排序和调用范围入库作品与一级评论。列表使用当前作品推荐规则评估已入库素材，管理员可在系统设置修改阈值。</p>
      <DiscoveryRules version={c.version} />
    </Card>

    <Card title="评论标签与有效需求">
      <p>在客户线索按「博主 → 作品 → 评论」树形查看，支持点赞或时间排序、评论类型和咨询意向筛选。每条保留原话、来源 ID、规则依据与人工修正。</p>
      <p>问价格、问方案或要资料，且评论类型为非反对，归入有效需求。重采和本地重分析均保留人工修正标签。</p>
      <p>勾选「仅看有效需求」筛出高价值评论，点「转为选题」直接建稿，或在选题库调用写手时勾选作为需求依据。实际跟进前请人工核实需求、业务匹配与联系路径。</p>
      {link('leads', '打开客户线索')}
    </Card>

    <Card title="知识库与写手 Skill">
      <p>共享知识库按 8 大保险险种主目录（意外险、医疗险、重疾险、定期寿险、终身寿险、年金险、护理险、财产险）共 18 个末级目录归档。上传单文件 ≤ 20MB，每批 ≤ 200 文件、解压 ≤ 80MB；扫描 PDF 需先 OCR。每批须指定一个末级目录，经去重预览后确认导入。</p>
      <p>模板资料与「待核验」资料不参与写手事实检索，须由管理员或团队长核验并按需设置有效期。修订、删除或过期已核验知识时，所有关联稿件的批准自动失效，未发排期须重新复核。</p>
      <p>在「写手管理」可建专属写手（12 问 + 最多手动指定 8 篇知识），也可调用 8 个内置默认写手（5 种文体、3 种辅助分析）。管理员/团队长生成即启用，队员生成后待审核启用。支持上传学习文件（表达口吻/写作要求）或基于 ≥ 3 篇独立根内容改稿证据采纳规则（上限 15 条）。</p>
      {link('knowledge', '导入知识')}{link('writers', '管理写手')}
    </Card>

    <Card title="改写、审稿与媒体制备">
      <p>在选题库点「调用写手」，系统优先用本机 Whisper（或管理员配置的备用服务）自动转写视频音轨；转写失败可重试或手工粘贴逐字稿。若暂未配置 AI 模型，可导出提示包到外部写作后再到审稿页新建导入。</p>
      <p>审稿页自动体检 5 类红线：标题与正文必填（口播标题 ≤ 16 字，简述 ≤ 500 字）；复刻口播字数须较原稿增减 10%–20%，标题与首句不能照搬，连续 8 字重合度默认须 ≤ 8%；拦截导流词并支持同步检查飞书敏感词表；一键清理排版标记；核实具体事实后再由管理员或团队长「批准通过」。</p>
      <p>已批准稿件进入「待发布任务」：可使用提词器，或一键衍生 4 类平台子稿（原创口播、公众号、图文贴、朋友圈）。媒体关联支持三种方式：① <strong>本机路径·零上传</strong>（需本机执行端在线，不限大小，图文最多 35 张且可调序）；② <strong>服务端托管上传</strong>（单文件 ≤ 100MB，公众号封面必走此方式）；③ <strong>AI 根据文案生成视频与封面</strong>（像素风讲解 9:16 3 风格 / 蓝书讲解 16:9 12 风格，支持默认男女声或本地 Qwen3-TTS / Spark-TTS 音色克隆 1.5 倍速，生成后选 3:4 或 4:3 封面关联）。</p>
      {link('drafts', '进入审稿')}{link('assets', '待发布任务')}
    </Card>

    <Card title="飞书、发布与数据复盘">
      <h3>本地 → 飞书</h3>
      <p>在「系统设置 → 飞书」填写多维表格或知识空间链接，选择应用 App ID / Secret 或本机已授权飞书 CLI。先读取实际字段并按需补齐同步文本列，保留既有字段与公式。同步为本地到飞书单向镜像；若远端已映射字段被改动引发冲突会暂停，核对差异后再重试。</p>
      <h3>运营发布与多模式执行</h3>
      <p>当前采用 <strong>1:1 本机伴生执行端</strong> 架构：每位运营人员点击右上角「本机执行端」状态胶囊（或在「账号与授权」）生成一键安装配对命令，在本机运行后自动对接 <code>127.0.0.1:3199</code> 桌面发布端并开启 <code>127.0.0.1:18899</code> 零上传选片助手。更换电脑重新配对时旧节点自动吊销。</p>
      <ol className="help-flow help-flow-compact" aria-label="三段式自动发布流程图">
        {PUBLISH_FLOW.map((item) => (
          <li key={item.step} className="help-flow-step">
            <div className="help-flow-head">
              <span className="badge">{item.step}</span>
              <strong>{item.title}</strong>
            </div>
            <p>{item.desc}</p>
          </li>
        ))}
      </ol>
      <p>发布支持服务器定时、平台原生定时、定时/立即推草稿箱与人工发布，发布日历支持月/周视图与拖拽改期；公众号首期推入官方草稿箱并标为草稿态，人工群发后补录公开链接。视频号扫脸验证与本机离线挂起任务统一在「授权中心」处理。单账号默认每日发布 ≤ 3 条；「评论与私信」默认只读，开启写开关后须人工确认外发；线上删除作品暂不开放。</p>
      <p>数据复盘支持按单素材或全局导入 CSV / XLSX（先预览再写入，同账号、平台、作品、日期幂等覆盖），并可一键导出 Markdown 复盘报告。评论热度、线索量与实际成交需分别判断。</p>
      {link('ops-accounts', '账号与授权')}{link('ops-calendar', '发布日历')}{link('reports', '数据复盘')}
    </Card>

    <Card title="常见问题、密码重置与本地备份">
      <dl>
        <dt>知识已上传，为什么写手没有引用？</dt>
        <dd>检查知识状态是否为「已核验」（待核验和模板资料不参与检索）、是否已过有效期、以及是否放对了末级目录。</dd>
        <dt>审稿页「批准通过」按钮点不了，或已批准稿件退回待审？</dt>
        <dd>只有管理员和团队长可批准；存在阻塞体检项（如事实仍为待核实、重合度超 8%、命中导流词、复刻字数差不符 10%–20%）时需先修订保存。编辑稿件升版或所引用知识发生变更/过期时，系统会自动撤销旧批准要求复核。</dd>
        <dt>配置未启用 / 预算耗尽</dt>
        <dd>联系管理员检查服务开关、凭证、每日调用预算与平台账单。任务部分完成时已有数据保留；先看采集记录错误再决定是否重试。</dd>
        <dt>倍数未知 / 时间待核实</dt>
        <dd>检查有效点赞样本是否至少 3 条、中位数是否大于 0，发布时间是否缺失或在未来；单次采集没有涨赞，这些提示不代表作品质量差。</dd>
        <dt>零上传选片无响应 / 视频号卡在扫脸 / 本机离线挂起</dt>
        <dd>确认顶部「本机执行端」绿灯在线（18899 端口可用），零上传文件发布前勿移动删除；视频号发布扫脸二维码与离线挂起续跑均在「运营 → 授权中心」处理。</dd>
        <dt>忘记管理员密码与一致性本地备份</dt>
        <dd>在拥有本机文件权限的项目终端可执行下方命令重置密码或创建完整备份（含数据库、上传资产与加密主密钥 <code>master.key</code>，切勿只复制运行中的 <code>system.db</code>）。恢复前先停止 Web 与 Worker，保留原目录后用完整备份替换 <code>.data</code> 再启动；标记 INCOMPLETE 的备份不可恢复。</dd>
      </dl>
      <pre className="help-command">{`# 一致性完整备份（写入 backups/日期时间/）
uv run --project backend --python 3.12 python -m backend.app.manage backup

# 重置管理员密码（交互输入新密码，撤销旧会话）
uv run --project backend --python 3.12 python -m backend.app.manage reset-password --username admin`}</pre>
      <p className="muted">备份含可解密凭证，请按内部敏感数据保管；API Key 不在帮助页面展示。完整新手文档见项目 <code>docs/新手使用说明与操作流程图.md</code>。</p>
    </Card>
    <Notice>本帮助不触发外部调用。知识引用次数提醒、排期冲突自动拦截、双向飞书协作和线上删除作品功能当前不作为已上线能力。</Notice>
  </div>;
}
