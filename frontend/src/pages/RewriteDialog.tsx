import { useEffect, useRef, useState } from 'react';
import { api, post, saveText, type Row } from '../api';
import { Field, Modal, Notice, Badge, STATE } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import { type Ctx, useRows } from '../context';
import LeadDemandSelect, { effectiveLeads } from './LeadDemandSelect';
import WorkCommentPicker from './WorkCommentPicker';
import WritingStrategyPicker, { emptyWritingStrategy, type WritingStrategyValue } from '../components/WritingStrategyPicker';
import './MaterialWriterDialog.css';
import './RewriteDialog.css';

const TYPES: Record<string, string> = {
  'viral-rewrite-writer': '复刻口播',
  'original-video-writer': '原创口播',
  'gzh-writer': '公众号长文',
  'tietu-writer': '图文贴',
  'moments-writer': '朋友圈',
};

type StepState = 'pending' | 'active' | 'done' | 'failed';
type RewriteProgressDisplay = {
  percent: number;
  stage: string;
  elapsedText: string;
  steps: Array<{ label: string; state: StepState }>;
};

function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
}

function computeRewriteProgress(job: Row, nowMs: number, fallbackSkill: string): RewriteProgressDisplay {
  const status = String(job.status || 'queued');
  const effectiveSkill = String(job.skill || fallbackSkill || '');
  const skillLabel = TYPES[effectiveSkill] || '目标文体';
  const hasWebImages = effectiveSkill === 'tietu-writer' || effectiveSkill === 'moments-writer';
  const stepLabels = [
    '排队校验',
    '装载知识与风格',
    'AI 撰写改编稿',
    hasWebImages ? '解析与配图匹配' : '结构校验与保存',
  ];

  const baseProgress = Math.max(0, Math.min(100, Math.round(Number(job.progress ?? 0))));
  const rawStart = job.started_at || job.queued_at || job.created_at || job.client_started_at;
  const startedMs = rawStart ? Date.parse(String(rawStart)) : NaN;
  const elapsedSec = Number.isFinite(startedMs) ? Math.max(0, (nowMs - startedMs) / 1000) : 0;
  const elapsedText = Number.isFinite(startedMs) ? `已用时 ${formatElapsed(elapsedSec)}` : '';

  if (status === 'completed') {
    return {
      percent: 100,
      stage: job.stage && job.stage !== '已完成' ? String(job.stage) : '改编完成，已生成待审候选稿',
      elapsedText: '',
      steps: stepLabels.map((label) => ({ label, state: 'done' })),
    };
  }

  if (status === 'failed') {
    const failedPct = Math.max(12, baseProgress || 35);
    const failIdx = failedPct < 20 ? 0 : failedPct < 35 ? 1 : failedPct < 82 ? 2 : 3;
    return {
      percent: failedPct,
      stage: String(job.stage || '改编生成失败'),
      elapsedText: '',
      steps: stepLabels.map((label, idx) => ({
        label,
        state: idx < failIdx ? 'done' : idx === failIdx ? 'failed' : 'pending',
      })),
    };
  }

  if (status === 'queued') {
    const queuedPct = Math.min(14, Math.max(6, baseProgress || 6) + Math.min(6, Math.floor(elapsedSec / 2)));
    return {
      percent: queuedPct,
      stage: String(job.stage || '改编任务已排队，等待后台执行'),
      elapsedText,
      steps: stepLabels.map((label, idx) => ({
        label,
        state: idx === 0 ? 'active' : 'pending',
      })),
    };
  }

  // Running: combine real backend milestones with smooth elapsed estimation
  let percent = baseProgress || 20;
  let stage = String(job.stage || '正在组织上下文并调用模型');
  if (baseProgress >= 82) {
    percent = Math.min(96, baseProgress);
  } else if (baseProgress >= 55) {
    percent = Math.min(80, Math.max(baseProgress, Math.round(58 + Math.min(20, elapsedSec * 0.6))));
  } else {
    const smooth = elapsedSec <= 40
      ? 20 + (elapsedSec / 40) * 60
      : 80 + Math.min(12, ((elapsedSec - 40) / 45) * 12);
    percent = Math.min(92, Math.max(baseProgress || 20, Math.round(smooth)));
    if (elapsedSec < 4) {
      stage = `正在装载原稿、知识库与风格策略（${skillLabel}）`;
    } else if (elapsedSec < 18) {
      stage = `正在调用 AI 模型按「${skillLabel}」撰写改编稿`;
    } else if (elapsedSec < 42) {
      stage = '正在润色表达、检查去 AI 味与专业合规边界';
    } else {
      stage = '篇幅与知识引用较丰富，AI 模型正在收尾生成…';
    }
  }

  const activeIdx = percent < 32 ? 1 : percent < 82 ? 2 : 3;
  return {
    percent,
    stage,
    elapsedText,
    steps: stepLabels.map((label, idx) => ({
      label,
      state: idx < activeIdx ? 'done' : idx === activeIdx ? 'active' : 'pending',
    })),
  };
}

export default function RewriteDialog({
  c,
  draft,
  onClose,
  onCandidate,
}: {
  c: Ctx;
  draft: Row;
  onClose: () => void;
  onCandidate: (id: string) => void;
}) {
  const generic = draft.is_generic_draft;
  const personal = useRows(c.can('writers') ? '/writers' : '/writers/options', c.version)
    .filter((w) => w.status === 'active' && w.kind !== 'assistant');
  const defaults = useRows(c.can('writers') ? '/default-writers' : '/default-writers/options', c.version)
    .filter((w) => w.kind === 'content');
  const writers = [...personal, ...defaults];
  const leads = useRows((c.can('materials') || c.can('drafts')) ? '/records/leads' : '', c.version);
  const demands = effectiveLeads(leads);
  const snapshot = draft.demand_snapshot;
  const previous = !generic && draft.need_id ? {
    id: draft.need_id,
    label: snapshot?.evidence_restricted
      ? '已关联需求 · 来源受限'
      : snapshot?.source_kind === 'leads'
        ? '已关联线索 · 待核验'
        : ['历史关联需求', snapshot?.title].filter(Boolean).join(' · '),
  } : undefined;

  const [needId, setNeedId] = useState(generic ? '' : draft.need_id || '');
  const selectedNeedId = needId === previous?.id || demands.some((lead) => lead.id === needId) ? needId : '';
  const initialSkill = snapshot?.source_kind === 'leads' && !draft.reference?.trim()
    ? 'original-video-writer'
    : 'viral-rewrite-writer';

  const [writerId, setWriterId] = useState('');
  const [personalSkill, setPersonalSkill] = useState(initialSkill);
  const [reference, setReference] = useState(draft.reference || '');
  const [confirmed, setConfirmed] = useState(() => initialSkill === 'viral-rewrite-writer');
  const [instructions, setInstructions] = useState('');
  const [commentIds, setCommentIds] = useState<string[]>([]);
  const [strategy, setStrategy] = useState<WritingStrategyValue>(() => emptyWritingStrategy(initialSkill));
  const [context, setContext] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const [requestId, setRequestId] = useState(() => crypto.randomUUID());
  const [job, setJob] = useState<Row | null>(null);
  const [recentJob, setRecentJob] = useState<Row | null>(null);
  const [checkingJob, setCheckingJob] = useState(false);
  const [pollError, setPollError] = useState('');
  const [proofreading, setProofreading] = useState(false);
  const [proofreadNote, setProofreadNote] = useState('');
  const [nowMs, setNowMs] = useState(() => Date.now());
  const jobPanel = useRef<HTMLDivElement>(null);

  const chosen = writers.find((w) => w.id === writerId);
  const skill = chosen?.is_system ? chosen.skill : personalSkill;
  const fallbackId = (personal.find((w) => w.is_default) || personal[0] || defaults.find((w) => w.skill === initialSkill) || defaults[0])?.id;
  const kouboLocked = Boolean(c.me.career?.chosen && Number(c.me.career?.level || 0) < 2);

  useEffect(() => {
    if (skill === 'viral-rewrite-writer') {
      setConfirmed(true);
    }
  }, [skill]);

  useEffect(() => {
    if (!writerId && fallbackId) setWriterId(fallbackId);
  }, [writerId, fallbackId]);

  // Restore any ongoing rewrite job when reopening the dialog
  useEffect(() => {
    const controller = new AbortController();
    setCheckingJob(true);
    api<{ active_job?: Row | null; recent_job?: Row | null }>(`/drafts/${draft.id}/rewrite/latest-job`, {
      signal: controller.signal,
      cache: 'no-store',
    })
      .then((res) => {
        if (controller.signal.aborted || !res) return;
        if (res.active_job) {
          setJob(res.active_job);
          setRecentJob(null);
        } else if (res.recent_job) {
          setRecentJob(res.recent_job);
        }
      })
      .catch(() => {
        // ignore lookup failures (e.g. offline/mocked tests)
      })
      .finally(() => {
        if (!controller.signal.aborted) setCheckingJob(false);
      });
    return () => controller.abort();
  }, [draft.id]);

  function invalidate() {
    setContext(null);
    setRequestId(crypto.randomUUID());
  }

  const jobId = job?.id;
  const generating = !!job && !['completed', 'failed'].includes(job.status);
  const completed = job?.status === 'completed';
  const failed = job?.status === 'failed';

  useEffect(() => {
    if (jobId) jobPanel.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }, [jobId]);

  useEffect(() => {
    if (!generating) return;
    const tick = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(tick);
  }, [generating]);

  useEffect(() => {
    if (!jobId || !generating) return;
    const controller = new AbortController();
    let timer: number | undefined;
    async function poll() {
      try {
        const latest = await api<Row>(`/jobs/${jobId}`, { signal: controller.signal, cache: 'no-store' });
        if (controller.signal.aborted) return;
        if (!latest) throw new Error('任务不可见');
        setJob((prev) => ({ ...(prev || {}), ...latest }));
        setPollError('');
        if (latest.status === 'completed' || latest.status === 'failed') return;
      } catch {
        if (controller.signal.aborted) return;
        setPollError('进度查询暂时波动，后台任务仍在运行，稍后将自动重试。');
      }
      timer = window.setTimeout(poll, 1500);
    }
    timer = window.setTimeout(poll, 1000);
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [jobId, generating]);

  const valid = !!chosen && (skill !== 'viral-rewrite-writer' || (!!reference.trim() && confirmed));

  async function runTranscriptProofread() {
    const currentText = reference.trim();
    if (!currentText || proofreading) return;
    setProofreading(true);
    setProofreadNote('正在通过 AI 模型校验纠正原始口播错别字…');
    try {
      const res = await c.run(() =>
        post('/transcripts/proofread', {
          text: currentText,
          title: String(draft.title || ''),
        }),
      );
      if (res?.text) {
        setReference(String(res.text));
        invalidate();
        const msg = res.changed ? '✓ AI 已修正口播同音错别字与标点，请核对' : '✓ AI 校验完成，未发现明显口播错别字';
        setProofreadNote(msg);
        c.notify(msg);
      } else {
        setProofreadNote('');
      }
    } finally {
      setProofreading(false);
    }
  }

  async function submit(generate: boolean) {
    if (!chosen) return;
    setBusy(true);
    try {
      const r = await c.run(
        () => post(`/drafts/${draft.id}/rewrite${generate ? '' : '/context'}`, {
          writer_id: chosen.id,
          writer_version: chosen.version,
          version: draft.version,
          skill,
          reference,
          transcript_confirmed: confirmed,
          comment_ids: commentIds,
          need_id: selectedNeedId || null,
          instructions,
          request_id: requestId,
          koubo_route: kouboLocked ? 'auto' : (strategy.koubo_route || null),
          world_name: kouboLocked ? '' : strategy.world_name.trim(),
          primary_style: strategy.primary_style || null,
          secondary_style: strategy.secondary_style || null,
        }),
        generate ? '改编任务已提交，原稿保留，正在后台生成中' : undefined,
      );
      if (r) {
        if (generate) {
          setRecentJob(null);
          setPollError('');
          setNowMs(Date.now());
          setJob({
            ...r,
            skill: r.skill || skill,
            client_started_at: new Date().toISOString(),
          });
        } else {
          setContext(r);
        }
      }
    } finally {
      setBusy(false);
    }
  }

  const jobDisplay = job ? computeRewriteProgress(job, nowMs, skill) : null;

  return (
    <Modal title="适配改写" onClose={onClose}>
      <p className="muted">{draft.title}。使用所选写手，结果另存为待审候选稿。</p>
      {checkingJob && !job && <CartoonLoading compact text="正在检查该稿件是否有进行中的改编任务…" />}
      {!job && recentJob && (
        <div className={`writer-recent-banner${recentJob.status === 'failed' ? ' is-failed' : ''}`}>
          <span>
            {recentJob.status === 'completed'
              ? '最近一次适配改写已完成，已自动生成待审候选稿。'
              : `最近一次适配改写未完成：${recentJob.error || '请调整后重试'}`}
          </span>
          {recentJob.status === 'completed' && recentJob.draft_id && (
            <button
              type="button"
              className="primary"
              onClick={async () => {
                await c.run(async () => true);
                onCandidate(recentJob.draft_id);
              }}
            >
              查看改编候选稿
            </button>
          )}
        </div>
      )}
      <div className="form-grid">
        <Field label="专属写手">
          <select
            aria-label="专属写手"
            disabled={!!job}
            value={writerId}
            onChange={(e) => { setWriterId(e.target.value); invalidate(); }}
          >
            <option value="">请选择可用写手</option>
            {writers.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </Field>
        <Field label="改编文体">
          <select
            aria-label="改编文体"
            disabled={!!job || !chosen || chosen.is_system}
            value={skill}
            onChange={(e) => { setPersonalSkill(e.target.value); invalidate(); }}
          >
            {Object.entries(TYPES).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
          </select>
        </Field>
      </div>
      {!writers.length && <Notice>默认写手正在加载。老板档案可在「规则管理」完善内容并生成老板说明书。</Notice>}
      <Field label="原始口播文案（对标逐字稿）">
        <textarea
          aria-label="对标逐字稿"
          rows={5}
          maxLength={20000}
          disabled={!!job}
          value={reference}
          onChange={(e) => { setReference(e.target.value); setProofreadNote(''); if (skill !== 'viral-rewrite-writer') setConfirmed(false); invalidate(); }}
          placeholder="粘贴或核对原始口播全文；视频标题、描述不能代替逐字稿。"
        />
      </Field>
      {!job && reference.trim().length >= 8 && (
        <div className="button-row" style={{ alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <button
            type="button"
            disabled={busy || proofreading}
            onClick={() => void runTranscriptProofread()}
          >
            {proofreading ? 'AI 校验纠错中…' : 'AI 校验纠错'}
          </button>
          {proofreadNote && (
            <span className="muted" role="status" style={{ fontSize: 12 }}>
              {proofreadNote}
            </span>
          )}
        </div>
      )}
      <label className="check-row">
        <input
          aria-label="我确认这是已核对的逐字稿"
          type="checkbox"
          disabled={!!job}
          checked={confirmed}
          onChange={(e) => { setConfirmed(e.target.checked); invalidate(); }}
        />
        我确认这是已核对的逐字稿（复刻口播必选）
      </label>
      <Field label="改编要求">
        <textarea
          aria-label="改编要求"
          rows={2}
          maxLength={2000}
          disabled={!!job}
          value={instructions}
          onChange={(e) => { setInstructions(e.target.value); invalidate(); }}
          placeholder="例如：开头用真实场景，重点回答预算问题。"
        />
      </Field>
      <WritingStrategyPicker
        skill={skill}
        topic={`${draft.title || ''} ${instructions}`.trim()}
        reference={reference || String(draft.body || '')}
        value={strategy}
        disabled={!!job}
        kouboLocked={kouboLocked}
        onChange={(next) => { setStrategy(next); invalidate(); }}
      />
      <LeadDemandSelect
        leads={demands}
        previous={previous}
        disabled={!!job}
        value={selectedNeedId}
        onChange={(id) => { setNeedId(id); invalidate(); }}
      />
      <WorkCommentPicker
        materialId={draft.material_id}
        sourceRestricted={draft.reference_restricted}
        version={c.version}
        leads={leads}
        selected={commentIds}
        disabled={!!job}
        initiallyOpen
        onChange={(ids) => { setCommentIds(ids); invalidate(); }}
      />
      <Notice>改编使用所选写手版本、评论和共享库里相关的已核验资料。审稿时请核查事实并批准候选稿。</Notice>
      {!job && (
        <div className="modal-actions">
          <button disabled={!valid || busy} onClick={() => submit(false)}>预览改编上下文</button>
          <button className="primary" disabled={!valid || busy} onClick={() => submit(true)}>
            {busy ? '正在提交改编…' : '提交AI改编'}
          </button>
        </div>
      )}
      {context && (
        <div className="rewrite-preview">
          <p>
            {context.writer_snapshot.name} · 知识 {context.sources.length} 条 · 所选评论 {context.comments.length} 条 · 需求 {context.demand_snapshot?.title || '未关联'}
            {skill !== 'viral-rewrite-writer' && context.word_limit ? ` · 正文上限 ${context.word_limit} 字` : ''}
          </p>
          <textarea className="context-text" aria-label="改编提示包" readOnly value={context.prompt} />
          <button onClick={() => saveText('改编提示包.txt', context.prompt)}>导出提示包</button>
        </div>
      )}
      {job && jobDisplay && (
        <div className="rewrite-job" ref={jobPanel}>
          <div className="rewrite-job-head" role="status">
            <span className="rewrite-job-stage">
              <Badge value={job.status} />
              <span>{jobDisplay.stage || STATE[job.status]}</span>
            </span>
            <span className="rewrite-job-metrics">
              {jobDisplay.elapsedText && <span className="rewrite-job-elapsed">{jobDisplay.elapsedText}</span>}
              <strong
                className={`rewrite-job-percent${completed ? ' is-completed' : failed ? ' is-failed' : ''}`}
              >
                {jobDisplay.percent}%
              </strong>
            </span>
          </div>
          <div
            className={`rewrite-progress-track${completed ? ' is-completed' : failed ? ' is-failed' : ''}`}
            role="progressbar"
            aria-label="适配改写进度"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={jobDisplay.percent}
            aria-valuetext={`${jobDisplay.percent}% ${jobDisplay.stage}`}
          >
            <div
              className={`rewrite-progress-fill${generating ? ' is-running' : completed ? ' is-completed' : ' is-failed'}`}
              style={{ width: `${jobDisplay.percent}%` }}
            />
          </div>
          <div className="rewrite-progress-steps" aria-label="适配改写阶段">
            {jobDisplay.steps.map((step, idx) => (
              <div key={step.label} className={`rewrite-step is-${step.state}`}>
                <span className="rewrite-step-dot" aria-hidden="true">
                  {step.state === 'done' ? '✓' : step.state === 'failed' ? '!' : idx + 1}
                </span>
                <span className="rewrite-step-label">{step.label}</span>
              </div>
            ))}
          </div>
          {generating ? (
            <p className="writer-background-hint">
              <strong>可以关闭此窗口</strong>，适配改写仍在后台持续执行（原稿保留）；
              <strong>重新打开「适配改写」即可继续查看实时进度</strong>，完成后也可在「审稿」或「工作台」查看候选稿。
            </p>
          ) : completed ? (
            <p className="muted" style={{ marginTop: 10 }}>
              原稿已完整保留，点击下方按钮立即打开新生成的待审候选稿。
            </p>
          ) : null}
          {pollError && <p className="error-text" role="status">{pollError}</p>}
          {job.error && <p className="error-text" role="alert">{job.error}</p>}
          {job.raw_output && (
            <Field label="模型原始结果（需人工整理）">
              <textarea className="context-text" readOnly value={job.raw_output} />
              <button onClick={() => saveText('改编原始结果.txt', job.raw_output)}>下载原始结果</button>
            </Field>
          )}
          {(failed || (completed && job.draft_id)) && (
            <div className="modal-actions">
              {failed && (
                <button
                  type="button"
                  onClick={() => {
                    setJob(null);
                    setPollError('');
                    invalidate();
                  }}
                >
                  返回修改并重试
                </button>
              )}
              {completed && job.draft_id && (
                <button
                  className="primary"
                  onClick={async () => {
                    await c.run(async () => true);
                    onCandidate(job.draft_id);
                  }}
                >
                  查看改编候选稿
                </button>
              )}
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
