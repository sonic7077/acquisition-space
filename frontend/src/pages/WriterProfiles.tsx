import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  Check,
  Copy,
  HelpCircle,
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
import { useRows, type Ctx } from '../context';

const STATUS: Record<string, string> = {
  draft: '草稿',
  compiled: '待审核',
  active: '可用',
  stale: '需更新',
  archived: '已归档',
};
const ALL_QUESTION_INDICES = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11] as const;
const DEFAULT_REQUIRED_INDICES = [0, 1, 2, 4, 6, 7] as const;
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
  canApply,
  onApplyExample,
  onCopySuccess,
}: {
  displayNo: number;
  guide?: QuestionGuide;
  hasIndustry: boolean;
  industryLabel?: string;
  canApply?: boolean;
  onApplyExample?: (text: string) => void;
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
      onCopySuccess(`第 ${displayNo} 项参考示例已复制`);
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
        aria-label={`第${displayNo}项填写提示与行业参考`}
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
          {guide?.tip && (
            <div className="q-hint-section">
              <div className="q-hint-title">
                填写说明{industryLabel ? ` · ${industryLabel}` : ''}
              </div>
              <p>{guide.tip}</p>
            </div>
          )}
          {hasIndustry && guide?.example ? (
            <div className="q-hint-section">
              <div className="q-hint-example-head">
                <span className="q-hint-title">
                  行业参考内容{industryLabel ? `（${industryLabel}）` : ''}
                </span>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  {canApply && onApplyExample && (
                    <button
                      type="button"
                      className="q-hint-copy-btn"
                      onClick={() => {
                        onApplyExample(guide.example);
                        setOpen(false);
                      }}
                    >
                      <Wand2 size={12} />
                      填入参考
                    </button>
                  )}
                  <button type="button" className="q-hint-copy-btn" onClick={copyExample}>
                    {copied ? <Check size={12} /> : <Copy size={12} />}
                    {copied ? '已复制' : '复制示例'}
                  </button>
                </div>
              </div>
              <div className="q-hint-example-box">{guide.example}</div>
            </div>
          ) : (
            <div className="q-hint-section">
              <p className="muted">请先在上方填写「所属行业」并点击「确认」，此处将自动按您所属行业展示专属参考内容。</p>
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

function writerForm(
  writer?: Row,
  defaults?: Record<string, string>,
): WriterForm {
  return {
    name: writer?.name || '',
    industry: writer?.industry || '',
    answers: Array.from({ length: 12 }, (_, index) => {
      if (writer) return writer?.answers?.[index] || '';
      return defaults?.[String(index)] ?? '';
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
  const [hotQuestionsLoading, setHotQuestionsLoading] = useState(false);

  const isAdmin = c.me.role === 'admin';
  const canManage = c.me.role !== 'member';

  useEffect(() => {
    let active = true;
    api<Row>('/writers/reference')
      .then((result) => {
        if (!active) return;
        setRefs(result);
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

  const coreIndices: readonly number[] = Array.isArray(refs?.required_indices) && refs.required_indices.length
    ? refs.required_indices
    : DEFAULT_REQUIRED_INDICES;
  const defaultsMap: Record<string, string> | undefined = refs?.default_answers;

  const data = changes?.fields ?? writerForm(current, defaultsMap);
  const effectiveQuestions: string[] = Array.isArray(refs?.questions) ? refs.questions : [];
  const coreCompleted = coreIndices.filter((idx) => (data.answers[idx] || '').trim()).length;
  const totalCompleted = ALL_QUESTION_INDICES.filter((idx) => (data.answers[idx] || '').trim()).length;
  const lengthLimit = (data.answers[10] || '').trim();
  const validLimit = !lengthLimit || (/^[0-9]+$/.test(lengthLimit) && Number(lengthLimit) >= 1 && Number(lengthLimit) <= 10000);
  const questionGuides: QuestionGuide[] = activeGuides ?? (Array.isArray(refs?.question_guides) ? refs.question_guides : []);
  const trimmedIndustry = data.industry.trim();
  const hasConfirmedIndustry = Boolean(confirmedIndustry);
  const industryDirty = Boolean(trimmedIndustry) && trimmedIndustry !== confirmedIndustry;

  async function applyIndustryGuides(
    industryText: string,
    opts?: { notify?: boolean; openSection?: boolean },
  ) {
    const clean = industryText.trim();
    setGuidesLoading(true);
    try {
      const res = await post('/writers/question-guides', { industry: clean });
      if (Array.isArray(res?.guides) && res.guides.length === 12) {
        setActiveGuides(res.guides);
        setConfirmedIndustry(clean);
        if (opts?.openSection) setDetailsOpen(true);
        if (opts?.notify && clean) {
          c.notify(`已按所属行业「${clean}」更新 12 项问题的问号参考示例`);
        }
      }
    } catch (err) {
      if (opts?.notify) c.notify(getError(err));
    } finally {
      setGuidesLoading(false);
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
    let active = true;
    post('/writers/question-guides', { industry: savedIndustry })
      .then((res) => {
        if (!active) return;
        if (Array.isArray(res?.guides) && res.guides.length === 12) {
          setActiveGuides(res.guides);
          setConfirmedIndustry(savedIndustry);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [current?.id, current?.industry]);

  function selectWriter(id: string) {
    setSelected(id);
    setChanges(null);
    setIsEditing(false);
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
      }
    } finally {
      setBusy(false);
    }
  }

  const cardAction = current ? (
    <div className="button-row" data-tour="boss-card-actions">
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
          title={!canModifyRecord ? '该档案已审核启用，如需重新建立可先注销档案或联系管理员' : '编辑老板说明书 12 项档案内容'}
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
            <div data-tour="boss-name-input">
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
            </div>
            <div className="field" data-tour="boss-industry-row">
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
                老板说明书 12 项设定（已填 {totalCompleted}/12 项 · 核心必填 {coreCompleted}/{coreIndices.length} 项）
              </span>
              {hasConfirmedIndustry && <span className="industry-aligned-pill">已按「{confirmedIndustry}」生成问号参考</span>}
            </summary>
            <p className="muted writer-q-intro">
              {hasConfirmedIndustry
                ? `已根据所属行业「${confirmedIndustry}」生成 12 项问题的专属参考内容，鼠标移入或点击每题右侧「?」即可查看并一键填入。`
                : industryDirty
                  ? `已输入所属行业「${trimmedIndustry}」，请点击上方「确认」按钮，各问题右侧「?」将立即生成对应行业参考内容。`
                  : '请先填写上方「所属行业」并点击「确认」，各问题右侧「?」将按行业动态给出填写说明与参考示例。'}
            </p>
            {!refs && <CartoonLoading compact text="正在读取老板说明书 12 项问题，请稍等…" />}
            {refs && (
              <>
                <div className="writer-tier-head">
                  <strong>老板说明书全部设定（共 12 项）</strong>
                  <span className={'badge' + (coreCompleted === coreIndices.length ? ' good' : '')}>
                    核心必填 {coreCompleted}/{coreIndices.length}
                  </span>
                  <span className="muted">
                    {current && !isEditing
                      ? '如需修改档案内容，请点击右上角「编辑档案」'
                      : `完成 ${coreIndices.length} 项带 * 核心必填即可生成并同步《老板说明书》`}
                  </span>
                </div>
                <div className="writer-questionnaire">
                  {ALL_QUESTION_INDICES.map((index, pos) => {
                    const displayNo = pos + 1;
                    const required = coreIndices.includes(index);
                    const question: string = effectiveQuestions[index] || '';
                    const inputId = `boss-q-${index + 1}`;
                    const guide = questionGuides[index];
                    const fieldPlaceholder = index === 10
                      ? '留空不限制，根据原始文案改写生成'
                      : hasConfirmedIndustry
                        ? (guide?.placeholder || (guide?.example ? `例如：${guide.example}` : ''))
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
                            {required && <span className="writer-req-star" aria-hidden="true">{'\u2060'}*</span>}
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
                              industryLabel={confirmedIndustry || undefined}
                              canApply={isEditingForm && !busy && index !== 10}
                              onApplyExample={(exampleText) => {
                                changeFields({
                                  answers: data.answers.map((answer, i) => (i === index ? exampleText : answer)),
                                });
                                c.notify(`已将「${confirmedIndustry}」参考内容填入第 ${displayNo} 项，可按需微调`);
                              }}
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
                  })}
                </div>
              </>
            )}
          </details>

          <div className="button-row ip-skill-footer" data-tour="boss-generate-btn">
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

      {deregisterOpen && current && (
        <Modal title="注销老板档案" onClose={() => { if (!busy) setDeregisterOpen(false); }}>
          <div className="deregister-warning-box">
            <AlertTriangle size={20} />
            <div>
              <strong>注销后将失去所有档案已保存信息，请谨慎操作！</strong>
              <p>
                确认注销后，老板档案「{current.name}」及自动同步至知识库的《老板说明书》将被一并清除，且无法恢复。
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
