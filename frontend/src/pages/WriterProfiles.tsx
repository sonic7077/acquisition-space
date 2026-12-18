import DeleteRecordButton from "../components/DeleteRecordButton";
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { ArrowRight, Check, Copy, HelpCircle, Pencil, Plus, Sparkles } from 'lucide-react';
import { api, patch, post, type Row } from '../api';
import { Card, Field, Modal, getError } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import { useRows, type Ctx } from '../context';

const STATUS: Record<string, string> = {
  draft: '草稿', compiled: '待审核', active: '可用', stale: '需更新', archived: '已归档',
};
const SKILL_TEXT_LIMIT = 120000;
const CORE_REQUIRED_INDICES = [0, 1, 2, 4, 6, 7] as const;
const OPTIONAL_INDICES = [3, 5, 8, 9, 10, 11] as const;
const PLATFORM_QUICK_CHIPS = ['视频号', '抖音', '小红书', '公众号'] as const;
const DEFAULT_NEW_ANSWERS: Record<number, string> = {
  11: PLATFORM_QUICK_CHIPS.join('、'),
};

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
  onRewrite?: (writerId: string) => void;
}

export default function WriterProfiles({ c, onRewrite }: Props) {
  const writers = useRows('/writers', c.version);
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
              ? `当前填写提示与示例已按「${confirmedIndustry}」行业对齐；填完下方 ${coreIndices.length} 项核心必填即可直接生成《老板说明书》，进阶选填可按需补充（口播字数留空不限制）。鼠标移至每题后的「?」图标可查看行业说明并复制示例。`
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
                ? '留空不限制，根据原始文案改写生成'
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
                    <small className="muted">信任背书、同行反差观点、口头禅、称呼习惯、字数上限、发布平台</small>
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
    {skillEditor && <Modal title="编辑老板说明书" onClose={() => { if (!busy) setSkillEditor(null); }}>
      <form onSubmit={saveSkill}>
        <p className="muted">保存后将同步更新知识库「老板说明书」及默认写手首条规则。重新生成老板说明书会根据 12 问重新生成正文。</p>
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
