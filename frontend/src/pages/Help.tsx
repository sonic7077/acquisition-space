import { useEffect, useState } from 'react';
import { ArrowLeft, ArrowRight, Pause, Play } from 'lucide-react';
import { Card, Notice } from '../components/ui';
import { CAREER_STAGE_LIST, CareerStageIcon } from '../components/CareerStageKit';
import type { Ctx } from '../context';

type RoleKey = 'admin' | 'leader' | 'member';
type RoleFilter = 'all' | RoleKey;

type FlowStep = {
  code: string;
  title: string;
  short: string;
  nodeHint: string;
  summary: string;
  actions: string[];
  tip: string;
  primaryRoles: RoleKey[];
  links: ReadonlyArray<{ page: string; label: string }>;
};

function buildFlowSteps(isAdmin: boolean): FlowStep[] {
  return [
    {
      code: '01',
      title: '建人设',
      short: '5 阶老板档案 + 共享知识库',
      nodeHint: '规则 / 知识库',
      summary: '登录选择资历起点（Lv.0 破土萌芽至 Lv.4 独当一面），填姓名与所属行业确认后按本阶段完成老板档案，并归档业务知识库。',
      actions: isAdmin
        ? [
            '老板档案：未确认「所属行业」前参考示例为空；点击「确认」后按行业生成示例（Lv.0 破土萌芽同步加载 2 项核心问题），完成后支持「编辑档案」或二次确认「注销档案」。',
            '知识库：按 8 大保险险种、20 个末级目录（医疗险含「癌症复发险」）上传文档或图片，由团队长 / 管理员核验通过后参与写手事实检索。',
            '管理员：在「系统设置」完成 AI 模型、TikHub 采集与分平台低粉爆款阈值、MiniMax / 禅境音视频及发布执行器参数配置。',
          ]
        : [
            '老板档案：在「规则管理」填老板名称与所属行业并点击「确认」生成行业示例（Lv.0 破土萌芽仅需 2 项核心）；其余高阶维度随系统成长自动解锁，不可手动跨级填写。',
            '知识库：选对 8 大险种 20 个末级目录上传条款、案例或图片，团队长核验通过后写手自动按任务检索引用。',
          ],
      tip: '未核验知识不会被写手引用；修订或删除已核验知识会自动撤销关联稿件批准状态。',
      primaryRoles: isAdmin ? ['admin', 'leader', 'member'] : ['leader', 'member'],
      links: isAdmin
        ? [
            { page: 'writers', label: '前往规则管理' },
            { page: 'knowledge', label: '前往知识库' },
            { page: 'settings', label: '系统设置' },
          ]
        : [
            { page: 'writers', label: '前往规则管理' },
            { page: 'knowledge', label: '前往知识库' },
          ],
    },
    {
      code: '02',
      title: '搜爆款',
      short: '小号高赞爆款 + 挖客户线索',
      nodeHint: '选题库 / 线索',
      summary: '输入 1–5 个关键词并行采集抖音、小红书、视频号作品与评论，默认勾选「优先筛选小号高赞爆款」并按轮循逐级放宽兜底。',
      actions: [
        '默认启用小号高赞爆款筛选与人设校准排除词，高级采集参数默认折叠；若首轮未命中，系统自动按 20% 梯度放宽指标轮循搜索直至找到可用素材。',
        '每条素材可展开「查看客户线索」查看一级评论与有效需求，也可点「按人设校准搜索词」贴合自身业务边界。',
        '点击素材「调用写手」自动在后台排队转写音轨并生成通用母稿；本人手工录入或标记为自有账号发布的作品支持「数据复盘」。',
      ],
      tip: '视频入库后自动后台提取逐字稿（直接采用本机语音转写，不额外经大模型改写）；非管理员无需手工核对逐字稿原文。',
      primaryRoles: ['member'],
      links: [
        { page: 'materials', label: '打开选题库' },
        { page: 'authors', label: '查看对标博主' },
      ],
    },
    {
      code: '03',
      title: '写与审',
      short: '适配改写 + 合规审稿通过',
      nodeHint: '审稿工作台',
      summary: '基于《老板说明书》、共享知识库与客户需求生成通用母稿或分平台改写稿，通过规则体检后由审核人批准进入待发布队列。',
      actions: [
        '适配改写支持「复刻口播」（默认勾选逐字稿确认）与「公众号/贴图/朋友圈风格skill」；Lv.2 渐入佳境之前口播骨架分型由系统自动研判，达 Lv.2 后开放自选。',
        '规则体检自动核查标题字数、正文重合度（≤8%）、导流红线与敏感词，支持一键清理排版标记及 AI 修改建议；审核页可直达原始素材位置。',
        isAdmin
          ? '团队长 / 管理员核对事实状态后点击「确认通过」，弹窗自动关闭并流转至「待发布任务」。'
          : '团队长核对事实状态后点击「确认通过」，弹窗自动关闭并流转至「待发布任务」。',
      ],
      tip: '在审稿页按个人习惯手改打磨并过审的稿件，会持续累积成长值，用于解锁下一阶老板人设维度。',
      primaryRoles: isAdmin ? ['admin', 'leader', 'member'] : ['leader', 'member'],
      links: [{ page: 'drafts', label: '进入审稿' }],
    },
    {
      code: '04',
      title: '备媒体',
      short: '衍生子稿 + AI 视频与配音',
      nodeHint: '待发布任务',
      summary: '过审稿件可一键衍生 4 类平台子稿，支持零上传选片或按文案自动生成像素风（默认 9:16）/ 数字人视频与匹配风格封面。',
      actions: [
        '自主关联：配对本机执行端后可零上传登记大视频，图文支持多图调序；服务端托管上传支持单文件 ≤ 100MB。',
        'AI 视频：支持像素风（默认 9:16）、案卷/动画与禅境数字人，自动叠加左上角金色老板名片与标准结尾落款，封面结合标题与所选动画风格同步生成。',
        '配音服务：客户自主选择「MiniMax 音频」或「禅境音频」（含已绑定的个人声音环境），选定具体音色后即可在线试听。',
      ],
      tip: '云端数字人等待与本地渲染已解耦并发，系统会自动清理 HyperFrames 历史渲染缓存，释放磁盘与内存。',
      primaryRoles: ['member'],
      links: [{ page: 'assets', label: '前往待发布任务' }],
    },
    {
      code: '05',
      title: '配对发',
      short: '本机执行端 + 三段式发布',
      nodeHint: '账号 / 定时发',
      summary: '1:1 配对本机执行端同步多平台业务账号，通过发布任务或发布日历安排三段式安全定时发布。',
      actions: [
        '在「账号与授权」配对本机执行端，一键同步抖音、小红书、视频号与 B 站已登录账号。',
        '在「发布任务」或「发布日历」排期：提前自动推草稿、到点正式发布并回填发表链接。',
        '视频号扫脸核验与本机离线挂起任务统一在「授权中心」处理与一键续跑。',
      ],
      tip: '三段式发布具备幂等防重保护，远端对账超时会标为待核对，绝不静默重复发文。',
      primaryRoles: ['member'],
      links: [
        { page: 'ops-accounts', label: '账号与授权' },
        { page: 'ops-tasks', label: '发布任务' },
        { page: 'ops-calendar', label: '发布日历' },
      ],
    },
    {
      code: '06',
      title: '进与复',
      short: '人设成长升级 + 写手进化',
      nodeHint: '成长 / 进化',
      summary: '系统自动分析过审稿件、手改打磨与发布实战沉淀，引领老板档案从 Lv.0 逐步进化至 Lv.4，并在「写手进化中心」沉淀团队规则。',
      actions: [
        '在「工作台」或「规则管理」点击「内容分析与成长升级」，查看成长值、里程碑进度与系统提炼的新解锁人设草稿，达标后一键升级并同步说明书。',
        '在「规则管理 → 写手进化中心」可点击展开「已沉淀规则」，支持对规范条目进行编辑与删减，持续优化各平台写作风格。',
        '在「作品与数据」「数据复盘」追踪自有账号表现与导入平台 CSV / Excel 报表，并联动「客户关系 CRM」跟进私域线索。',
      ],
      tip: '随着使用深度提升，系统会自动解锁并引领填写更高阶的人设维度，让新手零压力起步、老手越用越像本人。',
      primaryRoles: isAdmin ? ['admin', 'leader'] : ['leader'],
      links: [
        { page: 'writers', label: '写手进化中心' },
        { page: 'ops-posts', label: '作品与数据' },
        { page: 'reports', label: '数据复盘' },
      ],
    },
  ];
}

const PIPELINE_NODES_X = [85, 245, 405, 565, 725, 885] as const;

const PUBLISH_FLOW = [
  { step: '入队', code: 'QUEUED', title: '入队校验', desc: '校验账号可用态、媒体完整性与排期窗口后进入队列' },
  { step: '阶段 1', code: 'DRAFT', title: '预推草稿', desc: '提前 T-lead 分钟推平台草稿，失败在窗口内自动重试' },
  { step: '阶段 2', code: 'PUBLISH', title: '到点发布', desc: '到达计划时间触发正式发布，超追发窗口自动记过期' },
  { step: '阶段 3', code: 'VERIFY', title: '远端对账', desc: '轮询确认已上线并回填链接；超时记未知绝不静默重发' },
] as const;

type RoleCardInfo = {
  label: string;
  scope: string;
  summary: string;
  steps: string[];
  tips: string[];
};

function buildRoleCards(isAdmin: boolean): Record<RoleKey, RoleCardInfo> {
  return {
    admin: {
      label: '管理员',
      scope: '全部团队与全员数据 · 独享系统设置、用户管理、权限控制、模式/上下文预览与操作日志',
      summary: '负责外部服务初始化、分平台低粉爆款阈值配置、成员账号与权限矩阵管理及定期数据备份。',
      steps: [
        '首次登录后立即在「用户管理」更新强密码，配置成员团队、角色权限与菜单可见范围。',
        '在「系统设置」配置 AI 模型、TikHub 采集（含抖音 / 小红书 / 视频号独立低粉爆款阈值与每账号日预算）、MiniMax 音频与禅境数字人/音频。',
        '可按需在「规则管理」预览不同资历阶段（Lv.0–Lv.4）的老板档案问题结构，并在「写手进化中心」管理已沉淀规则条目。',
        '协助核验知识库资料、启用老板档案与批准稿件；支持在改写/调用写手弹窗查看上下文预览与转写逐字稿。',
      ],
      tips: [
        '禅境数字人与禅境音频共用一套 API 配置；测试联通且拉取到音色后，即可在视频生成与个人声音绑定中使用。',
        '修改用户角色、密码或停用账号会立即撤销该用户既有登录会话。',
      ],
    },
    leader: {
      label: '团队长',
      scope: '本人 + 本团队队员数据 · 拥有核验知识、启用老板档案、批准稿件与采纳写手规则权限',
      summary: '负责把关团队知识事实与稿件合规质量，引导成员按 5 阶人设路径稳步进阶获客。',
      steps: [
        '登录时若已有老板档案系统将自动评估资历直接进入；首次使用则从下拉框选择起步资历（新手建议选 Lv.0 破土萌芽）。',
        '在「知识库」核查团队上传的条款、案例与图片（支持 20 个末级目录），确认无误后点击「核验通过」。',
        '在「规则管理」审核启用队员生成的老板档案，或在「写手进化中心」编辑、删减与采纳写作规范条目。',
        '在「审稿」核对事实与体检项，点「确认通过」后弹窗自动关闭，稿件进入「待发布任务」。',
      ],
      tips: [
        '修改或删除已核验知识会自动撤销关联稿件批准状态，请提醒团队及时复核未发排期。',
        '非管理员账号不支持手动跨级修改老板档案阶段，达标后通过「内容分析与成长升级」由系统引领进阶。',
      ],
    },
    member: {
      label: '队员',
      scope: isAdmin
        ? '本人数据 + 团队长分享的只读数据 · 在管理员开放的功能菜单内开展内容生产与发布'
        : '本人数据 + 团队长分享的只读数据 · 在已授权的功能菜单内开展内容生产与发布',
      summary: '跟着工作台「新手 4 步获客指引」快速起步，持续产出内容并由系统引领逐步升级老板人设。',
      steps: [
        '首次登录如尚未建立老板档案，请在登录页下拉框选择当前资历阶段（零基础推荐选「Lv.0 破土萌芽」）。',
        '在「规则管理」填写老板名称与所属行业并点击「确认」生成行业示例（Lv.0 自动加载 2 项核心问题），生成后页面切换为「编辑档案 / 注销档案」。',
        '去「选题库」输入业务词搜小号高赞爆款（默认已勾选），点击「调用写手」生成通用母稿并在「审稿」完善体检项提请审核。',
        '稿件通过后在「待发布任务」选 MiniMax 或禅境个人声音生成视频（像素风默认 9:16）与封面，或使用本机零上传选片并排期发布。',
        '持续过审与手改稿件后，在工作台或规则管理打开「内容分析与成长升级」，解锁并填写下一阶段新维度。',
      ],
      tips: [
        '可在「个人配置」绑定个人微信公众号、禅境个人声音环境或修改登录密码。',
        '本机路径零上传登记的大视频，在发布完成前请勿移动或删除本机原文件。',
      ],
    },
  };
}

const ROLE_FILTERS: ReadonlyArray<{ key: RoleFilter; label: string }> = [
  { key: 'all', label: '全部角色' },
  { key: 'member', label: '队员视角' },
  { key: 'leader', label: '团队长视角' },
  { key: 'admin', label: '管理员视角' },
];

export default function Help(c: Ctx) {
  const isAdmin = c.me.role === 'admin';
  const initialRole: RoleKey = isAdmin ? 'admin' : c.me.role === 'leader' ? 'leader' : 'member';
  const [roleTab, setRoleTab] = useState<RoleKey>(initialRole);
  const [roleFilter, setRoleFilter] = useState<RoleFilter>(isAdmin ? 'all' : initialRole);
  const [activeStep, setActiveStep] = useState(0);
  const [publishStep, setPublishStep] = useState(0);
  const [playing, setPlaying] = useState(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return true;
    return !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  });

  const flowSteps = buildFlowSteps(isAdmin);
  const roleCards = buildRoleCards(isAdmin);
  const visibleRoleKeys: RoleKey[] = isAdmin ? ['admin', 'leader', 'member'] : ['leader', 'member'];
  const visibleRoleFilters = isAdmin ? ROLE_FILTERS : ROLE_FILTERS.filter((item) => item.key !== 'admin');
  const effectiveRoleTab: RoleKey = !isAdmin && roleTab === 'admin' ? initialRole : roleTab;
  const effectiveRoleFilter: RoleFilter = !isAdmin && roleFilter === 'admin' ? initialRole : roleFilter;

  useEffect(() => {
    setRoleTab(initialRole);
    setRoleFilter(isAdmin ? 'all' : initialRole);
  }, [initialRole, isAdmin]);

  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => {
      setActiveStep((prev) => (prev + 1) % flowSteps.length);
      setPublishStep((prev) => (prev + 1) % PUBLISH_FLOW.length);
    }, 3200);
    return () => window.clearInterval(timer);
  }, [playing, flowSteps.length]);

  const link = (page: string, title: string) =>
    c.can(page) ? <button type="button" className="text-button" onClick={() => c.go(page)}>{title} →</button> : null;
  const activeRole = roleCards[effectiveRoleTab];
  const currentStep = flowSteps[activeStep];

  function selectStep(index: number) {
    setActiveStep((index + flowSteps.length) % flowSteps.length);
  }

  function isPrimaryStep(step: FlowStep) {
    return effectiveRoleFilter === 'all' || step.primaryRoles.includes(effectiveRoleFilter);
  }

  return <div className="help-center">
    <Card
      title="从建人设到成长闭环 · 端到端动态流程图"
      subtitle="光流管道交互图：点击任意节点查看当前版本操作指引与快捷入口，底部虚线弧展示「成长升级与写手进化」闭环。"
      action={
        <div className="help-pipeline-controls">
          <div className="tabs help-role-filter" role="group" aria-label="流程角色视角筛选">
            {visibleRoleFilters.map((item) => (
              <button
                key={item.key}
                type="button"
                className={effectiveRoleFilter === item.key ? 'active' : ''}
                aria-pressed={effectiveRoleFilter === item.key}
                onClick={() => {
                  setRoleFilter(item.key);
                  if (item.key !== 'all') setRoleTab(item.key);
                }}
              >
                {item.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="help-play-btn"
            aria-pressed={playing}
            onClick={() => setPlaying((prev) => !prev)}
          >
            {playing ? <Pause size={14} /> : <Play size={14} />}
            {playing ? '暂停演示' : '自动演示'}
          </button>
        </div>
      }
    >
      <div className="help-pipeline-canvas">
        <svg
          viewBox="0 0 970 206"
          className="help-pipeline-svg"
          role="img"
          aria-label="获客空间六步光流管道动态流程图"
        >
          <defs>
            <marker id="help-flow-arrow" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto">
              <path d="M0,0 L8,4 L0,8 Z" fill="#0d9488" />
            </marker>
          </defs>
          <text x="165" y="26" textAnchor="middle" className="help-zone-label">① 人设与爆款发现</text>
          <text x="485" y="26" textAnchor="middle" className="help-zone-label">② 创作审稿与备媒体</text>
          <text x="805" y="26" textAnchor="middle" className="help-zone-label">③ 分发与人设进化</text>

          {PIPELINE_NODES_X.slice(0, -1).map((x, idx) => {
            const x2 = PIPELINE_NODES_X[idx + 1];
            const isActiveEdge = idx === activeStep;
            const isPassedEdge = idx < activeStep;
            return (
              <g key={x}>
                <line
                  x1={x + 58}
                  y1={92}
                  x2={x2 - 58}
                  y2={92}
                  className={
                    isActiveEdge
                      ? 'help-edge help-edge-active'
                      : isPassedEdge
                        ? 'help-edge help-edge-passed'
                        : 'help-edge'
                  }
                />
                {isActiveEdge && playing && (
                  <circle r="4.5" className="help-edge-orb">
                    <animateMotion dur="1.25s" repeatCount="indefinite" path={`M${x + 58},92 L${x2 - 58},92`} />
                  </circle>
                )}
              </g>
            );
          })}

          <path
            d="M 885 134 C 885 182, 85 182, 85 136"
            fill="none"
            className={playing ? 'help-return-arc help-return-arc-animated' : 'help-return-arc'}
            markerEnd="url(#help-flow-arrow)"
          />
          <rect x="336" y="162" width="298" height="26" rx="13" className="help-return-pill" />
          <text x="485" y="179" textAnchor="middle" className="help-return-text">
            成长闭环：实战沉淀解锁高阶人设与写手规则
          </text>

          {flowSteps.map((step, idx) => {
            const x = PIPELINE_NODES_X[idx];
            const isCurrent = idx === activeStep;
            const dimmed = !isPrimaryStep(step);
            return (
              <g
                key={step.code}
                className={`help-node ${isCurrent ? 'is-active' : ''} ${dimmed ? 'is-dimmed' : ''}`}
                role="button"
                tabIndex={0}
                aria-label={`第 ${idx + 1} 步 ${step.title}：${step.short}`}
                aria-pressed={isCurrent}
                onClick={() => selectStep(idx)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    selectStep(idx);
                  }
                }}
              >
                {isCurrent && playing && (
                  <circle cx={x} cy={92} r={34} className="help-node-pulse" />
                )}
                <rect x={x - 58} y={54} width={116} height={76} rx={14} className="help-node-box" />
                <text x={x} y={76} textAnchor="middle" className="help-node-code">{step.code}</text>
                <text x={x} y={98} textAnchor="middle" className="help-node-title">{step.title}</text>
                <text x={x} y={118} textAnchor="middle" className="help-node-hint">{step.nodeHint}</text>
              </g>
            );
          })}
        </svg>
      </div>

      <div className="help-pipeline-detail" aria-live="polite">
        <div className="help-detail-main">
          <div className="help-detail-head">
            <div className="help-detail-title">
              <span className="badge">{currentStep.code}</span>
              <h3>{currentStep.title} · {currentStep.short}</h3>
            </div>
            <span className="help-step-counter">第 {activeStep + 1} / {flowSteps.length} 步</span>
          </div>
          <p className="help-detail-summary">{currentStep.summary}</p>
          <ul className="help-detail-actions">
            {currentStep.actions.map((item) => <li key={item}>{item}</li>)}
          </ul>
          <div className="help-detail-links">
            {currentStep.links
              .filter((item) => c.can(item.page))
              .map((item, idx) => (
                <button
                  key={item.page}
                  type="button"
                  className={idx === 0 ? 'primary' : ''}
                  onClick={() => c.go(item.page)}
                >
                  {item.label} <ArrowRight size={14} />
                </button>
              ))}
          </div>
        </div>
        <div className="help-detail-side">
          <div>
            <span className="help-tip-label">关键操作提示</span>
            <p className="help-tip-body">{currentStep.tip}</p>
          </div>
          <div className="help-detail-nav">
            <div className="help-step-dots" aria-label="步骤快速切换">
              {flowSteps.map((step, idx) => (
                <button
                  key={step.code}
                  type="button"
                  className={idx === activeStep ? 'active' : ''}
                  aria-label={`切换到 ${step.code} ${step.title}`}
                  onClick={() => selectStep(idx)}
                />
              ))}
            </div>
            <div className="button-row">
              <button type="button" onClick={() => selectStep(activeStep - 1)}>
                <ArrowLeft size={14} /> 上一步
              </button>
              <button type="button" className="primary" onClick={() => selectStep(activeStep + 1)}>
                下一步 <ArrowRight size={14} />
              </button>
            </div>
          </div>
        </div>
      </div>
    </Card>

    <Card
      title="5 阶职业资历与渐进式《老板说明书》"
      subtitle="登录页下拉选择起步阶段，老板档案严格按当前阶段由易到难逐步展示，其余高阶维度随系统使用由「内容分析与成长升级」自动解锁引领。"
    >
      <div className="boss-stage-grid boss-stage-grid-5" style={{ marginBottom: 12 }}>
        {CAREER_STAGE_LIST.map((stage) => (
          <div key={stage.id} className={`boss-stage-card tone-${stage.badgeTone} is-active`} style={{ cursor: 'default' }}>
            <div className="boss-stage-card-head">
              <span className="boss-stage-icon">
                <CareerStageIcon stage={stage.id} size={15} />
              </span>
              <strong>{stage.label}</strong>
              <span className="boss-stage-lv">Lv.{stage.level}</span>
            </div>
            <div className="boss-stage-mode">{stage.personaMode}</div>
            <small>{stage.summary}</small>
          </div>
        ))}
      </div>
      <ul>
        <li><strong>登录校验规则</strong>：账号若已建立老板档案，输入用户名密码可直接登录，系统将根据已有设定自动评估资历；若尚未建立老板档案，则必须先在下拉框选择起步资历后再进入工作台。</li>
        <li><strong>行业确认与示例生成</strong>：在「规则管理 → 老板档案」未填写「所属行业」并点击「确认」前，下方参考示例全部为空；点击「确认」后按所属行业生成专属示例，其中 <strong>Lv.0 破土萌芽</strong> 会同步加载 2 项核心问题（身份标签与想帮谁 + 主推方向选填）。</li>
        <li><strong>分阶隐藏与系统引领</strong>：每个阶段仅展示当前阶段需要完善的项，高阶维度自动隐藏且不支持用户自行跨级填写或修改；当累计过审稿件、手改打磨与媒体实战达标后，系统在「内容分析与成长升级」中解锁下一阶段并自动生成新维度的提炼建议。</li>
        <li><strong>编辑与注销档案</strong>：完成老板档案添加后，顶部操作切换为「编辑档案」和「注销档案」两个按钮；点击「注销档案」需经二次确认，注销后将同步清除老板档案、知识库《老板说明书》与当前职业资历记录。</li>
      </ul>
      {link('writers', '前往老板档案与成长升级')}
    </Card>

    <Card title="角色一页纸速查卡" subtitle="按角色切换查看起步步骤与权限边界，默认定位到你当前身份。">
      <div className="tabs help-role-tabs" role="tablist" aria-label="角色速查卡切换">
        {visibleRoleKeys.map((key) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={effectiveRoleTab === key}
            className={effectiveRoleTab === key ? 'active' : ''}
            onClick={() => setRoleTab(key)}
          >
            {roleCards[key].label}{c.me.role === key ? '（当前）' : ''}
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

    <Card title="双平行系统工作台与共享知识库">
      <p>系统提供<strong>获客系统（公域内容增长）</strong>与<strong>客户关系 CRM（私域线索沉淀）</strong>双平行工作台，共用底层<strong>共享知识库</strong>。首页工作台配有可折叠的「新手 4 步获客指引」和「5 阶人设成长路径条」，10 分钟即可跑通首条获客内容。</p>
      <p>共享知识库按 8 大保险险种主目录（意外险、医疗险、重疾险、定期寿险、终身寿险、年金险、护理险、财产险）共 <strong>20 个末级目录</strong>（医疗险新增<strong>癌症复发险</strong>）归档。支持文档与常见图片格式上传，<strong>单文件 ≤ 50MB、每次批量 ≤ 10 个文件</strong>；上传 ZIP 压缩包前系统自动解压并逐一校验内部文件规范，若存在不合规文件将整批拦截。待核验与模板资料不参与写手事实检索，须由{isAdmin ? '管理员或团队长' : '团队长'}核验通过后生效。</p>
      {link('dashboard', '返回工作台')}{link('knowledge', '进入共享知识库')}
    </Card>

    <Card title="选题库采集、小号高赞爆款与客户线索">
      <p>选择抖音、小红书、视频号，可同时搜索 1–5 个关键词（支持「按人设校准搜索词」自动匹配业务词与排除非目标词）。系统默认勾选<strong>「优先筛选小号高赞爆款」</strong>并按不同平台流量体量执行差异化阈值；若首轮未搜索到符合条件的内容，系统自动将指标要求按 <strong>20% 梯度逐轮放宽</strong>并继续搜索，直至找到可用爆款素材。高级采集参数默认折叠，新手无需调整。</p>
      <p>每条素材点击「查看客户线索」可原地展开全部一级评论与有效需求（问价格 / 问方案 / 要资料且非反对），支持「AI 复判」或「转为选题」。<strong>关联客户需求</strong>用于聚焦某条高意向真实提问作答，<strong>原作品评论</strong>则反映爆款受众的整体痛点分布，二者分工互补。列表中「数据复盘」入口仅对本人手工添加或标记为自有账号发布的内容开放。</p>
      {link('materials', '打开选题库')}
    </Card>

    <Card title="调用写手、审稿与写手进化中心">
      <p>在选题库点击「调用写手」后，系统使用初始化写手基于爆款素材与知识库最新《老板说明书》生成通用母稿；调用完成后当前页下方展示「已生成文案素材」卡片且不影响继续操作。视频转写直接走本机语音识别（不经大模型二次校对），非管理员无需查看原始转写文本。</p>
      <p>在「审稿」中可查看并点击跳转回原始素材对应位置；适配改写支持<strong>复刻口播</strong>（默认已勾选逐字稿确认；Lv.2 渐入佳境前口播骨架分型由系统自动判定，达 Lv.2 后开放自选）与<strong>公众号/贴图/朋友圈风格skill</strong>。审核页自动体检标题、字数、重合度（≤8%）、导流词与敏感词，点击「确认通过」后自动关闭弹窗并流转至「待发布任务」。</p>
      <p>在「规则管理 → <strong>写手进化中心</strong>」中，可点击展开「已沉淀规则」并直接编辑、删减规范条目，持续沉淀团队语感与表达偏好。</p>
      {link('drafts', '进入审稿')}{link('writers', '前往写手进化中心')}
    </Card>

    <Card title="待发布任务：AI 视频、配音、封面与三段式发布">
      <p>已批准稿件进入「待发布任务」后可一键衍生 4 类平台子稿，并选择三种媒体方式：① <strong>本机路径·零上传</strong>（需本机执行端在线，不限大小，图文最多 35 张且可调序）；② <strong>服务端托管上传</strong>（单文件 ≤ 100MB）；③ <strong>AI 根据文案生成视频与封面</strong>（支持像素风默认 9:16、案卷/动画与禅境数字人；视频左上角自动展示金色老板名片并在结尾附标准落款，封面结合当前通用文案标题与所选动画方案同步生成）。</p>
      <p>配音环节支持客户自主选择 <strong>MiniMax 音频</strong> 或 <strong>禅境音频</strong>（禅境数字人与音频共用配置，已支持非管理员账号绑定个人声音环境），选择对应音色后下方即刻展示试听入口。云端数字人等待与本地渲染解耦并发，系统自动清理 HyperFrames 历史渲染缓存。</p>
      <h3>1:1 本机执行端与三段式发布</h3>
      <p>每位运营人员可在「账号与授权」生成一键配对命令对接本机发布端与零上传选片助手，在「发布任务」或「发布日历」安排三段式安全定时发布：</p>
      <ol className="help-flow help-flow-compact" aria-label="三段式自动发布流程图">
        {PUBLISH_FLOW.map((item, idx) => (
          <li
            key={item.step}
            className={`help-flow-step ${idx === publishStep ? 'is-live' : ''}`}
            onClick={() => setPublishStep(idx)}
          >
            <div className="help-flow-head">
              <span className="badge">{item.step}</span>
              <strong>{item.title}</strong>
              <span className="help-flow-code">{item.code}</span>
            </div>
            <p>{item.desc}</p>
          </li>
        ))}
      </ol>
      <p>视频号扫脸核验与离线挂起任务统一在「授权中心」处理与续跑；数据复盘支持导入 CSV / XLSX 报表（幂等覆盖）并导出 Markdown 复盘报告。</p>
      {link('assets', '待发布任务')}{link('ops-accounts', '账号与授权')}{link('ops-calendar', '发布日历')}{link('reports', '数据复盘')}
    </Card>

    <Card title={isAdmin ? '常见问题、密码重置与本地备份' : '常见问题'}>
      <dl>
        <dt>为什么老板档案里看不到全部 12 个问题，或点不了更高的资历阶段？</dt>
        <dd>系统采用渐进式人设成长机制：每个阶段仅展示当前阶段需要填写的项（如 Lv.0 破土萌芽仅需填姓名与行业确认加载 2 项核心），其余高阶维度自动隐藏，不支持手动跨级填写。随着你在系统中过审稿件、手改打磨与生成发布，打开「内容分析与成长升级」即可解锁并按引导完善下一阶段。</dd>
        <dt>为什么进入老板档案时，下方参考示例都是空的？</dt>
        <dd>为避免无关行业示例干扰，未填写「所属行业」并点击「确认」前参考示例保持空白；填好所属行业并点击「确认」后，系统立即按行业生成专属示例（Lv.0 会同步加载 2 项核心问题）。</dd>
        <dt>怎么清空重建老板档案？</dt>
        <dd>完成档案创建后，卡片右上角提供「编辑档案」与「注销档案」两个按钮。点击「注销档案」并再次确认后，将彻底清除老板档案、知识库同步的《老板说明书》及职业资历记录，方便重新开始。</dd>
        <dt>为什么「复刻口播」里的口播骨架分型无法手动修改？</dt>
        <dd>在达到「Lv.2 渐入佳境」之前，口播骨架分型由系统结合标题与正文自动研判，降低新手决策成本；升级至 Lv.2 及以上后自动开放手动选择。</dd>
        <dt>知识已上传，为什么写手没有引用？</dt>
        <dd>检查知识状态是否为「已核验」（待核验和模板资料不参与检索）以及是否放对了 20 个末级目录中的对应分类。</dd>
        <dt>零上传选片无响应 / 视频号卡在扫脸 / 本机离线挂起</dt>
        <dd>确认顶部「本机执行端」绿灯在线（18899 端口可用），零上传文件发布前勿移动删除；视频号发布扫脸二维码与离线挂起续跑均在「运营 → 授权中心」处理。</dd>
        {isAdmin ? (
          <>
            <dt>忘记管理员密码与一致性本地备份</dt>
            <dd>在拥有本机文件权限的项目终端可执行下方命令重置密码或创建完整备份（含数据库、上传资产与加密主密钥 <code>master.key</code>，切勿只复制运行中的 <code>system.db</code>）。恢复前先停止 Web 与 Worker，保留原目录后用完整备份替换 <code>.data</code> 再启动；标记 INCOMPLETE 的备份不可恢复。</dd>
          </>
        ) : (
          <>
            <dt>如何修改登录密码或绑定个人声音？</dt>
            <dd>点击左侧菜单「个人配置」，即可修改登录密码、配置个人微信公众号或绑定禅境个人声音环境。</dd>
          </>
        )}
      </dl>
      {isAdmin && (
        <>
          <pre className="help-command">{`# 一致性完整备份（写入 backups/日期时间/）
uv run --project backend --python 3.12 python -m backend.app.manage backup

# 重置管理员密码（交互输入新密码，撤销旧会话）
uv run --project backend --python 3.12 python -m backend.app.manage reset-password --username admin`}</pre>
          <p className="muted">备份含可解密凭证，请按内部敏感数据保管；API Key 不在帮助页面展示。</p>
        </>
      )}
    </Card>
    <Notice>
      本帮助不触发外部调用。如对当前阶段人设解锁条件有疑问，可随时前往「工作台」或「规则管理」打开「内容分析与成长升级」查看实时进度。
    </Notice>
  </div>;
}
