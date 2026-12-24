import {useEffect,useRef,useState} from 'react';
import {api,post,saveText,type Row} from '../api';
import {type Ctx,useRows,useRowsState} from '../context';
import {Modal,Field,Notice,Badge,STATE} from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import LeadDemandSelect, {effectiveLeads} from './LeadDemandSelect';
import WorkCommentPicker from './WorkCommentPicker';
import {isManualMaterial} from './materialHelpers';
import WritingStrategyPicker, {emptyWritingStrategy, type WritingStrategyValue} from '../components/WritingStrategyPicker';
import './MaterialWriterDialog.css';

export type WriterPreference = {writerId: string};
type FeishuTranscriptResult = {status: string; message?: string};
type TranscriptResult = {
  status?: 'idle' | 'queued' | 'running' | 'completed' | 'failed';
  progress?: number;
  stage?: string;
  text?: string;
  has_text?: boolean;
  proofread?: boolean;
  proofread_changed?: boolean;
  model_proofread_available?: boolean;
  cached?: boolean;
  error?: string;
  feishu?: FeishuTranscriptResult;
};

const DIRECT_DRAFT_SKILLS: Array<{ id: string; label: string }> = [
  { id: 'original-video-writer', label: '原创口播' },
  { id: 'viral-rewrite-writer', label: '复刻口播' },
  { id: 'gzh-writer', label: '公众号' },
  { id: 'tietu-writer', label: '图文贴' },
  { id: 'moments-writer', label: '朋友圈' },
];

function computeJobDisplay(job: Row, nowMs: number): { percent: number; stage: string } {
  const base = Math.max(0, Math.min(100, Math.round(Number(job.progress ?? 0))));
  if (job.status === 'completed') return { percent: 100, stage: job.stage || '已生成完成' };
  if (job.status === 'failed') return { percent: base, stage: job.stage || '生成失败' };
  if (job.status === 'queued') return { percent: Math.max(5, base || 5), stage: job.stage || '任务已排队，等待后台执行' };
  const startedMs = job.started_at ? Date.parse(job.started_at) : NaN;
  const elapsedSec = Number.isFinite(startedMs) ? Math.max(0, (nowMs - startedMs) / 1000) : 0;
  const estimated = base >= 85 ? base : Math.min(92, Math.max(base || 20, Math.round(20 + (elapsedSec / 45) * 68)));
  return { percent: estimated, stage: job.stage || '正在组织上下文并调用模型生成' };
}

export default function MaterialWriterDialog({
  c,
  material,
  onClose,
  preferredWriter,
  sourceKind = 'materials',
  initialTopicLead = null,
  initialTopicTitle = '',
}: {
  c: Ctx;
  material: Row;
  onClose: () => void;
  preferredWriter?: WriterPreference | null;
  sourceKind?: 'materials' | 'drafts';
  initialTopicLead?: Row | null;
  initialTopicTitle?: string;
}) {
  const isAdmin = c.me.role === 'admin';
  const kouboLocked = Boolean(c.me.career?.chosen && Number(c.me.career?.level || 0) < 2);
  const isMaterial = sourceKind === 'materials';
  const isManual = isMaterial && isManualMaterial(material);
  const extract = sourceKind === 'materials' && material.transcript_supported === true;
  const [manualWriterId,setManualWriterId]=useState<string|null>(null),[reference,setReference]=useState(() => (isManual && material.body ? String(material.body) : '')),[confirmed,setConfirmed]=useState(false),[instructions,setInstructions]=useState(''),[commentIds,setCommentIds]=useState<string[]>([]),[needId,setNeedId]=useState(initialTopicLead?.id || ''),[topicTitle,setTopicTitle]=useState(initialTopicTitle || ''),[evidenceIds,setEvidenceIds]=useState<string[]>([]),[strategy,setStrategy]=useState<WritingStrategyValue>(() => emptyWritingStrategy('viral-rewrite-writer')),[context,setContext]=useState<Row|null>(null),[busy,setBusy]=useState(false),[job,setJob]=useState<Row|null>(null),[recentJob,setRecentJob]=useState<Row|null>(null),[checkingJob,setCheckingJob]=useState(true),[requestId,setRequestId]=useState(()=>crypto.randomUUID()),[pollError,setPollError]=useState(''),[showDirectionChoice,setShowDirectionChoice]=useState(false),[directSkill,setDirectSkill]=useState('original-video-writer'),[savingDirect,setSavingDirect]=useState(false),[nowMs,setNowMs]=useState(() => Date.now());
  const transcriptPath = `/materials/${material.id}/transcript`;
  const [transcript, setTranscript] = useState<TranscriptResult>({});
  const [transcriptPending, setTranscriptPending] = useState(extract);
  const [transcriptError, setTranscriptError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [feishuBusy, setFeishuBusy] = useState(false);
  const [feishuError, setFeishuError] = useState('');
  const [proofreading, setProofreading] = useState(false);
  const [proofreadNote, setProofreadNote] = useState('');
  const referenceEdited = useRef(false);
  const receivedTranscript = useRef(false);
  const autoProofreadTriggered = useRef(false);
  const jobPanel = useRef<HTMLDivElement>(null);
  const directionPanel = useRef<HTMLDivElement>(null);

  // Restore any ongoing async writing/analysis job when reopening the dialog
  useEffect(() => {
    const controller = new AbortController();
    const latestPath = `/${sourceKind}/${material.id}/${isMaterial ? 'writing' : 'analysis'}/latest-job`;
    setCheckingJob(true);
    api<{ active_job?: Row | null; recent_job?: Row | null }>(latestPath, { signal: controller.signal, cache: 'no-store' })
      .then((res) => {
        if (controller.signal.aborted || !res) return;
        if (res.active_job) {
          setJob(res.active_job);
          setRecentJob(null);
          if (res.active_job.reference_preview && !referenceEdited.current) {
            setReference(String(res.active_job.reference_preview));
          }
        } else if (res.recent_job) {
          setRecentJob(res.recent_job);
        }
      })
      .catch(() => {
        // ignore lookup errors; user can still submit normally
      })
      .finally(() => {
        if (!controller.signal.aborted) setCheckingJob(false);
      });
    return () => controller.abort();
  }, [material.id, sourceKind, isMaterial]);

  useEffect(() => {
    if (!extract) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let failures = 0;
    const apply = (result: TranscriptResult): boolean => {
      setTranscript(result);
      if (result.text && !receivedTranscript.current) {
        receivedTranscript.current = true;
        if (!referenceEdited.current) {
          setReference(result.text);
          setConfirmed(false);
          setContext(null);
          setRequestId(crypto.randomUUID());
        }
      } else if ((result.has_text || result.status === 'completed') && !receivedTranscript.current) {
        receivedTranscript.current = true;
      }
      const running = result.status === 'queued' || result.status === 'running';
      setTranscriptPending(running);
      setTranscriptError(
        result.status === 'failed'
          ? result.error || '逐字稿提取失败，请重试或手工补录。'
          : '',
      );
      return running || result.feishu?.status === 'pending';
    };
    async function poll() {
      try {
        const result = await api<TranscriptResult>(transcriptPath, {signal: controller.signal});
        if (controller.signal.aborted) return;
        failures = 0;
        if (apply(result)) timer = window.setTimeout(poll, 900);
        else if (result.status === 'idle') setTranscriptError('转写任务已结束，请重试提取。');
      } catch {
        if (controller.signal.aborted) return;
        if (++failures < 3) timer = window.setTimeout(poll, 1500);
        else {
          setTranscriptPending(false);
          if (receivedTranscript.current) {
            setTranscript(current => ({...current, feishu: {status: 'failed', message: '读取同步状态失败。'}}));
          } else setTranscriptError('读取转写进度失败，请重试或手工补录。');
        }
      }
    }
    async function start() {
      try {
        const current = await api<TranscriptResult>(transcriptPath, {signal: controller.signal});
        if (controller.signal.aborted) return;
        if (current.status !== 'idle' && !(current.status === 'failed' && attempt > 0)) {
          if (apply(current)) timer = window.setTimeout(poll, 900);
          return;
        }
        const result = await api<TranscriptResult>(transcriptPath + '?background=true', {
          method: 'POST', body: '{}', signal: controller.signal,
        });
        if (!controller.signal.aborted && apply(result)) timer = window.setTimeout(poll, 900);
      } catch (error) {
        if (controller.signal.aborted) return;
        setTranscriptPending(false);
        setTranscriptError(error instanceof Error ? error.message : '转写请求失败，请重试或手工补录。');
      }
    }
    timer = window.setTimeout(start, 0);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [extract, transcriptPath, attempt]);

  // Automatically proofread legacy cached transcripts that were saved before AI typo-checking was enabled
  useEffect(() => {
    if (
      !extract
      || autoProofreadTriggered.current
      || transcript.status !== 'completed'
      || !transcript.text
      || transcript.proofread
      || !transcript.model_proofread_available
    ) {
      return;
    }
    autoProofreadTriggered.current = true;
    const controller = new AbortController();
    setProofreading(true);
    setProofreadNote('正在通过 AI 模型校验纠正原始口播同音错别字…');
    api<{ ok?: boolean; proofread?: boolean; changed?: boolean; text?: string }>(
      `${transcriptPath}/proofread`,
      {
        method: 'POST',
        body: JSON.stringify({ manual: false, persist: true }),
        signal: controller.signal,
      },
    )
      .then((res) => {
        if (controller.signal.aborted || !res?.ok || !res.text) return;
        setTranscript((prev) => ({
          ...prev,
          text: res.text,
          proofread: true,
          proofread_changed: Boolean(res.changed),
        }));
        if (!referenceEdited.current) {
          setReference(res.text);
          setContext(null);
          setRequestId(crypto.randomUUID());
        }
        setProofreadNote(res.changed ? '✓ AI 已自动校验并修正原始口播同音错别字' : '✓ AI 已校验原始口播文案，未发现明显错别字');
      })
      .catch(() => {
        if (!controller.signal.aborted) setProofreadNote('');
      })
      .finally(() => {
        if (!controller.signal.aborted) setProofreading(false);
      });
    return () => controller.abort();
  }, [extract, transcriptPath, transcript.status, transcript.text, transcript.proofread, transcript.model_proofread_available]);

  async function runManualProofread() {
    const currentText = reference.trim();
    if (!currentText || proofreading) return;
    setProofreading(true);
    setProofreadNote('正在通过 AI 模型校验纠正口播错别字…');
    try {
      const endpoint = isMaterial && extract ? `${transcriptPath}/proofread` : '/transcripts/proofread';
      const payload = isMaterial && extract
        ? { text: currentText, manual: true, persist: !referenceEdited.current }
        : { text: currentText, title: String(material.title || '') };
      const res = await c.run(() => post(endpoint, payload));
      if (res?.text) {
        setReference(String(res.text));
        if (isMaterial && extract && !referenceEdited.current) {
          setTranscript((prev) => ({ ...prev, text: String(res.text), proofread: true, proofread_changed: Boolean(res.changed) }));
        }
        invalidate();
        const msg = res.changed ? '✓ AI 已修正口播同音错别字与标点，请对照核实' : '✓ AI 校验完成，未发现明显口播错别字';
        setProofreadNote(msg);
        c.notify(msg);
      } else {
        setProofreadNote('');
      }
    } finally {
      setProofreading(false);
    }
  }
  async function retryFeishu() {
    setFeishuBusy(true);
    setFeishuError('');
    try {
      const feishu: FeishuTranscriptResult = await post(transcriptPath + '/feishu', {});
      setTranscript(current => ({...current, feishu}));
      if (feishu.status === 'pending') setAttempt(value => value + 1);
    } catch (error) {
      setFeishuError(error instanceof Error ? error.message : '同步失败，请重试。');
    } finally {
      setFeishuBusy(false);
    }
  }
  const { rows: defaults, loading: defaultsLoading, error: defaultsError, reload: reloadDefaults } = useRowsState(
    c.can('writers') ? '/default-writers' : '/default-writers/options',
    c.version,
  );
  const { rows: rawPersonal, loading: writersLoading, error: writersError, reload: reloadWriters } = useRowsState(
    !isMaterial ? (c.can('writers') ? '/writers' : '/writers/options') : '',
    c.version,
  );
  const personal=rawPersonal
    .filter(w=>w.status==='active'&&w.kind==='assistant')
    .sort((a,b)=>Number(Boolean(b.is_default))-Number(Boolean(a.is_default))
      || String(b.updated_at||'').localeCompare(String(a.updated_at||'')));
  const leadsPath = (c.can('materials') || c.can('drafts'))
    ? (isMaterial ? `/materials/${material.id}/leads` : '/records/leads')
    : '';
  const leads=useRows(leadsPath,c.version);
  const baseDemands = isMaterial
    ? leads.filter(lead => lead.effective_demand === true)
    : effectiveLeads(leads);
  const demands = initialTopicLead && !baseDemands.some(lead => lead.id === initialTopicLead.id)
    ? [initialTopicLead, ...baseDemands]
    : baseDemands;
  const selectedNeedId=demands.some(lead=>lead.id===needId)?needId:'';
  const selectedLeadObj = demands.find(lead => lead.id === selectedNeedId) || null;
  const drafts=useRows(c.can('drafts') ? '/drafts' : '',c.version).filter(d=>d.history?.some((h:Row)=>h.body&&h.body!==d.body));
  const initWriter = defaults.find(w => w.id === 'default:ip-writer-skill-builder');
  const builtins=defaults.filter(w=>w.kind==='assistant');
  const options=isMaterial ? (initWriter ? [initWriter] : []) : [...personal,...builtins];
  const preferred=personal.find(w=>w.id===preferredWriter?.writerId);
  const chosen=isMaterial
    ? initWriter
    : (options.find(w=>w.id===manualWriterId)||preferred||personal[0]||builtins.find(w=>w.id==='default:writer-self-evolve'));
  const aux=!isMaterial && chosen?.kind==='assistant';
  const anyWritersLoading = isMaterial ? defaultsLoading : writersLoading;
  const activeWriterError = isMaterial ? defaultsError : writersError;
  const reloadActiveWriters = isMaterial ? reloadDefaults : reloadWriters;
  function invalidate(){setContext(null);setRequestId(crypto.randomUUID())}
  const jobId = job?.id;
  const generating = job?.status === 'queued' || job?.status === 'running';
  const completed = job?.status === 'completed';
  const failed = job?.status === 'failed';
  useEffect(() => {
    if (jobId) jobPanel.current?.scrollIntoView({block: 'nearest'});
  }, [jobId]);
  useEffect(() => {
    if (showDirectionChoice) directionPanel.current?.scrollIntoView({block: 'nearest'});
  }, [showDirectionChoice]);
  useEffect(() => {
    if (!generating) return;
    const tick = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(tick);
  }, [generating]);
  useEffect(() => {
    if (!jobId || !generating) return;
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const latest = await api<Row>(`/jobs/${jobId}`, {signal: controller.signal, cache: 'no-store'});
        if (controller.signal.aborted) return;
        if (!latest) throw new Error('任务不可见');
        setJob(latest);
        setPollError('');
        if (latest.status === 'completed' || latest.status === 'failed') return;
      } catch {
        if (controller.signal.aborted) return;
        setPollError('状态获取失败，后台任务仍在运行，稍后将自动重试查询。');
      }
      timer = window.setTimeout(poll, 2000);
    }
    timer = window.setTimeout(poll, 1500);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [jobId, generating]);

  async function submit(generate: boolean) {
    if (!chosen) return;
    setBusy(true);
    setShowDirectionChoice(false);
    try {
      const allowAnyLead = Boolean(initialTopicLead && selectedNeedId === initialTopicLead.id);
      const inputs = {
        writer_id: chosen.id,
        writer_version: chosen.version,
        reference,
        need_id: selectedNeedId || null,
        allow_any_lead: allowAnyLead,
        topic_title: allowAnyLead ? topicTitle.trim() : '',
        request_id: requestId,
        koubo_route: (isAdmin && !kouboLocked) ? (strategy.koubo_route || 'auto') : 'auto',
        world_name: (isAdmin && !kouboLocked) ? strategy.world_name.trim() : '',
        primary_style: isAdmin ? (strategy.primary_style || null) : null,
        secondary_style: isAdmin ? (strategy.secondary_style || null) : null,
      };
      const analysis = { source_version: material.version, enhancement_version: chosen.enhancement_version,
        transcript_confirmed: confirmed, comment_ids: commentIds, evidence_ids: evidenceIds, instructions };
      const path = `/${sourceKind}/${material.id}/${isMaterial ? 'writing' : 'analysis'}${generate ? '' : '/context'}`;
      const result = await c.run(() => post(path, isMaterial ? inputs : { ...inputs, ...analysis }),
        generate ? (isMaterial
          ? '写手任务已提交。可以关闭此窗口，重新打开可继续查看实时进度，完成后在「审稿」查看内容。'
          : '写手任务已提交，结果另存') : undefined);
      if (result) {
        if (generate) {
          setRecentJob(null);
          setJob(result);
        } else {
          setContext(result);
        }
      }
    } finally {
      setBusy(false);
    }
  }

  async function saveManualAsDirectDraft() {
    const bodyText = reference.trim() || String(material.body || '').trim();
    if (!bodyText || savingDirect) return;
    setSavingDirect(true);
    try {
      const allowAnyLead = Boolean(initialTopicLead && selectedNeedId === initialTopicLead.id);
      const created = await c.run(
        () => post(`/materials/${material.id}/direct-draft`, {
          title: String(material.title || '').trim(),
          body: bodyText,
          skill: directSkill,
          need_id: selectedNeedId || null,
          allow_any_lead: allowAnyLead,
        }),
        '已直接保存为稿件并转入「审稿」',
      );
      if (created?.id) {
        onClose();
        c.go('drafts', created.id);
      }
    } finally {
      setSavingDirect(false);
    }
  }

  function handlePrimarySubmitClick() {
    if (isManual) {
      setShowDirectionChoice(true);
      return;
    }
    void submit(true);
  }

  const transcriptDone = Boolean(transcript.text || transcript.has_text || transcript.status === 'completed');
  const showTranscriptLoader = extract && transcriptPending && !transcriptDone;
  const topLoadingText = showTranscriptLoader
    ? ''
    : checkingJob
      ? '正在检查该素材是否有进行中的写手任务…'
      : anyWritersLoading && !chosen
        ? '正在加载初始化写手，请稍等…'
        : '';
  const canSubmit = isManual
    ? Boolean(reference.trim() || String(material.body || '').trim())
    : (!!chosen && (!isMaterial || !!reference.trim()));
  const jobDisplay = job ? computeJobDisplay(job, nowMs) : null;

  return <Modal title={sourceKind==='drafts'?'稿件辅助分析':'素材调用写手'} onClose={onClose} closeOnBackdrop={false}>
    <p>{material.title}{sourceKind==='materials'&&material.source?.startsWith('https://')&&(
      <> · <a href={material.source} target="_blank" rel="noreferrer">查看原作品</a></>
    )}</p>
    {topLoadingText && <CartoonLoading compact text={topLoadingText} />}
    {!job && recentJob && (
      <div className={`writer-recent-banner${recentJob.status === 'failed' ? ' is-failed' : ''}`}>
        <span>
          {recentJob.status === 'completed'
            ? '后台写手任务刚刚已完成，已自动生成待审稿件，可直接查看。'
            : `最近一次写手任务未完成：${recentJob.error || '请修改后重试'}`}
        </span>
        {recentJob.status === 'completed' && (
          <button
            type="button"
            className="primary"
            onClick={async () => {
              await c.run(async () => true);
              onClose();
              c.go(recentJob.analysis_id ? 'writers' : 'drafts', recentJob.draft_id);
            }}
          >
            {recentJob.analysis_id ? '查看辅助分析' : '立即查看待审稿'}
          </button>
        )}
      </div>
    )}
    {isMaterial && (
      <Notice>
        当前使用<strong>初始化写手</strong>基于爆款素材生成通用母稿
      </Notice>
    )}
    {!isMaterial && (
      <Field label="选择写手">
        <select aria-label="选择写手" disabled={!!job || (anyWritersLoading && !chosen)} value={chosen?.id||''} onChange={e=>{setManualWriterId(e.target.value);invalidate()}}>
          {!chosen&&<option value="" disabled>正在读取写手…</option>}
          {!!personal.length&&<optgroup label="自建辅助写手">{personal.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</optgroup>}
          {!!builtins.length && <optgroup label="辅助分析写手">{builtins.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</optgroup>}
        </select>
      </Field>
    )}
    {activeWriterError && !chosen && <div className="button-row"><p className="error-text" role="alert">写手配置读取失败：{activeWriterError}</p><button type="button" onClick={reloadActiveWriters}>重新加载</button></div>}
    {!isMaterial && (
      <Notice>{aux?'此能力输出辅助分析报告，不生成可发表稿件；建议须单独审核后才能成为规则。':'此能力生成独立待审稿，并匹配共享库里与文体和任务相关的已核验资料。'}{chosen?.knowledge?` 当前有效知识 ${chosen.knowledge.count} 条。`:''}</Notice>
    )}
    {extract && <div className="transcript-status">
      {(transcriptPending || transcriptDone) && <>
        <div className="transcript-progress-label">
          <span>{transcript.stage || (transcriptDone ? '逐字稿已保存' : '正在读取转写任务')}</span>
          <strong>{transcriptDone ? 100 : transcript.progress ?? 0}%</strong>
        </div>
        <progress aria-label="逐字稿提取进度" max={100} value={transcriptDone ? 100 : transcript.progress ?? 0}/>
      </>}
      {showTranscriptLoader && <CartoonLoading compact text={transcript.stage || '正在后台提取逐字稿，请稍等…'} />}
      {transcript.text && (
        <p>
          视频语音已转写{transcript.cached ? ' · 已复用转写结果' : ''}
          {transcript.proofread ? ' · 已通过 AI 错别字校验' : ''}。可查看或直接对照原视频微调。
        </p>
      )}
      {transcriptError && <>
        <p className="error-text" role="alert">{transcriptError}</p>
        <button type="button" disabled={!!job||busy} onClick={()=>{
          setTranscript({});
          setTranscriptError('');
          setTranscriptPending(true);
          setAttempt(value=>value+1);
        }}>重试提取</button>
      </>}
      {transcript.feishu && <div className="transcript-feishu">
        <p className={['failed', 'conflict'].includes(transcript.feishu.status) ? 'error-text' : 'muted'} role="status">
          {feishuBusy ? '正在同步' : transcript.feishu.message ||
            (transcript.feishu.status === 'pending' ? '正在同步' :
              transcript.feishu.status === 'synced' ? '已同步到作品表' : '逐字稿尚未同步')}
        </p>
        {!['pending', 'synced'].includes(transcript.feishu.status) &&
          <button type="button" disabled={feishuBusy} onClick={retryFeishu}>重新同步</button>}
        {feishuError && <p className="error-text" role="alert">{feishuError}</p>}
      </div>}
    </div>}
    {isManual ? (
      <Notice>此素材为本人手工录入，点击「提交写手任务」后可选择直接保存为稿件并转入审稿，或继续交由 AI 写手进行改写。</Notice>
    ) : (
      isMaterial && !extract && <Notice>此素材不支持语音自动转写（如图文笔记或超长视频）；列表“已同步”仅代表作品基础信息已同步，可手工粘贴或一键填入原作品文案。</Notice>
    )}
    <Field label={isManual ? '素材正文 / 逐字稿' : '原始口播文案（对标逐字稿）'}>
      <textarea
        aria-label={isManual ? '素材正文 / 逐字稿' : '对标逐字稿'}
        disabled={!!job}
        rows={5}
        maxLength={20000}
        value={reference}
        onChange={e=>{
          referenceEdited.current=true;
          setReference(e.target.value);
          setConfirmed(false);
          setProofreadNote('');
          invalidate();
        }}
        placeholder={transcriptPending?'正在自动提取原始口播逐字稿，也可手工粘贴原视频口播全文。':'展示原视频语音转写的原始口播文案，也可手工粘贴或修改。'}
      />
    </Field>
    <div className="button-row" style={{ alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
      {!job && reference.trim().length >= 8 && (
        <button
          type="button"
          disabled={busy || proofreading}
          onClick={() => void runManualProofread()}
        >
          {proofreading ? 'AI 校验纠错中…' : 'AI 校验纠错'}
        </button>
      )}
      {isMaterial && !extract && !reference.trim() && material.body && !job && (
        <button type="button" disabled={busy} onClick={()=>{referenceEdited.current=true;setReference(String(material.body));setConfirmed(false);invalidate()}}>
          填入原作品文案
        </button>
      )}
      {transcript.text && referenceEdited.current && !job && reference!==transcript.text && (
        <button type="button" disabled={busy} onClick={()=>{referenceEdited.current=false;setReference(transcript.text || '');setConfirmed(false);invalidate()}}>
          填入自动转写结果
        </button>
      )}
      {proofreadNote && (
        <span className="muted" role="status" style={{ fontSize: 12 }}>
          {proofreadNote}
        </span>
      )}
    </div>
    {!isMaterial && <>
      <label className="check-row"><input type="checkbox" disabled={!!job||!reference.trim()} checked={confirmed} onChange={e=>{setConfirmed(e.target.checked);invalidate()}}/>我已核对逐字稿</label>
      <Field label="任务要求"><textarea aria-label="任务要求" disabled={!!job} rows={2} maxLength={2000} value={instructions} onChange={e=>{setInstructions(e.target.value);invalidate()}}/></Field>
    </>}
    {(!isMaterial || isAdmin) && (
      <LeadDemandSelect leads={demands} showSource={!isMaterial} disabled={!!job} value={selectedNeedId} onChange={id=>{setNeedId(id);invalidate()}}/>
    )}
    {selectedLeadObj && (
      <div className="writer-selected-lead-box">
        <div className="writer-selected-lead-head">
          <strong>已结合评论原话（完整展示，不截断）</strong>
          {initialTopicLead && selectedNeedId === initialTopicLead.id && <span className="badge good">评论转选题二次改稿</span>}
        </div>
        <p className="topic-lead-body">{selectedLeadObj.body || selectedLeadObj.title || '未记录原话'}</p>
        {isMaterial && initialTopicLead && selectedNeedId === initialTopicLead.id && (
          <Field label="选题改稿切入点（可微调）">
            <input
              disabled={!!job}
              maxLength={200}
              value={topicTitle}
              onChange={(e) => { setTopicTitle(e.target.value); invalidate(); }}
              placeholder="输入本次结合该评论重点回应的方向"
            />
          </Field>
        )}
      </div>
    )}
    {!isMaterial&&<WorkCommentPicker materialId={material.material_id}
      sourceRestricted={material.reference_restricted} version={c.version} leads={leads} selected={commentIds}
      disabled={!!job} onChange={ids=>{setCommentIds(ids);invalidate()}}/>}
    {chosen?.skill==='writer-self-evolve'&&<details open><summary>真实改稿对照（可选）</summary>{drafts.map(d=><label className="check-row" key={d.id}><input type="checkbox" disabled={!!job} checked={evidenceIds.includes(d.id)} onChange={e=>{setEvidenceIds(e.target.checked?[...evidenceIds,d.id]:evidenceIds.filter(id=>id!==d.id));invalidate()}}/>{d.title}</label>)}<p className="muted">少于3篇独立改稿只生成候选建议，不形成长期语感规律。</p></details>}
    {isMaterial && isAdmin && (
      <WritingStrategyPicker
        skill="viral-rewrite-writer"
        topic={`${topicTitle || ''} ${material.title || ''}`.trim()}
        reference={reference || String(material.body || '')}
        value={strategy}
        disabled={!!job}
        kouboLocked={kouboLocked}
        onChange={(next) => { setStrategy(next); invalidate(); }}
      />
    )}
    {!job && !showDirectionChoice && (
      <div className="modal-actions">
        {isAdmin && (
          <button type="button" disabled={!chosen || (!isMaterial ? false : !reference.trim()) || busy || checkingJob} onClick={()=>submit(false)}>预览上下文</button>
        )}
        <button type="button" className="primary" disabled={!canSubmit || busy || checkingJob} onClick={handlePrimarySubmitClick}>提交写手任务</button>
      </div>
    )}
    {!job && showDirectionChoice && isManual && (
      <div className="writer-direction-panel" ref={directionPanel}>
        <h4>请选择处理方向</h4>
        <div className="writer-direction-cards">
          <div className="writer-direction-card">
            <div>
              <strong>方式一：直接保存为稿件并转入审稿</strong>
              <p>不经过 AI 改写，直接将当前标题和文案保存为待审稿件并跳转到「审稿」页面进行体检与批准。</p>
            </div>
            <Field label="保存文体">
              <select value={directSkill} disabled={savingDirect || busy} onChange={(e) => setDirectSkill(e.target.value)}>
                {DIRECT_DRAFT_SKILLS.map((item) => (
                  <option key={item.id} value={item.id}>{item.label}</option>
                ))}
              </select>
            </Field>
            <button
              type="button"
              className="primary"
              disabled={savingDirect || busy || !(reference.trim() || String(material.body || '').trim())}
              onClick={() => void saveManualAsDirectDraft()}
            >
              {savingDirect ? '正在保存并跳转…' : '直接保存并进入审稿'}
            </button>
          </div>
          <div className="writer-direction-card">
            <div>
              <strong>方式二：继续使用 AI 写手转写 / 改写流程</strong>
              <p>将当前素材与知识库交由 AI 写手在后台重新改写润色，生成新稿后进入「审稿」；关闭窗口后再次打开仍可查看进度。</p>
            </div>
            <button
              type="button"
              disabled={savingDirect || busy || !chosen || !reference.trim()}
              onClick={() => void submit(true)}
            >
              {busy ? '正在提交 AI 写手任务…' : '继续使用 AI 写手改写'}
            </button>
          </div>
        </div>
        <div className="modal-actions">
          <button type="button" disabled={savingDirect || busy} onClick={() => setShowDirectionChoice(false)}>返回修改</button>
        </div>
      </div>
    )}
    {context&&<div className="rewrite-preview"><p>{context.writer_snapshot.name} · 引用知识 {context.sources.length} 条</p><textarea className="context-text" aria-label="素材写手提示包" readOnly value={context.prompt}/><button onClick={()=>saveText('素材写手提示包.txt',context.prompt)}>导出提示包</button></div>}
    {job&&<div className="rewrite-job" ref={jobPanel}>
      <div className="transcript-progress-label" role="status">
        <span>
          <Badge value={job.status}/>{' '}
          <span>{jobDisplay?.stage || STATE[job.status]}</span>
        </span>
        {(generating||completed)&&(
          <strong>{jobDisplay?.percent ?? 0}%</strong>
        )}
      </div>
      {(generating||completed)&&(
        <progress className="writer-progress" aria-label="写手生成进度" aria-valuetext={jobDisplay?.stage || STATE[job.status]}
          max={100} value={jobDisplay?.percent ?? 0}/>
      )}
      {isMaterial && generating
        ? <p className="writer-background-hint"><strong>可以关闭此窗口</strong>，写手任务仍在后台持续运行（不会丢失）；<strong>随时重新打开本窗口即可继续查看实时进度</strong>，完成后也可在「审稿」中查看生成内容。</p>
        : <p>可在工作台查看任务状态。</p>}
      {pollError&&<p className="error-text" role="status">{pollError}</p>}
      {job.error&&<p className="error-text" role="alert">{job.error}</p>}
      {job.raw_output&&<Field label="模型原始结果"><textarea readOnly className="context-text" value={job.raw_output}/></Field>}
      {((isMaterial && failed) || completed) && <div className="modal-actions">
        {isMaterial && failed && <button type="button" onClick={() => {
          if (chosen) setManualWriterId(chosen.id);
          setJob(null);
          setPollError('');
          invalidate();
        }}>返回修改并重试</button>}
        {completed&&<button className="primary" onClick={async()=>{await c.run(async()=>true);onClose();c.go(job.analysis_id?'writers':'drafts',job.draft_id)}}>{job.analysis_id?'查看辅助分析':'查看待审稿'}</button>}
      </div>}
    </div>}
  </Modal>;
}
