import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  Check,
  Copy,
  HelpCircle,
  Lock,
  MessageSquarePlus,
  Pencil,
  Sparkles,
  Trash2,
  Wand2,
  X,
} from 'lucide-react';
import { api, patch, post, type Row } from '../api';
import { Card, Field, Modal, getError } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import {
  CAREER_STAGE_LIST,
  CareerGrowthModal,
  CareerStageIcon,
  getCareerStageMeta,
  type CareerStageId,
} from '../components/CareerStageKit';
import { useRows, type Ctx } from '../context';

const STATUS: Record<string, string> = {
  draft: '草稿',
  compiled: '待审核',
  active: '可用',
  stale: '需更新',
  archived: '已归档',
};
const STAGE_VISIBLE_FALLBACK: Record<CareerStageId, number[]> = {
  starter: [0, 2],
  novice: [0, 2, 1, 7],
  rising: [0, 2, 1, 7, 4, 6, 11],
  veteran: [0, 2, 1, 7, 4, 6, 11, 3, 5],
  master: [0, 2, 1, 7, 4, 6, 11, 3, 5, 8, 9, 10],
};
const STAGE_REQUIRED_FALLBACK: Record<CareerStageId, number[]> = {
  starter: [0],
  novice: [0, 1, 7],
  rising: [0, 2, 1, 7, 4, 6],
  veteran: [0, 2, 1, 7, 4, 6, 3],
  master: [0, 2, 1, 7, 4, 6, 3, 5],
};
const PLATFORM_QUICK_CHIPS = ['视频号', '抖音', '小红书', '公众号'] as const;

interface QuestionGuide {
  tip: string;
  example: string;
  placeholder?: string;
}

function QuestionHint({
  displayNo,
  guide,
  hasIndustry,
  industryLabel,
  onCopySuccess,
}: {
  displayNo: number;
  guide?: QuestionGuide;
  hasIndustry: boolean;
  industryLabel?: string;
  onCopySuccess: (msg: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const closeTimer = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (closeTimer.current) window.clearTimeout(closeTimer.current);
    };
  }, []);

  if (!guide || (!guide.tip && (!hasIndustry || !guide.example))) return null;

  const scheduleClose = () => {
    if (closeTimer.current) window.clearTimeout(closeTimer.current);
    closeTimer.current = window.setTimeout(() => setOpen(false), 180);
  };
  const cancelClose = () => {
    if (closeTimer.current) {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = null;
    }
    setOpen(true);
  };

  async function copyExample() {
    if (!hasIndustry || !guide?.example) return;
    try {
      await navigator.clipboard.writeText(guide.example);
      setCopied(true);
      onCopySuccess(`第 ${displayNo} 项示例已复制`);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      onCopySuccess('请直接选中示例文字手动复制');
    }
  }

  return (
    <span
      className="q-hint-wrap"
      onMouseEnter={cancelClose}
      onMouseLeave={scheduleClose}
    >
      <button
        type="button"
        className="q-hint-trigger"
        aria-label={`第${displayNo}项填写提示与示例`}
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        onFocus={cancelClose}
      >
        <HelpCircle size={13} strokeWidth={2.1} />
      </button>
      {open && (
        <div
          className="q-hint-popover"
          role="tooltip"
          onMouseEnter={cancelClose}
          onMouseLeave={scheduleClose}
        >
          {guide.tip && (
            <div className="q-hint-section">
              <div className="q-hint-title">
                填写说明{industryLabel ? ` · ${industryLabel}` : ''}
              </div>
              <p>{guide.tip}</p>
            </div>
          )}
          {hasIndustry && guide.example ? (
            <div className="q-hint-section">
              <div className="q-hint-example-head">
                <span className="q-hint-title">
                  参考示例{industryLabel ? `（${industryLabel}）` : ''}
                </span>
                <button type="button" className="q-hint-copy-btn" onClick={copyExample}>
                  {copied ? <Check size={12} /> : <Copy size={12} />}
                  {copied ? '已复制' : '复制示例'}
                </button>
              </div>
              <div className="q-hint-example-box">{guide.example}</div>
            </div>
          ) : (
            <div className="q-hint-section">
              <p className="muted">请先在上方填写「所属行业」并点击「确认」，系统将按行业生成专属参考示例。</p>
            </div>
          )}
        </div>
      )}
    </span>
  );
}

interface WriterForm {
  name: string;
  industry: string;
  career_stage: CareerStageId;
  answers: string[];
}

function writerForm(
  writer?: Row,
  fallbackStage: CareerStageId = 'starter',
  visibleIndices?: readonly number[],
  stageDefaults?: Record<string, string>,
): WriterForm {
  const stage = (writer?.career_stage as CareerStageId | undefined) || fallbackStage;
  const visibleSet = new Set(visibleIndices && visibleIndices.length ? visibleIndices : STAGE_VISIBLE_FALLBACK[stage]);
  return {
    name: writer?.name || '',
    industry: writer?.industry || '',
    career_stage: stage,
    answers: Array.from({ length: 12 }, (_, index) => {
      if (writer) return writer?.answers?.[index] || '';
      if (!visibleSet.has(index)) return '';
      return stageDefaults?.[String(index)] ?? '';
    }),
  };
}

interface Props {
  c: Ctx;
  onRewrite?: (writerId: string) => void;
}

export default function WriterProfiles({ c, onRewrite }: Props) {
  const writers = useRows('/writers', c.version);
  const [refs, setRefs] = useState<Row | null>(null);
  const [selectedId, setSelected] = useState('');
  const [saved, setSaved] = useState<Row | null>(null);
  const [changes, setChanges] = useState<{ fields: WriterForm; version?: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [isEditing, setIsEditing] = useState(false);
  const [deregisterOpen, setDeregisterOpen] = useState(false);
  const [activeGuides, setActiveGuides] = useState<QuestionGuide[] | null>(null);
  const [confirmedIndustry, setConfirmedIndustry] = useState('');
  const [guidesLoading, setGuidesLoading] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(true);
  const [activeStage, setActiveStage] = useState<CareerStageId>(
    () => ((c.me.career?.stage as CareerStageId | undefined) || 'starter'),
  );
  const [stageQuestions, setStageQuestions] = useState<string[] | null>(null);
  const [stageVisibleIndices, setStageVisibleIndices] = useState<number[] | null>(null);
  const [stageReqIndices, setStageReqIndices] = useState<number[] | null>(null);
  const [stageNewIndices, setStageNewIndices] = useState<number[]>([]);
  const [stageSwitching, setStageSwitching] = useState(false);
  const [starterLoading, setStarterLoading] = useState(false);
  const [hotQuestionsLoading, setHotQuestionsLoading] = useState(false);
  const [growthModalOpen, setGrowthModalOpen] = useState(false);
  const lastAutoFilledRef = useRef<Record<string, string>>({});

  const isAdmin = c.me.role === 'admin';
  const canManage = c.me.role !== 'member';

  useEffect(() => {
    let active = true;
    const initStage = (c.me.career?.stage as CareerStageId | undefined) || activeStage;
    api<Row>(`/writers/reference?career_stage=${encodeURIComponent(initStage)}`)
      .then((result) => {
        if (!active) return;
        setRefs(result);
        if (result?.career_stage) setActiveStage(result.career_stage as CareerStageId);
        if (Array.isArray(result?.questions)) setStageQuestions(result.questions);
        if (Array.isArray(result?.visible_indices)) setStageVisibleIndices(result.visible_indices);
        if (Array.isArray(result?.required_indices)) setStageReqIndices(result.required_indices);
        if (Array.isArray(result?.new_indices)) setStageNewIndices(result.new_indices);
      })
      .catch(() => {
        if (active) c.notify('老板档案问题库加载失败，请刷新重试');
      });
    return () => {
      active = false;
    };
  }, []);

  const activeWriters = writers.filter((w) => w.status !== 'archived');
  const choices = saved && !activeWriters.some((writer) => writer.id === saved.id)
    ? [saved, ...activeWriters]
    : activeWriters;

  // Auto-select the user's existing Boss Profile so completed accounts immediately show 编辑档案 / 注销档案
  useEffect(() => {
    if (selectedId && choices.some((w) => w.id === selectedId)) return;
    if (choices.length > 0) {
      const own = choices.find((w) => w.owner_id === c.me.id || w.created_by === c.me.id) || choices[0];
      setSelected(own.id);
      setIsEditing(false);
    } else if (selectedId) {
      setSelected('');
    }
  }, [choices.length, selectedId, c.me.id]);

  const loaded = choices.find((writer) => writer.id === selectedId);
  const current = saved && saved.id === selectedId && (!loaded || saved.version > loaded.version) ? saved : loaded;
  const canModifyRecord = !current || (
    !current.read_only
    && current.status !== 'archived'
    && (canManage || (current.created_by === c.me.id && !current.approved_by))
  );
  const canDeregister = Boolean(
    current && (canManage || current.owner_id === c.me.id || current.created_by === c.me.id),
  );
  const isEditingForm = !current ? true : (canModifyRecord && isEditing);
  const readyToUse = current?.status === 'active' && !changes && !isEditing;

  const visibleIndices: readonly number[] = (stageVisibleIndices && stageVisibleIndices.length)
    ? stageVisibleIndices
    : (Array.isArray(refs?.visible_indices) && refs.visible_indices.length
      ? refs.visible_indices
      : STAGE_VISIBLE_FALLBACK[activeStage]);
  const coreIndices: readonly number[] = (stageReqIndices && stageReqIndices.length)
    ? stageReqIndices
    : (Array.isArray(refs?.required_indices) && refs.required_indices.length
      ? refs.required_indices
      : STAGE_REQUIRED_FALLBACK[activeStage]);
  const stageDefaultsMap: Record<string, string> | undefined =
    refs?.career_stages?.find((s: Row) => s.id === activeStage)?.default_answers || refs?.default_answers;

  const data = changes?.fields ?? writerForm(current, activeStage, visibleIndices, stageDefaultsMap);
  const effectiveQuestions: string[] = (stageQuestions && stageQuestions.length === 12)
    ? stageQuestions
    : (Array.isArray(refs?.questions) ? refs.questions : []);
  const coreCompleted = coreIndices.filter((idx) => (data.answers[idx] || '').trim()).length;
  const visibleCompleted = visibleIndices.filter((idx) => (data.answers[idx] || '').trim()).length;
  const hiddenCount = Math.max(0, 12 - visibleIndices.length);
  const lengthLimit = (data.answers[10] || '').trim();
  const validLimit = !lengthLimit || (/^[0-9]+$/.test(lengthLimit) && Number(lengthLimit) >= 1 && Number(lengthLimit) <= 10000);
  const questionGuides: QuestionGuide[] = activeGuides ?? (Array.isArray(refs?.question_guides) ? refs.question_guides : []);
  const trimmedIndustry = data.industry.trim();
  const hasConfirmedIndustry = Boolean(confirmedIndustry);
  const industryDirty = Boolean(trimmedIndustry) && trimmedIndustry !== confirmedIndustry;
  const activeStageMeta = getCareerStageMeta(activeStage);
  const userCareer = c.me.career || refs?.user_career || null;
  const userStageLevel = getCareerStageMeta(userCareer?.stage || activeStage).level;

  async function applyIndustryGuides(
    industryText: string,
    opts?: { notify?: boolean; openSection?: boolean; stageOverride?: CareerStageId; applyAutofill?: boolean },
  ) {
    const clean = industryText.trim();
    const targetStage = opts?.stageOverride || activeStage;
    setGuidesLoading(true);
    try {
      const res = await post('/writers/question-guides', { industry: clean, career_stage: targetStage });
      if (Array.isArray(res?.guides) && res.guides.length === 12) {
        setActiveGuides(res.guides);
        setConfirmedIndustry(clean);
        if (Array.isArray(res?.questions) && res.questions.length === 12) setStageQuestions(res.questions);
        if (Array.isArray(res?.visible_indices)) setStageVisibleIndices(res.visible_indices);
        if (Array.isArray(res?.required_indices)) setStageReqIndices(res.required_indices);
        if (Array.isArray(res?.new_indices)) setStageNewIndices(res.new_indices);

        // Lv.0 破土萌芽: confirming industry synchronously populates the 2 core questions
        const autoFill: Record<string, string> = res?.auto_fill_answers || {};
        const autoKeys = Object.keys(autoFill);
        let didAutofill = false;
        if (opts?.applyAutofill && clean && autoKeys.length > 0 && isEditingForm) {
          const nextAnswers = [...data.answers];
          autoKeys.forEach((k) => {
            const idx = Number(k);
            const curVal = (nextAnswers[idx] || '').trim();
            const prevAuto = (lastAutoFilledRef.current[k] || '').trim();
            if (Number.isInteger(idx) && idx >= 0 && idx < 12 && (!curVal || curVal === prevAuto)) {
              nextAnswers[idx] = autoFill[k];
              didAutofill = true;
            }
          });
          lastAutoFilledRef.current = { ...autoFill };
          if (didAutofill) {
            changeFields({ industry: clean, career_stage: targetStage, answers: nextAnswers });
          }
        }

        if (opts?.openSection) setDetailsOpen(true);
        if (opts?.notify) {
          if (didAutofill) {
            c.notify(
              `已按「${clean}」同步加载「${getCareerStageMeta(targetStage).label}」${autoKeys.length} 项核心问题，可微调后直接生成《老板说明书》`,
            );
          } else if (clean) {
            c.notify(`已按「${clean} · ${getCareerStageMeta(targetStage).label}」生成填写提示与参考示例`);
          }
        }
      }
    } catch (err) {
      if (opts?.notify) c.notify(getError(err));
    } finally {
      setGuidesLoading(false);
    }
  }

  async function switchCareerStage(nextStage: CareerStageId) {
    if (!isAdmin || stageSwitching || busy) return;
    setStageSwitching(true);
    setActiveStage(nextStage);
    try {
      await api('/career/stage', {
        method: 'PUT',
        body: JSON.stringify({ stage: nextStage, reason: '管理员在老板档案页面切换职业级别' }),
      });
      const stageCfg = refs?.career_stages?.find((s: Row) => s.id === nextStage);
      const nextVisible: number[] = Array.isArray(stageCfg?.visible_indices)
        ? stageCfg.visible_indices
        : STAGE_VISIBLE_FALLBACK[nextStage];
      const defaults: Record<string, string> = stageCfg?.default_answers || {};
      const nextAnswers = [...data.answers];
      let filledDefault = false;
      Object.entries(defaults).forEach(([k, val]) => {
        const idx = Number(k);
        if (nextVisible.includes(idx) && !nextAnswers[idx]?.trim() && val) {
          nextAnswers[idx] = val;
          filledDefault = true;
        }
      });
      if (isEditingForm && (filledDefault || data.career_stage !== nextStage)) {
        changeFields({ career_stage: nextStage, answers: nextAnswers });
      }
      await applyIndustryGuides(data.industry, {
        stageOverride: nextStage,
        openSection: true,
        applyAutofill: nextStage === 'starter' && Boolean(data.industry.trim()),
      });
      const meta = getCareerStageMeta(nextStage);
      c.notify(`已切换为「Lv.${meta.level} ${meta.label} · ${meta.personaMode}」`);
      await c.run(async () => true);
    } catch (err) {
      c.notify(getError(err));
    } finally {
      setStageSwitching(false);
    }
  }

  async function applyStarterTemplate() {
    if (!isEditingForm || !hasConfirmedIndustry || busy || starterLoading) return;
    setStarterLoading(true);
    try {
      const qs = new URLSearchParams({
        stage: activeStage,
        industry: confirmedIndustry,
      });
      const res = await api<Row>(`/career/starter-template?${qs.toString()}`);
      if (Array.isArray(res?.answers) && res.answers.length === 12) {
        const visSet = new Set(visibleIndices);
        const merged = data.answers.map((cur, idx) => (
          !visSet.has(idx) ? cur : (cur.trim() ? cur : (res.answers[idx] || ''))
        ));
        changeFields({
          name: data.name.trim() ? data.name : (res.suggested_name || c.me.name || '我的老板档案'),
          career_stage: activeStage,
          answers: merged,
        });
        setDetailsOpen(true);
        c.notify(res.notice || `已按「${activeStageMeta.label}」填充本阶段空白参考草稿，请按自身情况调整后生成`);
      }
    } catch (err) {
      c.notify(getError(err));
    } finally {
      setStarterLoading(false);
    }
  }

  async function pullHotQuestionsToQ5() {
    if (!isEditingForm || busy || hotQuestionsLoading) return;
    setHotQuestionsLoading(true);
    try {
      const qs = new URLSearchParams({
        industry: data.industry.trim(),
        limit: '6',
      });
      const res = await api<Row>(`/writers/hot-questions?${qs.toString()}`);
      const list: string[] = Array.isArray(res?.questions) ? res.questions : [];
      if (!list.length) {
        c.notify('暂未获取到高频客户问题，请先在选题库采集评论或手动输入');
        return;
      }
      const existing = (data.answers[4] || '').trim();
      const snippet = list.join('\n');
      const nextValue = existing
        ? `${existing}\n${list.filter((item) => !existing.includes(item.replace(/[？?]$/, ''))).join('\n')}`.trim()
        : snippet;
      changeFields({
        answers: data.answers.map((ans, idx) => (idx === 4 ? nextValue : ans)),
      });
      if (Number(res.real_lead_count || 0) > 0) {
        c.notify(`已从选题库 ${res.leads_scanned} 条评论中提取 ${res.real_lead_count} 条真实客户痛点并填入`);
      } else {
        c.notify(`选题库暂无评论，已为您匹配 ${list.length} 个行业高频客户痛点并填入`);
      }
    } catch (err) {
      c.notify(getError(err));
    } finally {
      setHotQuestionsLoading(false);
    }
  }

  useEffect(() => {
    const savedIndustry = String(current?.industry || '').trim();
    const targetStage = (current?.career_stage as CareerStageId | undefined) || activeStage;
    if (current?.career_stage && current.career_stage !== activeStage) {
      setActiveStage(current.career_stage as CareerStageId);
    }
    let active = true;
    post('/writers/question-guides', { industry: savedIndustry, career_stage: targetStage })
      .then((res) => {
        if (!active) return;
        if (Array.isArray(res?.guides) && res.guides.length === 12) {
          setActiveGuides(res.guides);
          setConfirmedIndustry(savedIndustry);
        }
        if (Array.isArray(res?.questions) && res.questions.length === 12) setStageQuestions(res.questions);
        if (Array.isArray(res?.visible_indices)) setStageVisibleIndices(res.visible_indices);
        if (Array.isArray(res?.required_indices)) setStageReqIndices(res.required_indices);
        if (Array.isArray(res?.new_indices)) setStageNewIndices(res.new_indices);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [current?.id, current?.industry, current?.career_stage]);

  function selectWriter(id: string) {
    setSelected(id);
    setChanges(null);
    setIsEditing(false);
    lastAutoFilledRef.current = {};
    if (!id) {
      setActiveGuides(null);
      setConfirmedIndustry('');
    }
  }

  function changeFields(patchFields: Partial<WriterForm>) {
    setChanges((previous) => ({
      fields: { ...data, ...patchFields },
      version: previous?.version ?? current?.version,
    }));
  }

  function acceptWriter(writer: Row) {
    setSaved(writer);
    setSelected(writer.id);
    setChanges(null);
    setIsEditing(false);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const submitter = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null;
    const generate = submitter?.value !== 'draft';
    if (busy || !isEditingForm || !data.name.trim()) return;
    if (generate && (!refs || coreCompleted !== coreIndices.length || !validLimit)) return;

    const fields = {
      name: data.name,
      industry: data.industry,
      career_stage: activeStage,
      answers: data.answers,
    };
    const version = changes?.version ?? current?.version;
    setBusy(true);
    try {
      const writer = await c.run(
        () => {
          if (generate) {
            return post('/writers/generate', {
              ...fields,
              ...(current ? { writer_id: current.id, expected_version: version } : {}),
            });
          }
          if (current) return patch('/writers/' + current.id, { ...fields, version });
          return post('/writers', fields);
        },
        generate
          ? (canManage
            ? `「${data.name.trim()}」老板说明书已生成并按名称自动存入知识库「1-老板说明书/老板说明书」`
            : `「${data.name.trim()}」老板说明书已生成并存入知识库，等待审核`)
          : `「${data.name.trim()}」老板档案已保存，并按老板名称自动存入知识库「1-老板说明书/老板说明书」`,
      );
      if (writer) acceptWriter(writer);
    } finally {
      setBusy(false);
    }
  }

  async function command(action: string) {
    if (!current) return;
    setBusy(true);
    try {
      const writer = await c.run(
        () => post(`/writers/${current.id}/${action}`, { version: current.version }),
        '老板档案状态已更新',
      );
      if (writer) acceptWriter(writer);
    } finally {
      setBusy(false);
    }
  }

  async function confirmDeregister() {
    if (!current || busy) return;
    setBusy(true);
    try {
      const ok = await c.run(
        () => api(`/writers/${current.id}?version=${current.version}&reset_career=true`, { method: 'DELETE' }),
        `老板档案「${current.name}」已注销，关联信息已全部清除`,
      );
      if (ok) {
        setDeregisterOpen(false);
        setSaved(null);
        setSelected('');
        setChanges(null);
        setIsEditing(false);
        setActiveGuides(null);
        setConfirmedIndustry('');
        setActiveStage('starter');
        setStageVisibleIndices(STAGE_VISIBLE_FALLBACK.starter);
        setStageReqIndices(STAGE_REQUIRED_FALLBACK.starter);
        setStageNewIndices([0, 2]);
        lastAutoFilledRef.current = {};
      }
    } finally {
      setBusy(false);
    }
  }

  const cardAction = current ? (
    <div className="button-row">
      {isEditing ? (
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            setChanges(null);
            setIsEditing(false);
          }}
        >
          <X size={15} />
          取消编辑
        </button>
      ) : (
        <button
          type="button"
          className="primary"
          disabled={busy || !canModifyRecord}
          title={!canModifyRecord ? '该档案已审核启用，如需重新建立可先注销档案或联系管理员' : '编辑当前阶段已解锁的老板档案内容'}
          onClick={() => {
            setIsEditing(true);
            setDetailsOpen(true);
          }}
        >
          <Pencil size={15} />
          编辑档案
        </button>
      )}
      {canDeregister && (
        <button
          type="button"
          className="danger"
          disabled={busy}
          onClick={() => setDeregisterOpen(true)}
        >
          <Trash2 size={15} />
          注销档案
        </button>
      )}
    </div>
  ) : undefined;

  return (
    <>
      <Card title="老板档案" className="ip-skill-card writer-detail" action={cardAction}>
        <form aria-label="老板档案配置" className="ip-skill-form" onSubmit={submit}>
          {/* Career Seniority Roadmap & Growth Analysis Bar */}
          <section className="boss-stage-selector" aria-label="职业资历级别与人设模式">
            <div className="boss-stage-head">
              <div>
                <strong>职业资历阶段 · 渐进式老板人设</strong>
                <p className="muted">
                  当前仅展示本阶段需要填写的内容，其余高阶维度将在你持续产出与审稿后由系统自动解锁并引领完善，不可手动跨级填写。
                </p>
              </div>
              <div className="button-row">
                {isEditingForm && hasConfirmedIndustry && activeStage !== 'starter' && (
                  <button
                    type="button"
                    disabled={busy || starterLoading || stageSwitching}
                    onClick={() => void applyStarterTemplate()}
                    title="仅填充本阶段空白参考项，绝不覆盖已写内容"
                  >
                    <Wand2 size={14} />
                    {starterLoading ? '生成草稿中…' : `填入「${activeStageMeta.label}」参考草稿`}
                  </button>
                )}
                <button
                  type="button"
                  className={userCareer?.can_upgrade ? 'primary' : ''}
                  disabled={busy}
                  onClick={() => setGrowthModalOpen(true)}
                >
                  <Sparkles size={14} />
                  {userCareer?.can_upgrade
                    ? `内容沉淀达标 · 升级至「${userCareer.recommended_label}」`
                    : '内容分析与成长升级'}
                </button>
              </div>
            </div>
            <div className="boss-stage-grid boss-stage-grid-5" role="radiogroup" aria-label="老板人设资历进阶路径">
              {CAREER_STAGE_LIST.map((stage) => {
                const selected = activeStage === stage.id;
                const passed = stage.level < activeStageMeta.level;
                const recommended = Boolean(userCareer?.can_upgrade && userCareer?.recommended_stage === stage.id);
                const locked = !isAdmin && stage.level > userStageLevel && !recommended;
                const clickable = isAdmin || recommended;
                return (
                  <button
                    key={stage.id}
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    disabled={busy || stageSwitching || !clickable}
                    title={
                      isAdmin
                        ? `管理员可切换预览「Lv.${stage.level} ${stage.label}」`
                        : recommended
                          ? `内容沉淀已达标，点击打开成长分析升级至「${stage.label}」`
                          : selected
                            ? `当前所处阶段：Lv.${stage.level} ${stage.label}`
                            : passed
                              ? `已达成阶段：Lv.${stage.level} ${stage.label}`
                              : `待系统成长进度达标后自动解锁「Lv.${stage.level} ${stage.label}」`
                    }
                    className={
                      `boss-stage-card tone-${stage.badgeTone}`
                      + (selected ? ' is-active' : '')
                      + (passed ? ' is-passed' : '')
                      + (locked ? ' is-locked' : '')
                    }
                    onClick={() => {
                      if (recommended && !isAdmin) {
                        setGrowthModalOpen(true);
                        return;
                      }
                      if (isAdmin) {
                        void switchCareerStage(stage.id);
                      }
                    }}
                  >
                    <div className="boss-stage-card-head">
                      <span className="boss-stage-icon">
                        <CareerStageIcon stage={stage.id} size={15} />
                      </span>
                      <strong>{stage.label}</strong>
                      <span className="boss-stage-lv">Lv.{stage.level}</span>
                      {recommended && <span className="badge good">可升级</span>}
                      {locked && (
                        <span className="boss-stage-lock" aria-label="待系统升级解锁">
                          <Lock size={12} />
                        </span>
                      )}
                    </div>
                    <div className="boss-stage-mode">{stage.personaMode}</div>
                    <small>{stage.summary}</small>
                  </button>
                );
              })}
            </div>
          </section>

          {isAdmin && choices.length > 1 && (
            <div className="ip-skill-select">
              <Field label="切换查看老板档案（管理员）">
                <select
                  aria-label="已有老板档案"
                  value={selectedId}
                  disabled={busy}
                  onChange={(event) => selectWriter(event.target.value)}
                >
                  {choices.map((writer) => (
                    <option key={writer.id} value={writer.id}>
                      {writer.name} · {STATUS[writer.status]}{writer.is_default ? ' · 默认' : ''}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
          )}

          <div className="ip-skill-essentials">
            <Field label="老板名称">
              <input
                required
                disabled={!isEditingForm || busy}
                maxLength={80}
                value={data.name}
                placeholder="例如：张总、李总"
                onChange={(event) => changeFields({ name: event.target.value })}
              />
            </Field>
            <div className="field">
              <label className="field-label" htmlFor="boss-industry-input">所属行业</label>
              <div className="industry-confirm-row">
                <input
                  id="boss-industry-input"
                  disabled={!isEditingForm || busy || guidesLoading}
                  maxLength={100}
                  value={data.industry}
                  placeholder="例如：保险、宠物、财税咨询、装修设计"
                  onChange={(event) => {
                    const val = event.target.value;
                    changeFields({ industry: val });
                    if (!val.trim() && confirmedIndustry) {
                      setActiveGuides(null);
                      setConfirmedIndustry('');
                    }
                  }}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') {
                      event.preventDefault();
                      if (trimmedIndustry && isEditingForm && !busy && !guidesLoading) {
                        void applyIndustryGuides(trimmedIndustry, {
                          notify: true,
                          openSection: true,
                          applyAutofill: activeStage === 'starter',
                        });
                      }
                    }
                  }}
                />
                <button
                  type="button"
                  className={industryDirty ? 'primary industry-confirm-btn' : 'industry-confirm-btn'}
                  disabled={!isEditingForm || busy || guidesLoading || !trimmedIndustry}
                  onClick={() =>
                    void applyIndustryGuides(trimmedIndustry, {
                      notify: true,
                      openSection: true,
                      applyAutofill: activeStage === 'starter',
                    })
                  }
                >
                  <Check size={14} />
                  {guidesLoading ? '生成中…' : '确认'}
                </button>
              </div>
            </div>
          </div>

          <details className="ip-skill-section" open={detailsOpen} key={current?.id || 'new'}>
            <summary onClick={(e) => { e.preventDefault(); setDetailsOpen((v) => !v); }}>
              <span>
                本阶段内容完善（已填 {visibleCompleted}/{visibleIndices.length} 项 · 核心必填 {coreCompleted}/{coreIndices.length} 项）
              </span>
              <span className={`career-stage-pill tone-${activeStageMeta.badgeTone} is-compact`}>
                <CareerStageIcon stage={activeStageMeta.id} size={12} />
                Lv.{activeStageMeta.level} {activeStageMeta.label} · {activeStageMeta.personaMode}
              </span>
              {hasConfirmedIndustry && <span className="industry-aligned-pill">已按「{confirmedIndustry}」生成示例</span>}
            </summary>
            <p className="muted writer-q-intro">
              {hasConfirmedIndustry
                ? activeStage === 'starter'
                  ? `已按「${confirmedIndustry}」同步加载「破土萌芽」2 项核心问题，可直接微调后点击下方「生成老板说明书」；其余高阶问题将在后续成长升级后自动解锁。`
                  : `已按「${confirmedIndustry}」生成本阶段填写提示与参考示例；当前展示「${activeStageMeta.label}」阶段 ${visibleIndices.length} 项内容，填写完 ${coreIndices.length} 项核心必填即可生成《老板说明书》。`
                : industryDirty
                  ? `已输入所属行业「${trimmedIndustry}」，请点击上方「确认」按钮，系统将按行业生成专属参考示例${activeStage === 'starter' ? '并同步加载下方 2 项核心问题' : ''}。`
                  : activeStage === 'starter'
                    ? '当前为「Lv.0 破土萌芽」阶段：只需填写上方「老板名称」与「所属行业」并点击「确认」，下方参考示例与 2 项核心问题将自动同步加载。'
                    : '在确认「所属行业」前，下方参考示例全部为空；请先填写「所属行业」并点击「确认」后再开始生成行业专属示例。'}
            </p>
            {!refs && <CartoonLoading compact text="正在读取老板档案问题，请稍等…" />}
            {refs && (() => {
              const renderQuestionField = (index: number, displayNo: number, required: boolean) => {
                const question: string = effectiveQuestions[index] || refs.questions[index] || '';
                const inputId = `boss-q-${index + 1}`;
                const guide = questionGuides[index];
                const isNewUnlocked = activeStageMeta.level > 0 && stageNewIndices.includes(index);
                const fieldPlaceholder = hasConfirmedIndustry
                  ? (index === 10
                    ? '留空不限制，根据原始文案改写生成'
                    : (guide?.placeholder || (guide?.example ? `例如：${guide.example}` : '')))
                  : '';
                const togglePlatformChip = (plat: string) => {
                  if (!isEditingForm || busy) return;
                  const cur = (data.answers[11] || '').trim();
                  const parts = cur ? cur.split(/[、，,\s]+/).map((s) => s.trim()).filter(Boolean) : [];
                  const next = parts.includes(plat) ? parts.filter((p) => p !== plat) : [...parts, plat];
                  changeFields({
                    answers: data.answers.map((answer, i) => (i === 11 ? next.join('、') : answer)),
                  });
                };
                return (
                  <div className="field writer-q-field" key={index}>
                    <div className="writer-q-head">
                      <label htmlFor={inputId}>
                        {`${displayNo}. ${question}`}
                        {required && <span className="writer-req-star" aria-hidden="true">*</span>}
                        {isNewUnlocked && <span className="badge good" style={{ marginLeft: 6 }}>本阶解锁</span>}
                      </label>
                      <div className="writer-q-head-actions">
                        {index === 4 && isEditingForm && (
                          <button
                            type="button"
                            className="q-hot-fill-btn"
                            disabled={busy || hotQuestionsLoading}
                            onClick={() => void pullHotQuestionsToQ5()}
                            title="从选题库真实客户热门评论中自动提取高频痛点填入（无评论时匹配行业高频问题）"
                          >
                            <MessageSquarePlus size={13} />
                            {hotQuestionsLoading ? '提取中…' : '从选题库热门评论一键填入'}
                          </button>
                        )}
                        <QuestionHint
                          displayNo={displayNo}
                          guide={guide}
                          hasIndustry={hasConfirmedIndustry}
                          industryLabel={confirmedIndustry ? `${confirmedIndustry} · ${activeStageMeta.label}` : activeStageMeta.label}
                          onCopySuccess={c.notify}
                        />
                      </div>
                    </div>
                    {index === 10 ? (
                      <input
                        id={inputId}
                        type="number"
                        min={1}
                        max={10000}
                        aria-label={`第${displayNo}项`}
                        disabled={!isEditingForm || busy}
                        placeholder={fieldPlaceholder}
                        value={data.answers[index]}
                        onChange={(event) =>
                          changeFields({ answers: data.answers.map((answer, i) => (i === index ? event.target.value : answer)) })
                        }
                      />
                    ) : (
                      <>
                        <textarea
                          id={inputId}
                          rows={2}
                          maxLength={5000}
                          aria-label={`第${displayNo}项`}
                          disabled={!isEditingForm || busy}
                          placeholder={fieldPlaceholder}
                          value={data.answers[index]}
                          onChange={(event) =>
                            changeFields({ answers: data.answers.map((answer, i) => (i === index ? event.target.value : answer)) })
                          }
                        />
                        {index === 11 && (
                          <div className="writer-platform-chips" role="group" aria-label="快捷勾选发布平台">
                            <span className="muted">快捷勾选：</span>
                            {PLATFORM_QUICK_CHIPS.map((plat) => {
                              const active = (data.answers[11] || '').includes(plat);
                              return (
                                <button
                                  key={plat}
                                  type="button"
                                  className={'writer-platform-chip' + (active ? ' active' : '')}
                                  disabled={!isEditingForm || busy}
                                  onClick={() => togglePlatformChip(plat)}
                                >
                                  {plat}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </>
                    )}
                  </div>
                );
              };

              return (
                <>
                  <div className="writer-tier-head">
                    <strong>当前阶段配置项（共 {visibleIndices.length} 项）</strong>
                    <span className={'badge' + (coreCompleted === coreIndices.length ? ' good' : '')}>
                      核心必填 {coreCompleted}/{coreIndices.length}
                    </span>
                    <span className="muted">
                      {current && !isEditing
                        ? '如需修改本阶段内容，请点击右上角「编辑档案」'
                        : `填完 ${coreIndices.length} 项核心必填即可生成并同步《老板说明书》`}
                    </span>
                  </div>
                  <div className="writer-questionnaire">
                    {visibleIndices.map((idx, pos) =>
                      renderQuestionField(idx, pos + 1, coreIndices.includes(idx)),
                    )}
                  </div>
                  {hiddenCount > 0 && (
                    <div className="writer-locked-stage-hint">
                      <Lock size={14} />
                      <span>
                        其余 {hiddenCount} 项高阶人设维度已按当前阶段自动隐藏；后续随你的内容产出与实战沉淀达标，系统将在「内容分析与成长升级」中分阶段解锁并引领填写。
                      </span>
                    </div>
                  )}
                </>
              );
            })()}
          </details>

          <div className="button-row ip-skill-footer">
            {isEditingForm && (
              <>
                <button
                  type="submit"
                  className={readyToUse ? undefined : 'primary'}
                  value="generate"
                  disabled={busy || !refs || !data.name.trim() || coreCompleted !== coreIndices.length || !validLimit}
                >
                  <Sparkles size={15} />
                  {current ? '保存并更新老板说明书' : '生成老板说明书'}
                </button>
                {current?.status !== 'active' && (
                  <button type="submit" value="draft" disabled={busy || !refs || !data.name.trim()}>
                    保存草稿
                  </button>
                )}
              </>
            )}
            {canManage && current?.status === 'compiled' && !changes && !isEditing && (
              <button type="button" className="primary" disabled={busy} onClick={() => command('activate')}>
                确认启用老板档案
              </button>
            )}
            {current && <span className={'writer-status ' + current.status}>{STATUS[current.status]}</span>}
            {readyToUse && (
              <button
                type="button"
                className="primary"
                onClick={() => (onRewrite ? onRewrite(current.id) : c.go('materials'))}
              >
                {current.kind === 'assistant' ? '去选题库分析' : '去选题库改写'} <ArrowRight size={15} />
              </button>
            )}
          </div>
          {current?.status === 'compiled' && <p className="muted">等待管理员或团队长启用后，即可调用。</p>}
          {current?.status === 'stale' && <p className="muted">档案配置已变更，重新生成老板说明书后将同步更新知识库与默认规则。</p>}
        </form>
      </Card>

      <CareerGrowthModal
        c={c}
        open={growthModalOpen}
        onClose={() => setGrowthModalOpen(false)}
        writerId={current?.id}
        writerVersion={current?.version}
        onApplied={({ profile, writer }) => {
          if (profile?.stage) {
            const next = profile.stage as CareerStageId;
            setActiveStage(next);
            void applyIndustryGuides(writer?.industry || data.industry, { stageOverride: next });
          }
          if (writer) {
            acceptWriter(writer);
          }
        }}
      />

      {deregisterOpen && current && (
        <Modal title="注销老板档案" onClose={() => { if (!busy) setDeregisterOpen(false); }}>
          <div className="deregister-warning-box">
            <AlertTriangle size={20} />
            <div>
              <strong>注销后将失去所有档案已保存信息，请谨慎操作！</strong>
              <p>
                确认注销后，老板档案「{current.name}」、自动同步至知识库的《老板说明书》及当前账号的职业资历记录将被一并清除，且无法恢复。
              </p>
            </div>
          </div>
          <div className="modal-actions">
            <button type="button" disabled={busy} onClick={() => setDeregisterOpen(false)}>
              取消
            </button>
            <button type="button" className="danger" disabled={busy} onClick={() => void confirmDeregister()}>
              <Trash2 size={14} />
              {busy ? '正在注销…' : '再次确认注销'}
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}
