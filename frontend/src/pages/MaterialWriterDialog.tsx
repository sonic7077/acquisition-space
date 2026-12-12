import {useEffect,useRef,useState} from 'react';
import {api,post,saveText,type Row} from '../api';
import {type Ctx,useRows,useRowsState} from '../context';
import {Modal,Field,Notice,Badge,STATE} from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import LeadDemandSelect, {effectiveLeads} from './LeadDemandSelect';
import WorkCommentPicker from './WorkCommentPicker';
import './MaterialWriterDialog.css';

export type WriterPreference = {writerId: string};
type FeishuTranscriptResult = {status: string; message?: string};
type TranscriptResult = {
  status?: 'idle' | 'queued' | 'running' | 'completed' | 'failed';
  progress?: number;
  stage?: string;
  text?: string;
  cached?: boolean;
  error?: string;
  feishu?: FeishuTranscriptResult;
};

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
  const isMaterial = sourceKind === 'materials';
  const [manualWriterId,setManualWriterId]=useState<string|null>(null),[reference,setReference]=useState(''),[confirmed,setConfirmed]=useState(false),[instructions,setInstructions]=useState(''),[commentIds,setCommentIds]=useState<string[]>([]),[needId,setNeedId]=useState(initialTopicLead?.id || ''),[topicTitle,setTopicTitle]=useState(initialTopicTitle || ''),[evidenceIds,setEvidenceIds]=useState<string[]>([]),[context,setContext]=useState<Row|null>(null),[busy,setBusy]=useState(false),[job,setJob]=useState<Row|null>(null),[requestId,setRequestId]=useState(()=>crypto.randomUUID()),[pollError,setPollError]=useState('');
  const extract = sourceKind === 'materials' && material.transcript_supported === true;
  const transcriptPath = `/materials/${material.id}/transcript`;
  const [transcript, setTranscript] = useState<TranscriptResult>({});
  const [transcriptPending, setTranscriptPending] = useState(extract);
  const [transcriptError, setTranscriptError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [feishuBusy, setFeishuBusy] = useState(false);
  const [feishuError, setFeishuError] = useState('');
  const referenceEdited = useRef(false);
  const receivedTranscript = useRef(false);
  const jobPanel = useRef<HTMLDivElement>(null);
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
      }
      const running = result.status === 'queued' || result.status === 'running';
      setTranscriptPending(running);
      setTranscriptError(result.status === 'failed' ? result.error || '逐字稿提取失败，请重试或手工补录。' : '');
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
  const { rows: defaults, loading: defaultsLoading } = useRowsState(
    c.can('writers') ? '/default-writers' : '/default-writers/options',
    c.version,
  );
  const { rows: rawPersonal, loading: writersLoading, error: writersError, reload: reloadWriters } = useRowsState(
    c.can('writers') ? '/writers' : '/writers/options',
    c.version,
  );
  const personal=rawPersonal
    .filter(w=>w.status==='active'&&(isMaterial ? w.kind==='content' && !w.is_system : w.kind==='assistant'))
    .sort((a,b)=>Number(Boolean(b.is_default))-Number(Boolean(a.is_default))
      || String(b.updated_at||'').localeCompare(String(a.updated_at||'')));
  const leads=useRows((c.can('materials') || c.can('drafts')) ? '/records/leads' : '',c.version);
  const baseDemands = isMaterial
    ? leads.filter(lead => lead.material_id === material.id && lead.effective_demand === true)
    : effectiveLeads(leads);
  const demands = initialTopicLead && !baseDemands.some(lead => lead.id === initialTopicLead.id)
    ? [initialTopicLead, ...baseDemands]
    : baseDemands;
  const selectedNeedId=demands.some(lead=>lead.id===needId)?needId:'';
  const selectedLeadObj = demands.find(lead => lead.id === selectedNeedId) || null;
  const drafts=useRows(c.can('drafts') ? '/drafts' : '',c.version).filter(d=>d.history?.some((h:Row)=>h.body&&h.body!==d.body));
  const initWriter = defaults.find(w => w.id === 'default:ip-writer-skill-builder');
  const materialDefaults = initWriter ? [initWriter] : [];
  const builtins=defaults.filter(w=>w.kind==='assistant');
  const options=isMaterial ? [...materialDefaults,...personal] : [...personal,...builtins];
  const preferred=personal.find(w=>w.id===preferredWriter?.writerId);
  const chosen=options.find(w=>w.id===manualWriterId)||preferred||(isMaterial ? (initWriter || personal[0]) : (personal[0]||builtins.find(w=>w.id==='default:writer-self-evolve')));
  const aux=!isMaterial && chosen?.kind==='assistant';
  const anyWritersLoading = writersLoading || (isMaterial && defaultsLoading);
  function invalidate(){setContext(null);setRequestId(crypto.randomUUID())}
  const jobId = job?.id;
  const generating = job?.status === 'queued' || job?.status === 'running';
  const completed = job?.status === 'completed';
  const failed = job?.status === 'failed';
  useEffect(() => {
    if (jobId) jobPanel.current?.scrollIntoView({block: 'nearest'});
  }, [jobId]);
  useEffect(() => {
    if (!jobId || !generating) return;
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const latest = c.can('dashboard')
          ? (await api<Row[]>('/jobs', {signal: controller.signal})).find(j => j.id === jobId)
          : await api<Row>(`/jobs/${jobId}`, {signal: controller.signal});
        if (controller.signal.aborted) return;
        if (!latest) throw new Error('任务不可见');
        setJob(latest);
        setPollError('');
        if (latest.status === 'completed' || latest.status === 'failed') return;
      } catch {
        if (controller.signal.aborted) return;
        setPollError('状态获取失败，请在工作台查看任务，勿重复提交。');
      }
      timer = window.setTimeout(poll, 2000);
    }
    timer = window.setTimeout(poll, 2000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [jobId, generating]);
  async function submit(generate: boolean) {
    if (!chosen) return;
    setBusy(true);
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
      };
      const analysis = { source_version: material.version, enhancement_version: chosen.enhancement_version,
        transcript_confirmed: confirmed, comment_ids: commentIds, evidence_ids: evidenceIds, instructions };
      const path = `/${sourceKind}/${material.id}/${isMaterial ? 'writing' : 'analysis'}${generate ? '' : '/context'}`;
      const result = await c.run(() => post(path, isMaterial ? inputs : { ...inputs, ...analysis }),
        generate ? (isMaterial
          ? '写手任务已提交。可以关闭此窗口，约 5 分钟后到「审稿」查看生成内容。'
          : '写手任务已提交，结果另存') : undefined);
      if (result) {
        if (generate) setJob(result);
        else setContext(result);
      }
    } finally {
      setBusy(false);
    }
  }
  const canSubmit = !!chosen && (!isMaterial || !!reference.trim());
  return <Modal title={sourceKind==='drafts'?'稿件辅助分析':'素材调用写手'} onClose={onClose} closeOnBackdrop={false}>
    <p>{material.title}{sourceKind==='materials'&&material.source?.startsWith('https://')&&(
      <> · <a href={material.source} target="_blank" rel="noreferrer">查看原作品</a></>
    )}</p>
    <Field label="选择写手">
      <select aria-label="选择写手" disabled={!!job || (anyWritersLoading && !chosen)} value={chosen?.id||''} onChange={e=>{setManualWriterId(e.target.value);invalidate()}}>
        {!chosen&&<option value="" disabled>{anyWritersLoading ? "正在读取写手…" : isMaterial ? "暂无可用写手" : "正在读取写手…"}</option>}
        {isMaterial && !!materialDefaults.length && <optgroup label="默认写手">{materialDefaults.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</optgroup>}
        {!!personal.length&&<optgroup label={isMaterial ? "已启用的自建写手" : "自建辅助写手"}>{personal.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</optgroup>}
        {!isMaterial && !!builtins.length && <optgroup label="辅助分析写手">{builtins.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</optgroup>}
      </select>
    </Field>
    {anyWritersLoading && !chosen && <CartoonLoading compact text="正在加载可用写手，请稍等…" />}
    {writersError && !chosen && <div className="button-row"><p className="error-text" role="alert">写手列表读取失败：{writersError}</p><button type="button" onClick={reloadWriters}>重新加载写手</button></div>}
    {isMaterial && !anyWritersLoading && !writersError && !chosen && <Notice>先在「规则管理」生成并启用一个老板档案。</Notice>}
    <Notice>{isMaterial ? '生成可供审稿的通用口播稿。写手提供表达风格，所选需求提供改写方向。' : aux?'此能力输出辅助分析报告，不生成可发表稿件；建议须单独审核后才能成为规则。':'此能力生成独立待审稿，并匹配共享库里与文体和任务相关的已核验资料。'}{chosen?.knowledge?` 当前有效知识 ${chosen.knowledge.count} 条。`:''}</Notice>
    {extract && <div className="transcript-status">
      {(transcriptPending || transcript.text) && <>
        <div className="transcript-progress-label">
          <span>{transcript.stage || (transcript.text ? '逐字稿已保存' : '正在读取转写任务')}</span>
          <strong>{transcript.text ? 100 : transcript.progress ?? 0}%</strong>
        </div>
        <progress aria-label="逐字稿提取进度" max={100} value={transcript.text ? 100 : transcript.progress ?? 0}/>
      </>}
      {transcriptPending && !transcript.text && <CartoonLoading compact text={transcript.stage || '正在后台提取逐字稿，请稍等…'} />}
      {transcript.text && <p>视频语音已转写{transcript.cached ? ' · 已复用转写结果' : ''}。可对照原视频修改。</p>}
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
    {isMaterial && !extract && <Notice>此素材不支持语音自动转写（如图文笔记或超长视频）；列表“已同步”仅代表作品基础信息已同步，可手工粘贴或一键填入原作品文案。</Notice>}
    <Field label="对标逐字稿"><textarea aria-label="对标逐字稿" disabled={!!job} rows={4} maxLength={20000} value={reference} onChange={e=>{referenceEdited.current=true;setReference(e.target.value);setConfirmed(false);invalidate()}} placeholder={transcriptPending?'等待自动提取，也可手工粘贴原视频的口播全文。':'可手工粘贴原视频的口播全文。'}/></Field>
    {isMaterial && !extract && !reference.trim() && material.body && !job && <button type="button" disabled={busy} onClick={()=>{referenceEdited.current=true;setReference(String(material.body));setConfirmed(false);invalidate()}}>填入原作品文案</button>}
    {transcript.text && referenceEdited.current && !job && reference!==transcript.text && <button type="button" disabled={busy} onClick={()=>{referenceEdited.current=false;setReference(transcript.text || '');setConfirmed(false);invalidate()}}>填入自动转写结果</button>}
    {!isMaterial && <>
      <label className="check-row"><input type="checkbox" disabled={!!job||!reference.trim()} checked={confirmed} onChange={e=>{setConfirmed(e.target.checked);invalidate()}}/>我已核对逐字稿</label>
      <Field label="任务要求"><textarea aria-label="任务要求" disabled={!!job} rows={2} maxLength={2000} value={instructions} onChange={e=>{setInstructions(e.target.value);invalidate()}}/></Field>
    </>}
    <LeadDemandSelect leads={demands} showSource={!isMaterial} disabled={!!job} value={selectedNeedId} onChange={id=>{setNeedId(id);invalidate()}}/>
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
    {!job&&<div className="modal-actions"><button disabled={!canSubmit||busy} onClick={()=>submit(false)}>预览上下文</button><button className="primary" disabled={!canSubmit||busy} onClick={()=>submit(true)}>提交写手任务</button></div>}
    {context&&<div className="rewrite-preview"><p>{context.writer_snapshot.name} · 引用知识 {context.sources.length} 条</p><textarea className="context-text" aria-label="素材写手提示包" readOnly value={context.prompt}/><button onClick={()=>saveText('素材写手提示包.txt',context.prompt)}>导出提示包</button></div>}
    {job&&<div className="rewrite-job" ref={jobPanel}>
      <div className="transcript-progress-label" role="status">
        <Badge value={job.status}/>
        {(generating||completed)&&(
          <strong>{completed ? 100 : typeof job.progress === 'number' ? Math.max(0, Math.min(100, Math.round(job.progress))) : job.status === 'running' ? 50 : 0}%</strong>
        )}
      </div>
      {(generating||completed)&&(
        <progress className="writer-progress" aria-label="写手生成进度" aria-valuetext={STATE[job.status]}
          max={100} value={completed?100:undefined}/>
      )}
      {isMaterial && generating
        ? <p className="writer-background-hint"><strong>可以关闭此窗口</strong>，任务会在后台继续。<strong>约 5 分钟后到「审稿」查看生成内容</strong>。</p>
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
