import { useEffect, useState } from 'react';
import { ArrowLeft, ArrowRight, Pause, Play } from 'lucide-react';
import { Card, Notice } from '../components/ui';
import type { Ctx } from '../context';
import DiscoveryRules from './DiscoveryRules';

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
      title: '建底座',
      short: '知识库 + 专属写手',
      nodeHint: '知识库 / 写手',
      summary: '上传业务资料到 8 大险种末级目录并提交核验，完成写手 12 问启用专属 Skill。',
      actions: isAdmin
        ? [
            '队员：在「知识库」选末级目录上传条款/案例，填「规则管理」老板档案 12 问生成老板说明书。',
            '团队长 / 管理员：核对有效期后点击「核验通过」，并审核启用写手。',
            '管理员：完成 AI 模型、TikHub 采集、音频配置、封面生图与数字人等系统设置。',
          ]
        : [
            '队员：在「知识库」选末级目录上传条款/案例，填「规则管理」老板档案 12 问生成老板说明书。',
            '团队长：核对有效期后点击「核验通过」，并审核启用写手。',
          ],
      tip: '未核验知识不会被写手引用；修订或过期已核验知识会自动撤销关联稿件批准状态。',
      primaryRoles: isAdmin ? ['admin', 'leader', 'member'] : ['leader', 'member'],
      links: isAdmin
        ? [
            { page: 'knowledge', label: '前往知识库' },
            { page: 'writers', label: '前往规则管理' },
            { page: 'settings', label: '系统设置' },
          ]
        : [
            { page: 'knowledge', label: '前往知识库' },
            { page: 'writers', label: '前往规则管理' },
          ],
    },
    {
      code: '02',
      title: '搜爆款',
      short: '多平台采集 + 挖需求',
      nodeHint: '选题库 / 线索',
      summary: '输入 1–5 个关键词并行采集抖音、小红书、视频号作品、博主与评论，视频自动排队提取逐字稿。',
      actions: [
        '每位账号享有独立每日采集配额，互不占用；按倍数、起量、低粉高赞筛选优质素材。',
        '一级评论自动入库并在每条素材的「查看客户线索」下拉展开，标注问价格 / 要资料 / 问方案等有效需求。',
        '点爆款素材「调用写手」或展开评论点「转为选题」，直接带上下文发起创作。',
      ],
      tip: '调用写手前可按需核对或补充对标逐字稿，也可直接手工录入原创素材并转为审稿稿件。',
      primaryRoles: ['member'],
      links: [
        { page: 'materials', label: '打开选题库' },
        { page: 'authors', label: '查看对标博主' },
      ],
    },
    {
      code: '03',
      title: '写与审',
      short: '规则体检 + 合规批准',
      nodeHint: '审稿工作台',
      summary: '结合共享知识与专属写手生成初稿，自动体检字数、重合度（≤8%）与导流红线，核验事实后批准。',
      actions: [
        '队员：按规则体检消除导流词、压低重合度、一键清理排版标记并核对引用知识。',
        isAdmin
          ? '团队长 / 管理员：核查数字、政策、条款事实状态后点击「批准通过」。'
          : '团队长：核查数字、政策、条款事实状态后点击「批准通过」。',
        '支持在审稿页快捷改写并保留完整版本历史，避免覆盖前序成果。',
      ],
      tip: '存在阻塞体检项时无法批准；稿件批准后自动进入「待发布任务」等待制备媒体。',
      primaryRoles: isAdmin ? ['admin', 'leader', 'member'] : ['leader', 'member'],
      links: [{ page: 'drafts', label: '进入审稿' }],
    },
    {
      code: '04',
      title: '备媒体',
      short: '衍生子稿 + AI 视频封面',
      nodeHint: '待发布任务',
      summary: '已批准稿件可一键衍生 4 类平台子稿，自主零上传选片或按文案自动生成视频与多比例高清封面。',
      actions: [
        '自主上传：配对本机执行端后支持本地路径零上传登记大视频，图文支持多图调序。',
        'AI 生成：可选像素风、蓝书讲解或数字人，自动生成所选 3:4 / 4:3 封面（可多选或不选）。',
        '配音统一采用系统音频服务，支持默认男女声与声音克隆（默认音色或临时参考音频）。',
      ],
      tip: '预览确认视频与封面后，点击「发送到发布任务」即可自动带入稿件正文与媒体。',
      primaryRoles: ['member'],
      links: [{ page: 'assets', label: '前往待发布任务' }],
    },
    {
      code: '05',
      title: '配对发',
      short: '本机执行端 + 三段式发布',
      nodeHint: '账号 / 定时发',
      summary: '1:1 配对本机执行端同步多平台业务账号，通过任务列表或发布日历安排三段式安全定时发布。',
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
      title: '做复盘',
      short: '数据回流 + 写手进化',
      nodeHint: '复盘 / 规则',
      summary: '跟踪作品趋势、监控告警与导入平台报表复盘，把人工改稿差异沉淀为写手规则反哺下一轮创作。',
      actions: [
        '在「作品与数据」「监控与告警」查看账号健康度、流速报告与异常作品提醒。',
        '在「数据复盘」导入平台 CSV / Excel 报表（幂等覆盖），结合客户线索评估转化效果。',
        '在「规则管理」基于知识库或老板日常口播文件提交完善建议，采纳后持续优化 8 个默认写手规则。',
      ],
      tip: '每周固定一次复盘回流，写手表达会越来越贴合团队真实风格与高转化结构。',
      primaryRoles: isAdmin ? ['admin', 'leader'] : ['leader'],
      links: [
        { page: 'ops-posts', label: '作品与数据' },
        { page: 'reports', label: '数据复盘' },
        { page: 'writers', label: '沉淀写手规则' },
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
      scope: '全部团队与全员数据 · 独享系统设置、用户管理、权限控制与操作日志',
      summary: '负责首次初始化外部服务、配置成员账号与权限矩阵、以及定期备份。',
      steps: [
        '首次用 admin / admin 登录后，立即在「用户管理」修改为 10 位以上新密码。',
        '在「系统设置」配置 AI 模型（/v1 地址与 Key）和 TikHub 采集（Key 与每账号独立日预算）并启用。',
        '按需配置飞书同步、像素/蓝书视频生成、音频配置、封面生图、数字人与发布执行器窗口参数。',
        '在「用户管理 → 账号与团队 / 权限控制」建成员账号，分配团队与角色菜单权限。',
        '协助核验知识库资料、审批写手与稿件，每周在终端运行一次完整数据备份。',
      ],
      tips: [
        '保存外部密钥成功不代表接口已联通，建议用「测试连接」或小范围任务实测。',
        '修改用户角色、密码或停用账号会立即撤销该用户既有登录会话。',
      ],
    },
    leader: {
      label: '团队长',
      scope: '本人 + 本团队队员数据 · 拥有核验知识、启用写手、批准稿件与采纳规则权限',
      summary: '负责把关团队知识事实与稿件合规质量，高效协同队员开展内容生产。',
      steps: [
        '进入「知识库」核查团队上传的保险条款与案例，设置有效期后点击「核验通过」。',
        '在「规则管理」审核启用队员生成的老板档案，或采纳默认写手增强规则。',
        '在「审稿」核对数字、条款、重合度与导流红线，确认事实状态后点击「批准通过」。',
        '定期查看「作品与数据」「监控与告警」「数据复盘」，推动团队写手规则持续迭代。',
      ],
      tips: isAdmin
        ? [
            '修改已核验知识正文会撤销引用稿件的批准状态，提醒团队及时复核关联排期。',
            '团队长无权修改系统设置或 API Key，需调整外部服务请联系管理员。',
          ]
        : [
            '修改已核验知识正文会撤销引用稿件的批准状态，提醒团队及时复核关联排期。',
          ],
    },
    member: {
      label: '队员',
      scope: isAdmin
        ? '本人数据 + 团队长分享的只读数据 · 在管理员开放的功能菜单内开展内容生产与发布'
        : '本人数据 + 团队长分享的只读数据 · 在已授权的功能菜单内开展内容生产与发布',
      summary: '负责日常搜爆款、挖需求、调用写手改稿自检、配对本机执行端与媒体排期。',
      steps: [
        isAdmin
          ? '在「知识库」选对 8 大险种下的末级目录上传资料，提交后联系管理员或团队长核验。'
          : '在「知识库」选对 8 大险种下的末级目录上传资料，提交后联系团队长核验。',
        '在「规则管理」填写老板档案 12 问（悬停「?」可查看并复制示例）生成老板说明书，自动同步入知识库与默认写手首条规则。',
        '在「选题库」用 1–5 关键词搜爆款（本人独立日配额），或在「客户线索」筛有效需求调用写手改写。',
        isAdmin
          ? '在「审稿」消除字数、重合度（≤8%）与导流词阻塞项，提请管理员或团队长核验并批准。'
          : '在「审稿」消除字数、重合度（≤8%）与导流词阻塞项，提请团队长核验并批准。',
        '在「待发布任务」配好媒体（零上传选片或 AI 生成视频封面），再到「发布任务」安排发布。',
      ],
      tips: [
        isAdmin
          ? '队员不能自行核验知识、启用写手或批准稿件；若缺少某个菜单，请联系管理员授权。'
          : '队员不能自行核验知识、启用写手或批准稿件，请提交后交由团队长审核处理。',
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
      title="从采集到运营 · 端到端动态流程图"
      subtitle="光流管道交互图：点击任意节点查看操作指引与快捷入口，底部虚线弧展示「复盘沉淀写手规则」闭环。"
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
          <text x="165" y="26" textAnchor="middle" className="help-zone-label">① 发现与准备</text>
          <text x="485" y="26" textAnchor="middle" className="help-zone-label">② 内容生产与审核</text>
          <text x="805" y="26" textAnchor="middle" className="help-zone-label">③ 分发与复盘闭环</text>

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
          <rect x="358" y="162" width="254" height="26" rx="13" className="help-return-pill" />
          <text x="485" y="179" textAnchor="middle" className="help-return-text">
            闭环回流：改稿证据反哺专属写手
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
            <span className="help-tip-label">新手避坑提示</span>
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

    <Card title="首次使用与角色权限">
      {isAdmin ? (
        <>
          <ol>
            <li>首次启动使用默认账号 <code>admin</code> / <code>admin</code> 登录后，管理员应立即在「用户管理」修改为至少 10 位新密码，并配置成员角色与功能权限；团队长在「数据分享」中配置本团队只读共享对象。</li>
            <li>管理员在系统设置配置 AI 模型地址（含 <code>/v1</code>）、模型名与 API Key，以及 TikHub API Key 和每账号独立每日调用预算；队员与团队长无权读取或修改系统设置。</li>
            <li>成员将业务资料导入共享知识库的末级目录（8 大保险险种、19 个末级目录）。管理员或团队长核验通过后，写手才会按任务检索引用。</li>
            <li>在「规则管理」填写老板档案 12 问生成老板说明书（自动存入知识库并同步为默认写手首条规则）；随后在选题库点「调用写手」核对逐字稿并提交。</li>
          </ol>
          <button type="button" onClick={() => c.go('settings')}>打开管理员设置</button>
        </>
      ) : (
        <>
          <ol>
            <li>首次登录后可在「个人配置」修改登录密码，并按需配置个人微信公众号、声音克隆或禅境数字人。</li>
            <li>成员将业务资料导入共享知识库的末级目录（8 大保险险种、19 个末级目录）。团队长核验通过后，写手才会按任务检索引用。</li>
            <li>在「规则管理」填写老板档案 12 问生成老板说明书（自动存入知识库并同步为默认写手首条规则）；随后在选题库点「调用写手」核对逐字稿并提交。</li>
          </ol>
          <p className="muted">团队长可核验知识、启用写手与批准稿件；队员可在已授权功能范围内整理素材、生产内容并安排发布。</p>
        </>
      )}
    </Card>

    <Card title="找内容、发现博主与采集边界">
      <p>选择抖音、小红书、视频号，可同时搜索 1 至 5 个关键词（建议组合业务词、客户问题词、场景词，用逗号、顿号或换行分隔，英文短语保留空格）。小红书同时支持图文和视频笔记。</p>
      <p>按作品内容发现作者，不等于全平台用户搜索。展开「采集范围」可设页数、作品数与每作品一级评论页数；视频入库后自动在后台排队转写逐字稿，转写完成的素材行可直接点「数据复盘」。重复平台 ID 在同一归属范围去重，昵称相同不合并。</p>
      <p>调用上界包含搜索分页、必要作品详情、评论与可选抖音作者详情。失败请求与逐字稿提取同样计入当前账号独立日预算（各用户互不占用），实际计费以服务商账单为准。</p>
      <p>博主分层由人工选择，「我的账号」与停用博主不进入对标推荐，但搜索仍可能命中并正常计次。粉丝未知时不推断低粉高赞。</p>
      {link('materials', '开始关键词搜索')}
    </Card>

    <Card title="理解作品推荐">
      <p>
        {isAdmin
          ? '关键词搜索按平台、发布时间、排序和调用范围入库作品与一级评论。列表使用当前作品推荐规则评估已入库素材，管理员可在系统设置修改阈值。'
          : '关键词搜索按平台、发布时间、排序和调用范围入库作品与一级评论。列表按当前生效的作品推荐规则评估已入库素材。'}
      </p>
      <DiscoveryRules version={c.version} isAdmin={isAdmin} />
    </Card>

    <Card title="评论标签与有效需求">
      <p>在选题库每条素材的「互动数据」列点击「查看客户线索」，可在当前位置下拉展开该作品对应的全部客户评论，支持按全部 / 有效需求 / S·A 级快速筛选，并保留原话、规则依据、AI复判与人工修正。</p>
      <p>问价格、问方案或要资料，且评论类型为非反对，归入有效需求。重采和本地重分析均保留人工修正标签。</p>
      <p>可直接在下拉评论中点击「AI复判」「转为选题」建稿，或在调用写手时勾选作为需求依据。实际跟进前请人工核实需求、业务匹配与联系路径。</p>
      {link('materials', '打开选题库')}
    </Card>

    <Card title="知识库与写手 Skill">
      <p>共享知识库按 8 大保险险种主目录（意外险、医疗险、重疾险、定期寿险、终身寿险、年金险、护理险、财产险）共 19 个末级目录归档。上传单文件 ≤ 20MB，每批 ≤ 200 文件、解压 ≤ 80MB；扫描 PDF 需先 OCR。每批须指定一个末级目录，经去重预览后确认导入。</p>
      <p>模板资料与「待核验」资料不参与写手事实检索，须由{isAdmin ? '管理员或团队长' : '团队长'}核验并按需设置有效期。修订、删除或过期已核验知识时，所有关联稿件的批准自动失效，未发排期须重新复核。</p>
      <p>在「规则管理」可完善老板档案并生成《老板说明书》（自动存入知识库「1-老板说明书/老板说明书」并同步为默认写手首条生效规则）；8 个默认写手均已内置去 AI 味儿约束，支持基于知识库内容或上传老板日常口播文件解析提交完善建议。</p>
      {link('knowledge', '导入知识')}{link('writers', '管理写手')}
    </Card>

    <Card title="改写、审稿与媒体制备">
      <p>
        {isAdmin
          ? '在选题库点「调用写手」，系统优先用本机 Whisper（或管理员配置的备用服务）自动转写视频音轨；转写失败可重试或手工粘贴逐字稿。若暂未配置 AI 模型，可导出提示包到外部写作后再到审稿页新建导入。'
          : '在选题库点「调用写手」，系统自动转写视频音轨；转写失败可重试或手工粘贴逐字稿。也可按需导出提示包到外部写作后再到审稿页新建导入。'}
      </p>
      <p>审稿页自动体检 5 类红线：标题与正文必填（口播标题 ≤ 16 字，简述 ≤ 500 字）；如提供对标逐字稿则自动核查标题、首句与连续 8 字重合度（默认 ≤ 8%）；拦截导流词并同步检查敏感词表；一键清理排版标记并支持 AI 修改建议；核实具体事实后再由{isAdmin ? '管理员或团队长' : '团队长'}「批准通过」。</p>
      <p>已批准稿件进入「待发布任务」：可使用提词器，或一键衍生 4 类平台子稿（原创口播、公众号、图文贴、朋友圈）。媒体关联支持三种方式：① <strong>本机路径·零上传</strong>（需本机执行端在线，不限大小，图文最多 35 张且可调序）；② <strong>服务端托管上传</strong>（单文件 ≤ 100MB，公众号封面必走此方式）；③ <strong>AI 根据文案生成视频与封面</strong>（像素风讲解 9:16、蓝书讲解 16:9 或数字人 9:16；配音 1.2 倍速，统一使用系统音频服务默认男女声或声音克隆；生成视频同时自动生成所选 3:4 / 4:3 高清封面，支持多选或不选）。</p>
      {link('drafts', '进入审稿')}{link('assets', '待发布任务')}
    </Card>

    <Card title={isAdmin ? '飞书、发布与数据复盘' : '发布与数据复盘'}>
      {isAdmin && (
        <>
          <h3>本地 → 飞书</h3>
          <p>在「系统设置 → 飞书」填写多维表格或知识空间链接，选择应用 App ID / Secret 或本机已授权飞书 CLI。先读取实际字段并按需补齐同步文本列，保留既有字段与公式。同步为本地到飞书单向镜像；若远端已映射字段被改动引发冲突会暂停，核对差异后再重试。</p>
        </>
      )}
      <h3>运营发布与多模式执行</h3>
      <p>当前采用 <strong>1:1 本机伴生执行端</strong> 架构：每位运营人员点击右上角「本机执行端」状态胶囊（或在「账号与授权」）生成一键安装配对命令，在本机运行后自动对接 <code>127.0.0.1:3199</code> 桌面发布端并开启 <code>127.0.0.1:18899</code> 零上传选片助手。更换电脑重新配对时旧节点自动吊销。</p>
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
      <p>发布支持服务器定时、平台原生定时、定时/立即推草稿箱与人工发布，发布日历支持月/周视图与拖拽改期；公众号首期推入官方草稿箱并标为草稿态，人工群发后补录公开链接。视频号扫脸验证与本机离线挂起任务统一在「授权中心」处理。单账号默认每日发布 ≤ 3 条；「评论与私信」默认只读，开启写开关后须人工确认外发；线上删除作品暂不开放。</p>
      <p>数据复盘支持按单素材或全局导入 CSV / XLSX（先预览再写入，同账号、平台、作品、日期幂等覆盖），并可一键导出 Markdown 复盘报告。评论热度、线索量与实际成交需分别判断。</p>
      {link('ops-accounts', '账号与授权')}{link('ops-calendar', '发布日历')}{link('reports', '数据复盘')}
    </Card>

    <Card title={isAdmin ? '常见问题、密码重置与本地备份' : '常见问题'}>
      <dl>
        <dt>知识已上传，为什么写手没有引用？</dt>
        <dd>检查知识状态是否为「已核验」（待核验和模板资料不参与检索）、是否已过有效期、以及是否放对了末级目录。</dd>
        <dt>审稿页「批准通过」按钮点不了，或已批准稿件退回待审？</dt>
        <dd>只有{isAdmin ? '管理员和团队长' : '团队长'}可批准；存在阻塞体检项（如事实仍为待核实、重合度超 8%、命中导流词、复刻字数差不符 10%–20%）时需先修订保存。编辑稿件升版或所引用知识发生变更/过期时，系统会自动撤销旧批准要求复核。</dd>
        {isAdmin ? (
          <>
            <dt>配置未启用 / 预算耗尽</dt>
            <dd>每个账号享有独立的每日采集配额；如本人当日配额耗尽或服务未启用，可联系管理员检查服务开关、凭证、日预算上限与平台账单。任务部分完成时已有数据保留。</dd>
          </>
        ) : (
          <>
            <dt>当日采集额度用尽怎么办？</dt>
            <dd>每个账号享有独立的每日采集配额，当日用完后次日自动重置；已入库视频的逐字稿重试提取优先使用本机转写，不占用每日搜索配额。任务部分完成时已有数据保留。</dd>
          </>
        )}
        <dt>倍数未知 / 时间待核实</dt>
        <dd>检查有效点赞样本是否至少 3 条、中位数是否大于 0，发布时间是否缺失或在未来；单次采集没有涨赞，这些提示不代表作品质量差。</dd>
        <dt>零上传选片无响应 / 视频号卡在扫脸 / 本机离线挂起</dt>
        <dd>确认顶部「本机执行端」绿灯在线（18899 端口可用），零上传文件发布前勿移动删除；视频号发布扫脸二维码与离线挂起续跑均在「运营 → 授权中心」处理。</dd>
        {isAdmin ? (
          <>
            <dt>忘记管理员密码与一致性本地备份</dt>
            <dd>在拥有本机文件权限的项目终端可执行下方命令重置密码或创建完整备份（含数据库、上传资产与加密主密钥 <code>master.key</code>，切勿只复制运行中的 <code>system.db</code>）。恢复前先停止 Web 与 Worker，保留原目录后用完整备份替换 <code>.data</code> 再启动；标记 INCOMPLETE 的备份不可恢复。</dd>
          </>
        ) : (
          <>
            <dt>如何修改登录密码？</dt>
            <dd>点击左侧菜单「个人配置 → 修改密码」，验证原密码后即可更新登录密码。</dd>
          </>
        )}
      </dl>
      {isAdmin && (
        <>
          <pre className="help-command">{`# 一致性完整备份（写入 backups/日期时间/）
uv run --project backend --python 3.12 python -m backend.app.manage backup

# 重置管理员密码（交互输入新密码，撤销旧会话）
uv run --project backend --python 3.12 python -m backend.app.manage reset-password --username admin`}</pre>
          <p className="muted">备份含可解密凭证，请按内部敏感数据保管；API Key 不在帮助页面展示。完整新手文档见项目 <code>docs/新手使用说明与操作流程图.md</code>。</p>
        </>
      )}
    </Card>
    <Notice>
      {isAdmin
        ? '本帮助不触发外部调用。知识引用次数提醒、排期冲突自动拦截、双向飞书协作和线上删除作品功能当前不作为已上线能力。'
        : '本帮助不触发外部调用。知识引用次数提醒、排期冲突自动拦截和线上删除作品功能当前不作为已上线能力。'}
    </Notice>
  </div>;
}
