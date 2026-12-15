import { PaginatedList } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useEffect, useRef, useState, type ReactNode, type FormEvent } from 'react';
import { ArrowRight, Check, Copy, Download, HelpCircle, Pencil, Plus, Sparkles } from 'lucide-react';
import { api, patch, post, saveText, type Row } from '../api';
import { Card, Field, Modal, getError } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import { useRows, type Ctx } from '../context';

const STATUS: Record<string, string> = {
  draft: '草稿', compiled: '待审核', active: '可用', stale: '需更新', archived: '已归档',
};
const KINDS: Record<string, string> = {
  delete: '删掉', add: '加上', replace: '换词', reorder: '挪动',
};
const RULE_SOURCES: Record<string, string> = {
  manual: '人工偏好', learned: '改稿学习', feishu_style: '飞书口吻学习',
};
const SKILL_TEXT_LIMIT = 120000;
const CORE_REQUIRED_INDICES = [0, 1, 2, 4, 6, 7] as const;
const OPTIONAL_INDICES = [3, 5, 8, 9, 10, 11] as const;
const DEFAULT_NEW_ANSWERS: Record<number, string> = {
  9: '称呼你，不用家人们',
  10: '600',
};
const PLATFORM_QUICK_CHIPS = ['视频号', '抖音', '小红书', '公众号'] as const;

function feishuSourceUrl(value: unknown) {
  if (typeof value !== 'string') return;
  try {
    const url = new URL(value);
    const isFeishuHost = /^(?:[a-z0-9-]+\.)*(?:feishu\.cn|larkoffice\.com)$/.test(url.hostname);
    if (url.protocol === 'https:' && !url.username && !url.password && !url.port && isFeishuHost &&
        /^\/(?:docx|wiki)\/[a-zA-Z0-9]+\/*$/.test(url.pathname)) return url.href;
  } catch {
    return;
  }
}

interface QuestionGuide {
  tip: string;
  example: string;
  placeholder?: string;
}

function QuestionHint({
  index,
  guide,
  industryLabel,
  onCopySuccess,
}: {
  index: number;
  guide?: QuestionGuide;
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

  if (!guide || (!guide.tip && !guide.example)) return null;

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
    if (!guide?.example) return;
    try {
      await navigator.clipboard.writeText(guide.example);
      setCopied(true);
      onCopySuccess(`第 ${index + 1} 问示例已复制`);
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
        aria-label={`第${index + 1}问填写提示与示例`}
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
          {guide.example && (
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
          )}
        </div>
      )}
    </span>
  );
}

interface WriterForm {
  name: string;
  industry: string;
  answers: string[];
}

function writerForm(writer?: Row): WriterForm {
  return {
    name: writer?.name || '',
    industry: writer?.industry || '',
    answers: Array.from({ length: 12 }, (_, index) => {
      if (writer) return writer?.answers?.[index] || '';
      return DEFAULT_NEW_ANSWERS[index] ?? '';
    }),
  };
}

interface Props {
  c: Ctx;
  learning: (writer?: Row) => ReactNode;
  onRewrite?: (writerId: string) => void;
}

export default function WriterProfiles({ c, onRewrite, learning }: Props) {
  const writers = useRows('/writers', c.version);
  const drafts = useRows('/drafts', c.version);
  const [refs, setRefs] = useState<Row | null>(null);
  const [selectedId, setSelected] = useState('');
  const [saved, setSaved] = useState<Row | null>(null);
  const [changes, setChanges] = useState<{ fields: WriterForm; version?: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [activeGuides, setActiveGuides] = useState<QuestionGuide[] | null>(null);
  const [confirmedIndustry, setConfirmedIndustry] = useState('');
  const [guidesLoading, setGuidesLoading] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(true);
  const [optionalOpen, setOptionalOpen] = useState(false);
  const [skillEditor, setSkillEditor] = useState<{ id: string; version: number; text: string } | null>(null);
  const [skillError, setSkillError] = useState('');

  useEffect(() => {
    let active = true;
    api<Row>('/writers/reference').then(result => {
      if (active) setRefs(result);
    }).catch(() => {
      if (active) c.notify('老板档案问题库加载失败，请刷新重试');
    });
    return () => { active = false; };
  }, []);

  const loaded = writers.find(writer => writer.id === selectedId);
  const current = saved && saved.id === selectedId && (!loaded || saved.version > loaded.version) ? saved : loaded;
  const choices = saved && !writers.some(writer => writer.id === saved.id) ? [saved, ...writers] : writers;
  const canManage = c.me.role !== 'member';
  const canEdit = !current || (!current.read_only && current.status !== 'archived' && (canManage || current.created_by === c.me.id && !current.approved_by));
  const canEditSkill = canEdit && current?.skill_text && ['active', 'compiled'].includes(current.status);
  const readyToUse = current?.status === 'active' && !changes;
  const data = changes?.fields ?? writerForm(current);
  const coreIndices: readonly number[] = Array.isArray(refs?.required_indices) && refs.required_indices.length
    ? refs.required_indices
    : CORE_REQUIRED_INDICES;
  const optionalIndices: readonly number[] = Array.isArray(refs?.optional_indices) && refs.optional_indices.length
    ? refs.optional_indices
    : OPTIONAL_INDICES;
  const coreCompleted = coreIndices.filter(idx => (data.answers[idx] || '').trim()).length;
  const optionalCompleted = optionalIndices.filter(idx => (data.answers[idx] || '').trim()).length;
  const lengthLimit = (data.answers[10] || '').trim();
  const validLimit = !lengthLimit || (/^[0-9]+$/.test(lengthLimit) && Number(lengthLimit) >= 1 && Number(lengthLimit) <= 10000);
  const questionGuides: QuestionGuide[] = activeGuides ?? (Array.isArray(refs?.question_guides) ? refs.question_guides : []);
  const trimmedIndustry = data.industry.trim();
  const industryDirty = Boolean(trimmedIndustry) && trimmedIndustry !== confirmedIndustry;

  async function applyIndustryGuides(
    industryText: string,
    opts?: { notify?: boolean; openSection?: boolean },
  ) {
    const clean = industryText.trim();
    if (!clean) {
      setActiveGuides(null);
      setConfirmedIndustry('');
      if (opts?.notify) c.notify('已恢复通用行业填写提示');
      return;
    }
    setGuidesLoading(true);
    try {
      const res = await post('/writers/question-guides', { industry: clean });
      if (Array.isArray(res?.guides) && res.guides.length === 12) {
        setActiveGuides(res.guides);
        setConfirmedIndustry(clean);
        if (opts?.openSection) setDetailsOpen(true);
        if (opts?.notify) c.notify(`已按「${clean}」更新 12 项填写提示与参考示例`);
      }
    } catch (err) {
      if (opts?.notify) c.notify(getError(err));
    } finally {
      setGuidesLoading(false);
    }
  }

  useEffect(() => {
    const savedIndustry = String(current?.industry || '').trim();
    if (!savedIndustry) {
      setActiveGuides(null);
      setConfirmedIndustry('');
      return;
    }
    let active = true;
    post('/writers/question-guides', { industry: savedIndustry })
      .then((res) => {
        if (active && Array.isArray(res?.guides) && res.guides.length === 12) {
          setActiveGuides(res.guides);
          setConfirmedIndustry(savedIndustry);
        }
      })
      .catch(() => {});
    return () => { active = false; };
  }, [current?.id, current?.industry]);

  function selectWriter(id: string) {
    setSelected(id);
    setChanges(null);
    if (!id) {
      setActiveGuides(null);
      setConfirmedIndustry('');
    }
  }

  function changeFields(patch: Partial<WriterForm>) {
    setChanges(previous => ({ fields: { ...data, ...patch }, version: previous?.version ?? current?.version }));
  }

  function acceptWriter(writer: Row) {
    setSaved(writer);
    selectWriter(writer.id);
  }

  async function saveSkill(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!skillEditor || busy || !skillEditor.text.trim() || skillEditor.text.length > SKILL_TEXT_LIMIT) return;
    setSkillError('');
    setBusy(true);
    try {
      const writer = await c.run(async () => {
        try {
          return await patch(`/writers/${skillEditor.id}/skill`, {
            version: skillEditor.version,
            skill_text: skillEditor.text,
          });
        } catch (error) {
          setSkillError(getError(error));
          throw error;
        }
      }, '老板说明书已保存并同步至知识库与默认写手首条规则');
      if (writer) {
        acceptWriter(writer);
        setSkillEditor(null);
      }
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const submitter = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null;
    const generate = submitter?.value !== 'draft';
    if (busy || !canEdit || !data.name.trim()) return;
    if (generate && (!refs || coreCompleted !== coreIndices.length || !validLimit)) return;

    const fields = {
      name: data.name,
      industry: data.industry,
      answers: data.answers,
    };
    const version = changes?.version ?? current?.version;
    setBusy(true);
    try {
      const writer = await c.run(() => {
        if (generate) return post('/writers/generate', {
          ...fields,
          ...(current ? { writer_id: current.id, expected_version: version } : {}),
        });
        if (current) return patch('/writers/' + current.id, { ...fields, version });
        return post('/writers', fields);
      }, generate
        ? (canManage ? `「${data.name.trim()}」老板说明书已生成并按名称自动存入知识库「1-老板说明书/老板说明书」` : `「${data.name.trim()}」老板说明书已生成并存入知识库，等待审核`)
        : `「${data.name.trim()}」老板档案已保存，并按老板名称自动存入知识库「1-老板说明书/老板说明书」`);
      if (writer) acceptWriter(writer);
    } finally {
      setBusy(false);
    }
  }

  async function command(action: string) {
    if (!current) return;
    setBusy(true);
    try {
      const writer = await c.run(() => post(`/writers/${current.id}/${action}`, { version: current.version }), '老板档案状态已更新');
      if (writer) acceptWriter(writer);
    } finally {
      setBusy(false);
    }
  }

  return <>
    <Card title="老板档案" className="ip-skill-card writer-detail" action={
      <div className="button-row">
        <button type="button" disabled={busy} onClick={() => { selectWriter(''); setDetailsOpen(true); }}><Plus size={16} />新建老板档案</button>
        {canEditSkill && <button type="button" disabled={busy || !!changes}
          title={changes ? '请先保存老板档案配置' : undefined} onClick={() => {
            setSkillError('');
            setSkillEditor({ id: current.id, version: current.version, text: current.skill_text });
          }}><Pencil size={16} />编辑老板说明书</button>}
        {canManage && current && <DeleteRecordButton key={current.id} run={c.run}
          url={`/writers/${current.id}?version=${current.version}`} label="老板档案"
          name={current.name} disabled={busy} onDeleted={() => { setSaved(null); selectWriter(''); }}
          description="删除后，该老板档案及其自动生成的老板说明书将同步移除。" />}
      </div>
    }>
      <form aria-label="老板档案配置" className="ip-skill-form" onSubmit={submit}>
        {choices.length > 0 && (
          <div className="ip-skill-select">
            <Field label="已有老板档案">
              <select aria-label="已有老板档案" value={selectedId} disabled={busy} onChange={event => selectWriter(event.target.value)}>
                <option value="">请选择老板档案，或填写新老板档案</option>
                {choices.map(writer => <option key={writer.id} value={writer.id}>{writer.name} · {STATUS[writer.status]}{writer.is_default ? ' · 默认' : ''}</option>)}
              </select>
            </Field>
          </div>
        )}

        <div className="ip-skill-essentials">
          <Field label="老板名称">
            <input required disabled={!canEdit || busy} maxLength={80} value={data.name} placeholder="例如：张总、李总" onChange={event => changeFields({ name: event.target.value })} />
          </Field>
          <div className="field">
            <label className="field-label" htmlFor="boss-industry-input">所属行业</label>
            <div className="industry-confirm-row">
              <input
                id="boss-industry-input"
                disabled={!canEdit || busy || guidesLoading}
                maxLength={100}
                value={data.industry}
                placeholder="例如：宠物、财税咨询、装修设计"
                onChange={event => {
                  const val = event.target.value;
                  changeFields({ industry: val });
                  if (!val.trim() && confirmedIndustry) {
                    setActiveGuides(null);
                    setConfirmedIndustry('');
                  }
                }}
                onKeyDown={event => {
                  if (event.key === 'Enter') {
                    event.preventDefault();
                    if (trimmedIndustry && canEdit && !busy && !guidesLoading) {
                      void applyIndustryGuides(trimmedIndustry, { notify: true, openSection: true });
                    }
                  }
                }}
              />
              <button
                type="button"
                className={industryDirty ? 'primary industry-confirm-btn' : 'industry-confirm-btn'}
                disabled={!canEdit || busy || guidesLoading || !trimmedIndustry}
                onClick={() => void applyIndustryGuides(trimmedIndustry, { notify: true, openSection: true })}
              >
                <Check size={14} />
                {guidesLoading ? '更新中…' : '确认'}
              </button>
            </div>
          </div>
        </div>

        <details className="ip-skill-section" open={detailsOpen} key={current?.id || 'new'}>
          <summary onClick={(e) => { e.preventDefault(); setDetailsOpen((v) => !v); }}>
            <span>
              老板内容完善（核心必填 {coreCompleted}/{coreIndices.length} 项 · 进阶选填 {optionalCompleted}/{optionalIndices.length} 项）
            </span>
            {confirmedIndustry && <span className="industry-aligned-pill">已按「{confirmedIndustry}」对齐提示</span>}
          </summary>
          <p className="muted writer-q-intro">
            {confirmedIndustry
              ? `当前填写提示与示例已按「${confirmedIndustry}」行业对齐；填完下方 ${coreIndices.length} 项核心必填即可直接生成《老板说明书》，进阶选填可按需补充（口播字数默认 600 字）。鼠标移至每题后的「?」图标可查看行业说明并复制示例。`
              : industryDirty
                ? `已输入所属行业「${trimmedIndustry}」，请点击上方「确认」按钮，将下方提示与示例切换为该行业专属内容。`
                : `请先在上方填写「所属行业」并点击「确认」，填写说明与示例将自动按所属行业定制。填完 ${coreIndices.length} 项核心必填即可生成《老板说明书》，进阶项可随时按需补充。`}
          </p>
          {!refs && <CartoonLoading compact text="正在读取老板档案问题，请稍等…" />}
          {refs && (() => {
            const renderQuestionField = (index: number, displayNo: number, required: boolean) => {
              const question: string = refs.questions[index] || '';
              const inputId = `boss-q-${index + 1}`;
              const guide = questionGuides[index];
              const fieldPlaceholder = index === 10
                ? '默认 600（留空自动按 600 字）'
                : (guide?.placeholder || (guide?.example ? `例如：${guide.example}` : ''));
              const togglePlatformChip = (plat: string) => {
                if (!canEdit || busy) return;
                const cur = (data.answers[11] || '').trim();
                const parts = cur ? cur.split(/[、，,\s]+/).map(s => s.trim()).filter(Boolean) : [];
                const next = parts.includes(plat) ? parts.filter(p => p !== plat) : [...parts, plat];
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
                    </label>
                    <QuestionHint
                      index={index}
                      guide={guide}
                      industryLabel={confirmedIndustry || undefined}
                      onCopySuccess={c.notify}
                    />
                  </div>
                  {index === 10 ? (
                    <input
                      id={inputId}
                      type="number"
                      min={1}
                      max={10000}
                      aria-label={`第${index + 1}问`}
                      disabled={!canEdit || busy}
                      placeholder={fieldPlaceholder}
                      value={data.answers[index]}
                      onChange={event => changeFields({ answers: data.answers.map((answer, i) => i === index ? event.target.value : answer) })}
                    />
                  ) : (
                    <>
                      <textarea
                        id={inputId}
                        rows={2}
                        maxLength={5000}
                        aria-label={`第${index + 1}问`}
                        disabled={!canEdit || busy}
                        placeholder={fieldPlaceholder}
                        value={data.answers[index]}
                        onChange={event => changeFields({ answers: data.answers.map((answer, i) => i === index ? event.target.value : answer) })}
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
                                disabled={!canEdit || busy}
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
                  <strong>核心必填（{coreIndices.length} 项）</strong>
                  <span className={'badge' + (coreCompleted === coreIndices.length ? ' good' : '')}>
                    已填 {coreCompleted}/{coreIndices.length}
                  </span>
                  <span className="muted">填完这 {coreIndices.length} 项即可一键生成并启用《老板说明书》</span>
                </div>
                <div className="writer-questionnaire">
                  {coreIndices.map((idx, pos) => renderQuestionField(idx, pos + 1, true))}
                </div>

                <details className="writer-optional-section" open={optionalOpen}>
                  <summary onClick={(e) => { e.preventDefault(); setOptionalOpen((v) => !v); }}>
                    <span>进阶选填（{optionalIndices.length} 项 · 可不填，已填 {optionalCompleted}/{optionalIndices.length} 项）</span>
                    <small className="muted">信任背书、同行反差观点、口头禅、称呼习惯、字数上限（默认 600）、发布平台</small>
                  </summary>
                  <div className="writer-questionnaire">
                    {optionalIndices.map((idx, pos) => renderQuestionField(idx, pos + 1, false))}
                  </div>
                </details>
              </>
            );
          })()}
        </details>

        <div className="button-row ip-skill-footer">
          {canEdit && <>
            <button type="submit" className={readyToUse ? undefined : 'primary'} value="generate" disabled={busy || !refs || !data.name.trim() || coreCompleted !== coreIndices.length || !validLimit}><Sparkles size={15} />生成老板说明书</button>
            {current?.status !== 'active' && <button type="submit" value="draft" disabled={busy || !refs || !data.name.trim()}>保存草稿</button>}
          </>}
          {canManage && current?.status === 'compiled' && !changes && <button type="button" className="primary" disabled={busy} onClick={() => command('activate')}>确认启用老板档案</button>}
          {current && <span className={'writer-status ' + current.status}>{STATUS[current.status]}</span>}
          {readyToUse && <button type="button" className="primary" onClick={() => onRewrite ? onRewrite(current.id) : c.go('materials')}>
            {current.kind === 'assistant' ? '去选题库分析' : '去选题库改写'} <ArrowRight size={15} />
          </button>}
        </div>
        {current?.status === 'compiled' && <p className="muted">等待管理员或团队长启用后，即可调用。</p>}
        {current?.status === 'stale' && <p className="muted">档案配置已变更，重新生成老板说明书后将同步更新知识库与默认规则。</p>}
      </form>
    </Card>
    {learning(current)}
    {current && <WriterManagement key={current.id} c={c} writer={current} drafts={drafts} busy={busy}
      hasUnsavedChanges={!!changes} command={command} />}
    {skillEditor && <Modal title="编辑老板说明书" onClose={() => { if (!busy) setSkillEditor(null); }}>
      <form onSubmit={saveSkill}>
        <p className="muted">保存后将同步更新知识库「老板说明书」及默认写手首条规则。重新生成老板说明书会根据 12 问重新生成正文，旧正文可在历史版本查看。</p>
        <Field label="老板说明书正文（Markdown）">
          <textarea aria-label="老板说明书正文（Markdown）" rows={18} required maxLength={SKILL_TEXT_LIMIT}
            autoFocus disabled={busy} value={skillEditor.text}
            onChange={event => setSkillEditor({ ...skillEditor, text: event.target.value })} />
        </Field>
        {skillError && <p role="alert" className="error-text">{skillError}</p>}
        <div className="modal-actions">
          <button type="button" disabled={busy} onClick={() => setSkillEditor(null)}>取消</button>
          <button className="primary" type="submit"
            disabled={busy || !skillEditor.text.trim() || skillEditor.text.length > SKILL_TEXT_LIMIT}>
            {busy ? '正在保存…' : '保存老板说明书'}
          </button>
        </div>
      </form>
    </Modal>}
  </>;
}

interface ManagementProps {
  c: Ctx;
  writer: Row;
  drafts: Row[];
  busy: boolean;
  hasUnsavedChanges: boolean;
  command: (action: string) => Promise<void>;
}

function WriterManagement({ c, writer, drafts, busy, hasUnsavedChanges, command }: ManagementProps) {
  const [rule, setRule] = useState<Row | null>(null);
  const [evidence, setEvidence] = useState<Row | null>(null);
  const [evidenceIds, setEvidenceIds] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [learning, setLearning] = useState<{ url: string; speaker: string; version: number } | null>(null);
  const [learningError, setLearningError] = useState('');
  const canManage = c.me.role !== 'member';
  const archived = writer.status === 'archived';
  const canLearn = c.me.role === 'admin' && !archived && !writer.read_only;
  const rules = (writer.rules || []).filter((entry: Row) => entry.status !== 'archived');
  const history: Row[] = writer.history || [];
  const disabled = busy || saving;
  const rulePath = `/writers/${writer.id}/rules`;

  async function updateRule(path: string, data: Row, message: string) {
    setSaving(true);
    try {
      return await c.run(() => post(path, data), message);
    } finally {
      setSaving(false);
    }
  }

  async function learnStyle(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!learning || !canLearn || disabled) return;
    const { url, speaker, version } = learning;
    if (!url.trim() || !speaker.trim()) return;
    setLearningError('');
    setSaving(true);
    try {
      const result = await c.run(async () => {
        try {
          return await post(`/writers/${writer.id}/style-learning`, { url: url.trim(), speaker: speaker.trim(), version });
        } catch (error) {
          setLearningError(getError(error));
          throw error;
        }
      });
      if (result) {
        c.notify(result.rules.length ? `已生成 ${result.rules.length} 条候选语感，请核对后采纳。` : '此次分析没有新增候选语感。');
        setLearning(null);
      }
    } finally {
      setSaving(false);
    }
  }

  return <>
    <details className="ip-skill-management">
      <summary>查看老板说明书与管理</summary>
      <p className="muted">
        {writer.name}{writer.is_default ? ' · 默认档案' : ''} · 已按名称同步存入知识库「1-老板说明书/老板说明书」（{writer.name}·老板说明书）
        {c.can('knowledge') && (
          <>
            {' '}
            <button type="button" className="text-button" onClick={() => c.go('knowledge')}>
              前往知识库查看 <ArrowRight size={13} />
            </button>
          </>
        )}
      </p>
      <div className="button-row">
        {writer.skill_text && <>
          <button onClick={async () => {
            try { await navigator.clipboard.writeText(writer.skill_text); c.notify('老板说明书已复制'); }
            catch { c.notify('复制失败，可选中文本或下载文件'); }
          }}><Copy size={14} />复制全文</button>
          <button onClick={() => saveText(writer.name + '-老板说明书.md', writer.skill_text)}><Download size={14} />下载</button>
        </>}
        <button type="button" onClick={() => c.go('knowledge')}>查看知识库材料</button>
        {canManage && writer.status === 'active' && !writer.is_default && <button disabled={disabled} onClick={() => command('default')}>设为默认档案</button>}
        {canManage && !archived && <button disabled={disabled} onClick={() => command('archive')}>归档档案</button>}
      </div>
      {writer.skill_text && <textarea className="context-text" aria-label="生成的老板说明书" readOnly value={writer.skill_text} />}
      <details>
        <summary>历史版本 · {history.length}</summary>
        <PaginatedList items={[...history].reverse()} label="老板档案历史版本" resetKey={writer.id} compact>
          {items => items.map(entry => <details key={entry.version}>
          <summary>第 {entry.version} 版 · {entry.name} · {STATUS[entry.status]}</summary>
          <pre className="writer-history">{entry.skill_text || '该版本尚无老板说明书'}</pre>
        </details>)}
        </PaginatedList>
      </details>
      <h3>语感规则</h3>
      {!archived && !writer.read_only && <div className="button-row">
        <button type="button" disabled={disabled} onClick={() => setRule({ kind: 'replace', source: 'manual', title: '', before: '', after: '' })}><Plus size={14} />加一条语感</button>
        {canLearn && <button type="button" disabled={disabled || hasUnsavedChanges}
          title={hasUnsavedChanges ? '请先保存老板档案配置' : undefined} onClick={() => {
            setLearningError('');
            setLearning({ url: '', speaker: '', version: writer.version });
          }}><Sparkles size={14} />从文档学习口吻</button>}
      </div>}
      <div className="writer-rules">
        {!rules.length && <p className="muted">暂无语感规则。</p>}
        <PaginatedList<Row> items={rules} label="语感规则" resetKey={writer.id} compact>
          {items => items.map(entry => {
            const sourceUrl = c.me.role === 'admin' && entry.source === 'feishu_style' && feishuSourceUrl(entry.source_url);
            return <div key={entry.id}>
              <div className="writer-rule-title">
                <strong>{entry.title}</strong>
                <span>{KINDS[entry.kind]} · {RULE_SOURCES[entry.source] ?? '改稿学习'} · {entry.status === 'adopted' ? '已采纳' : '候选'}</span>
                {sourceUrl && <a href={sourceUrl} target="_blank" rel="noopener noreferrer">查看来源文档</a>}
              </div>
              <p><del>{entry.before || '（无）'}</del> → <ins>{entry.after || '（删除）'}</ins></p>
              {canManage && !archived && <div className="button-row">
                {entry.status === 'candidate' && <button disabled={disabled} onClick={() => {
                  if (entry.source === 'learned') { setEvidence(entry); setEvidenceIds([]); }
                  else void updateRule(`${rulePath}/${entry.id}/adopt`, {}, '语感已采纳，请重新生成老板说明书');
                }}>采纳语感</button>}
                <button disabled={disabled} onClick={() => updateRule(`${rulePath}/${entry.id}/archive`, {}, '语感已归档，请重新生成老板说明书')}>归档语感</button>
              </div>}
            </div>;
          })}
        </PaginatedList>
      </div>
    </details>
    {rule && <Modal title="新增语感候选" onClose={() => setRule(null)}>
      <form onSubmit={async event => {
        event.preventDefault();
        if (await updateRule(rulePath, rule, '语感候选已保存')) setRule(null);
      }}>
        <Field label="处理方式"><select value={rule.kind} onChange={event => setRule({ ...rule, kind: event.target.value })}>
          {Object.entries(KINDS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select></Field>
        <Field label="来源"><select value={rule.source} onChange={event => setRule({ ...rule, source: event.target.value })}>
          <option value="manual">人工设定偏好</option><option value="learned">真实改稿规律（采纳时须3篇独立证据）</option>
        </select></Field>
        <Field label="规则说明"><input required maxLength={200} value={rule.title} onChange={event => setRule({ ...rule, title: event.target.value })} /></Field>
        <Field label="改前"><textarea rows={2} maxLength={1000} value={rule.before} onChange={event => setRule({ ...rule, before: event.target.value })} /></Field>
        <Field label="改后"><textarea rows={2} maxLength={1000} value={rule.after} onChange={event => setRule({ ...rule, after: event.target.value })} /></Field>
        <div className="modal-actions"><button className="primary" disabled={disabled}>保存候选</button></div>
      </form>
    </Modal>}
    {evidence && <Modal title="选择3篇独立改稿证据" onClose={() => setEvidence(null)}>
      <form onSubmit={async event => {
        event.preventDefault();
        if (await updateRule(`${rulePath}/${evidence.id}/adopt`, { evidence_ids: evidenceIds }, '语感已采纳，请重新生成老板说明书')) setEvidence(null);
      }}>
        <p className="muted">选择属于当前档案、且有真实修改记录的3篇独立内容。</p>
        {drafts.filter(draft => draft.writer_snapshot?.id === writer.id && draft.history?.some((h: Row) => h.body && h.body !== draft.body)).map(draft =>
          <label className="check-row" key={draft.id}><input type="checkbox" checked={evidenceIds.includes(draft.id)}
            onChange={event => setEvidenceIds(event.target.checked ? [...evidenceIds, draft.id] : evidenceIds.filter(id => id !== draft.id))} />{draft.title}</label>)}
        <div className="modal-actions"><button className="primary" disabled={disabled}>确认采纳</button></div>
      </form>
    </Modal>}
    {learning && <Modal title="从云文档学习口吻" onClose={() => { if (!saving) setLearning(null); }}>
      <form onSubmit={learnStyle}>
        <p className="muted">系统只读取指定发言人的原话并生成候选语感，不自动采纳、不改写已有配置，也不保留原文姓名和案例细节。</p>
        <Field label="文档链接">
          <input type="url" required maxLength={2048} placeholder="https://example.feishu.cn/docx/..." autoFocus disabled={saving}
            value={learning.url} onChange={event => setLearning({ ...learning, url: event.target.value })} />
        </Field>
        <Field label="要学习的发言人">
          <input required maxLength={100} placeholder="例如：张总、李总" disabled={saving}
            value={learning.speaker} onChange={event => setLearning({ ...learning, speaker: event.target.value })} />
        </Field>
        {learningError && <p role="alert" className="error-text">{learningError}</p>}
        <div className="modal-actions">
          <button type="button" disabled={saving} onClick={() => setLearning(null)}>取消</button>
          <button className="primary" type="submit" disabled={saving || !learning.url.trim() || !learning.speaker.trim()}>
            {saving ? '正在分析…' : '分析并生成候选'}
          </button>
        </div>
      </form>
    </Modal>}
  </>;
}
