import { useEffect, useMemo, useRef, useState } from 'react';
import { CheckCircle2, ExternalLink, FileText, Loader2, MessageSquareText, RefreshCw, Search, Upload } from 'lucide-react';
import { api, patch, post, type Row } from '../api';
import { Badge, Card, Empty, Field, Modal, Notice, fmt, getError } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import ImageLightbox, { type LightboxImage } from '../components/ImageLightbox';
import { Pagination, usePagination } from '../components/Pagination';
import { type Ctx, useRows, useRowsState } from '../context';
import MaterialLeadsModal from './MaterialLeadsModal';
import MaterialSourceModal from './MaterialSourceModal';
import MaterialWriterDialog, { type WriterPreference } from './MaterialWriterDialog';
import {
  authorMissingFollowers,
  canOpenMaterialReport,
  canRefreshAuthorProfile,
  collectedTime,
  compareViral,
  count,
  describePublishedAge,
  describeViral,
  draftTimestamp,
  formatDuration,
  getMaterialImageCount,
  isManualMaterial,
  manualAuthorDisplay,
  openMaterialImageLightbox,
  platformBadgeClass,
  resolveDraftMaterialId,
  resolveMaterialCoverSrc,
  scrollMaterialRowIntoView,
  shouldPreviewSourceInModal,
  sourcePlatform,
  transcriptLabel,
  transcriptSynced,
  transcriptSyncTime,
} from './materialHelpers';

type InlineWriterTask = {
  phase: 'starting' | 'transcribing' | 'submitting' | 'writing' | 'completed' | 'failed';
  percent: number;
  stage: string;
  jobId?: string;
  draftId?: string;
  error?: string;
  startedAt?: number;
};

type TranscriptApiResult = {
  status?: 'idle' | 'queued' | 'running' | 'completed' | 'failed';
  progress?: number;
  stage?: string;
  text?: string;
  has_text?: boolean;
  error?: string;
};

const AUTO_WRITE_CHAIN_KEY = 'pending_auto_write_after_transcript_v1';

function readAutoWriteChain(): Record<string, number> {
  try {
    const raw = window.sessionStorage.getItem(AUTO_WRITE_CHAIN_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    if (!parsed || typeof parsed !== 'object') return {};
    const now = Date.now();
    const out: Record<string, number> = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (typeof v === 'number' && now - v < 30 * 60 * 1000) out[k] = v;
    }
    return out;
  } catch {
    return {};
  }
}

function markAutoWriteChain(matId: string, active: boolean) {
  try {
    const cur = readAutoWriteChain();
    if (active) cur[matId] = Date.now();
    else delete cur[matId];
    window.sessionStorage.setItem(AUTO_WRITE_CHAIN_KEY, JSON.stringify(cur));
  } catch {
    // ignore storage errors
  }
}

function estimateJobProgress(job: Row, startedFallbackMs: number): { percent: number; stage: string } {
  const base = Math.max(0, Math.min(100, Math.round(Number(job.progress ?? 0))));
  if (job.status === 'completed') return { percent: 100, stage: job.stage || '对标通用文案已生成' };
  if (job.status === 'failed') return { percent: base, stage: job.stage || '生成失败' };
  if (job.status === 'queued') return { percent: Math.max(8, base || 8), stage: job.stage || '步骤 2/2 · 对标通用文案排队中' };
  const startedMs = job.started_at ? Date.parse(job.started_at) : startedFallbackMs;
  const elapsedSec = Number.isFinite(startedMs) ? Math.max(0, (Date.now() - startedMs) / 1000) : 0;
  const estimated = base >= 85 ? base : Math.min(92, Math.max(base || 22, Math.round(22 + (elapsedSec / 45) * 66)));
  const rawStage = String(job.stage || '').trim();
  const stage = rawStage
    ? (rawStage.startsWith('步骤') ? rawStage : `步骤 2/2 · ${rawStage}`)
    : '步骤 2/2 · 正在生成对标通用文案';
  return { percent: estimated, stage };
}

export default function PendingMaterials(
  c: Ctx & {
    preferredWriter?: WriterPreference | null;
    initialMaterialId?: string;
    onConsumeInitialMaterial?: () => void;
    onSearchFromTopic?: (keywords: string, autoRun: boolean) => void;
  },
) {
  const [pulse, setPulse] = useState(0);
  const [q, setQ] = useState('');
  const [source, setSource] = useState('all');
  const [sort, setSort] = useState('collected');
  const [genQ, setGenQ] = useState('');
  const [genSource, setGenSource] = useState('all');
  const [genSort, setGenSort] = useState('latest_draft');
  const [expandedDraftMatIds, setExpandedDraftMatIds] = useState<Record<string, boolean>>({});
  const [zoomCover, setZoomCover] = useState<LightboxImage | null>(null);
  const [sourcePreviewMat, setSourcePreviewMat] = useState<Row | null>(null);
  const [writing, setWriting] = useState<{ material: Row; topicLead?: Row | null; topicTitle?: string } | null>(null);
  const [leadsMaterial, setLeadsMaterial] = useState<Row | null>(null);
  const [rowActionBusy, setRowActionBusy] = useState<{ id: string; action: string; label: string } | null>(null);
  const [pendingJumpId, setPendingJumpId] = useState<string | null>(c.initialMaterialId || null);
  const [highlightedRow, setHighlightedRow] = useState<{ id: string; section: 'pending' | 'generated' } | null>(null);
  const [inlineTasks, setInlineTasks] = useState<Record<string, InlineWriterTask>>({});
  const [manualModalMat, setManualModalMat] = useState<Row | null>(null);
  const [manualTab, setManualTab] = useState<'paste' | 'upload'>('paste');
  const [manualText, setManualText] = useState('');
  const [manualFile, setManualFile] = useState<File | null>(null);
  const [manualBusy, setManualBusy] = useState(false);
  const [manualError, setManualError] = useState('');
  const [localExtractStatus, setLocalExtractStatus] = useState('');
  const mountedRef = useRef(true);
  const timersRef = useRef<Map<string, number>>(new Map());
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  const pollingJobIdsRef = useRef<Map<string, string>>(new Map());

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      for (const timer of timersRef.current.values()) {
        window.clearTimeout(timer);
      }
      timersRef.current.clear();
      for (const ctrl of controllersRef.current.values()) {
        ctrl.abort();
      }
      controllersRef.current.clear();
      pollingJobIdsRef.current.clear();
    };
  }, []);

  useEffect(() => {
    if (c.initialMaterialId) {
      setPendingJumpId(c.initialMaterialId);
    }
  }, [c.initialMaterialId]);

  useEffect(() => {
    if (!highlightedRow) return;
    const timer = window.setTimeout(() => setHighlightedRow(null), 6500);
    return () => window.clearTimeout(timer);
  }, [highlightedRow]);

  async function runRowAction(id: string, action: string, label: string, fn: () => Promise<any>, successMsg: string) {
    if (rowActionBusy) return;
    setRowActionBusy({ id, action, label });
    try {
      await c.run(fn, successMsg);
      setPulse((v) => v + 1);
    } finally {
      setRowActionBusy(null);
    }
  }

  const version = c.version + pulse;
  const { rows: materials, loading: materialsLoading, error: materialsError, reload: reloadMaterials } = useRowsState('/records/materials', version);
  const authors = useRows(c.can('authors') ? '/records/authors' : '', version);
  const drafts = useRows(c.can('drafts') ? '/drafts' : '', version);
  const defaultWriterOptions = useRows(c.can('writers') ? '/default-writers' : '/default-writers/options', c.version);

  const initWriter = useMemo(
    () => defaultWriterOptions.find((w) => w.id === 'default:ip-writer-skill-builder') || { id: 'default:ip-writer-skill-builder', version: 1 },
    [defaultWriterOptions],
  );

  function clearInlineWatch(matId: string) {
    const existingTimer = timersRef.current.get(matId);
    if (existingTimer != null) {
      window.clearTimeout(existingTimer);
      timersRef.current.delete(matId);
    }
    const existingCtrl = controllersRef.current.get(matId);
    if (existingCtrl) {
      existingCtrl.abort();
      controllersRef.current.delete(matId);
    }
    pollingJobIdsRef.current.delete(matId);
  }

  function setInlineTask(matId: string, next: InlineWriterTask) {
    if (!mountedRef.current) return;
    setInlineTasks((prev) => ({ ...prev, [matId]: next }));
  }

  function pollInlineWriterJob(matId: string, jobId: string, startedFallbackMs: number) {
    clearInlineWatch(matId);
    pollingJobIdsRef.current.set(matId, jobId);
    const ctrl = new AbortController();
    controllersRef.current.set(matId, ctrl);
    let pollFailures = 0;

    const tick = async () => {
      if (!mountedRef.current || ctrl.signal.aborted) return;
      try {
        const latest = await api<Row>(`/jobs/${jobId}`, { signal: ctrl.signal, cache: 'no-store' });
        if (!mountedRef.current || ctrl.signal.aborted) return;
        pollFailures = 0;
        const disp = estimateJobProgress(latest, startedFallbackMs);
        if (latest.status === 'completed') {
          clearInlineWatch(matId);
          setInlineTask(matId, {
            phase: 'completed',
            percent: 100,
            stage: '文案已生成',
            jobId,
            draftId: latest.draft_id ? String(latest.draft_id) : undefined,
          });
          c.notify('写手已生成新文案，可前往「审稿」或下方「已生成文案素材」查看');
          setPulse((v) => v + 1);
          c.refresh?.();
          return;
        }
        if (latest.status === 'failed') {
          clearInlineWatch(matId);
          const errText = String(latest.error || '写手生成失败，请重试');
          setInlineTask(matId, {
            phase: 'failed',
            percent: disp.percent,
            stage: '写手生成失败',
            jobId,
            error: errText,
          });
          c.notify(errText);
          setPulse((v) => v + 1);
          return;
        }
        setInlineTask(matId, {
          phase: 'writing',
          percent: disp.percent,
          stage: disp.stage,
          jobId,
          startedAt: startedFallbackMs,
        });
      } catch {
        if (!mountedRef.current || ctrl.signal.aborted) return;
        pollFailures += 1;
        if (pollFailures >= 5) {
          clearInlineWatch(matId);
          setInlineTask(matId, {
            phase: 'failed',
            percent: 0,
            stage: '状态读取失败',
            jobId,
            error: '任务仍在后台运行，请稍后刷新查看审稿列表',
          });
          return;
        }
      }
      const timer = window.setTimeout(() => void tick(), 2000);
      timersRef.current.set(matId, timer);
    };

    const timer = window.setTimeout(() => void tick(), 1200);
    timersRef.current.set(matId, timer);
  }

  async function submitInlineWriterJob(r: Row, referenceText: string, allowEmptyForImageOcr = false) {
    const matId = String(r.id);
    const refBody = referenceText.trim() || String(r.body || '').trim();
    if (!refBody && !allowEmptyForImageOcr) {
      setInlineTasks((prev) => {
        const next = { ...prev };
        delete next[matId];
        return next;
      });
      setWriting({ material: r });
      return;
    }
    setInlineTask(matId, {
      phase: 'submitting',
      percent: 12,
      stage: allowEmptyForImageOcr
        ? '步骤 1/2 · 正在识别配图文案并提交对标通用文案生成…'
        : '步骤 2/2 · 逐字稿就绪，正在提交对标通用文案生成…',
    });
    markAutoWriteChain(matId, false);
    try {
      const created = await post(`/materials/${matId}/writing`, {
        writer_id: String(initWriter.id || 'default:ip-writer-skill-builder'),
        writer_version: Number(initWriter.version || 1),
        reference: allowEmptyForImageOcr ? '' : refBody,
        need_id: null,
        allow_any_lead: false,
        topic_title: '',
        request_id: crypto.randomUUID(),
        koubo_route: 'auto',
        world_name: '',
        primary_style: null,
        secondary_style: null,
      });
      if (!mountedRef.current) return;
      const jobId = String(created?.id || '');
      if (!jobId) {
        throw new Error('写手任务提交未返回任务编号');
      }
      const startedAt = Date.now();
      setInlineTask(matId, {
        phase: 'writing',
        percent: 18,
        stage: allowEmptyForImageOcr
          ? '步骤 1/2 · 正在识别多图笔记并生成对标通用文案…'
          : '步骤 2/2 · 正在生成对标通用文案…',
        jobId,
        startedAt,
      });
      pollInlineWriterJob(matId, jobId, startedAt);
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = getError(err);
      setInlineTask(matId, {
        phase: 'failed',
        percent: 0,
        stage: '提交写手任务失败',
        error: msg,
      });
      c.notify(msg);
    }
  }

  async function startInlineWriter(r: Row) {
    const matId = String(r.id);
    const currentTask = inlineTasks[matId];
    if (currentTask && ['starting', 'transcribing', 'submitting', 'writing'].includes(currentTask.phase)) {
      return;
    }

    const needsTranscript = r.transcript_supported === true;
    const isImageNote =
      !needsTranscript &&
      String(r.content_type || '').toLowerCase() !== 'video' &&
      (String(r.platform || '').includes('小红书') ||
        String(r.source || '').toLowerCase().includes('xiaohongshu') ||
        (Array.isArray(r.images) && r.images.length > 0));
    const hasBody = Boolean(String(r.body || '').trim());
    if (!needsTranscript && !hasBody && !isImageNote && r.transcript_status !== 'completed') {
      // No auto-transcript and no body text yet: open dialog so user can paste text
      setWriting({ material: r });
      return;
    }

    clearInlineWatch(matId);
    const ctrl = new AbortController();
    controllersRef.current.set(matId, ctrl);
    setInlineTask(matId, {
      phase: 'starting',
      percent: 5,
      stage: needsTranscript ? '步骤 1/2 · 正在检查逐字稿状态…' : '正在检查任务状态…',
    });

    try {
      // 1. Attach to any active writer job already running for this material
      try {
        const latestRes = await api<{ active_job?: Row | null }>(`/materials/${matId}/writing/latest-job`, {
          signal: ctrl.signal,
          cache: 'no-store',
        });
        if (!mountedRef.current || ctrl.signal.aborted) return;
        if (latestRes?.active_job?.id) {
          const activeJob = latestRes.active_job;
          const startedAt = activeJob.started_at ? Date.parse(activeJob.started_at) : Date.now();
          const disp = estimateJobProgress(activeJob, startedAt);
          setInlineTask(matId, {
            phase: 'writing',
            percent: disp.percent,
            stage: disp.stage,
            jobId: String(activeJob.id),
            startedAt,
          });
          pollInlineWriterJob(matId, String(activeJob.id), startedAt);
          return;
        }
      } catch {
        // continue even if latest-job check fails
      }

      // 2. Step 1/2: extract transcript on-demand for video materials (including retry after prior failure)
      if (needsTranscript || r.transcript_status === 'completed') {
        let tr = await api<TranscriptApiResult>(`/materials/${matId}/transcript`, {
          signal: ctrl.signal,
          cache: 'no-store',
        });
        if (!mountedRef.current || ctrl.signal.aborted) return;

        if (tr.status === 'completed' && (tr.text || tr.has_text)) {
          await submitInlineWriterJob(r, String(tr.text || ''));
          return;
        }

        if (tr.status === 'idle' || tr.status === 'failed') {
          markAutoWriteChain(matId, true);
          tr = await api<TranscriptApiResult>(`/materials/${matId}/transcript?background=true`, {
            method: 'POST',
            body: '{}',
            signal: ctrl.signal,
          });
          if (!mountedRef.current || ctrl.signal.aborted) return;
        } else {
          markAutoWriteChain(matId, true);
        }

        if (tr.status === 'completed' && (tr.text || tr.has_text)) {
          markAutoWriteChain(matId, false);
          await submitInlineWriterJob(r, String(tr.text || ''));
          return;
        }

        setInlineTask(matId, {
          phase: 'transcribing',
          percent: Math.max(5, Number(tr.progress ?? 5)),
          stage: `步骤 1/2 · ${tr.stage || '正在提取逐字稿…'}`,
        });

        let trFailures = 0;
        const pollTranscript = async () => {
          if (!mountedRef.current || ctrl.signal.aborted) return;
          try {
            const latestTr = await api<TranscriptApiResult>(`/materials/${matId}/transcript`, {
              signal: ctrl.signal,
              cache: 'no-store',
            });
            if (!mountedRef.current || ctrl.signal.aborted) return;
            trFailures = 0;
            if (latestTr.status === 'completed' && (latestTr.text || latestTr.has_text)) {
              clearInlineWatch(matId);
              markAutoWriteChain(matId, false);
              await submitInlineWriterJob(r, String(latestTr.text || ''));
              return;
            }
            if (latestTr.status === 'failed') {
              clearInlineWatch(matId);
              markAutoWriteChain(matId, false);
              setInlineTasks((prev) => {
                const next = { ...prev };
                delete next[matId];
                return next;
              });
              setPulse((v) => v + 1);
              c.notify(latestTr.error || '逐字稿提取失败，可重新点击「调用写手」或「补录逐字稿」');
              return;
            }
            if (latestTr.status === 'idle') {
              clearInlineWatch(matId);
              markAutoWriteChain(matId, false);
              setInlineTask(matId, {
                phase: 'failed',
                percent: 0,
                stage: '转写任务已中断',
                error: '转写任务未启动，请重试',
              });
              return;
            }
            setInlineTask(matId, {
              phase: 'transcribing',
              percent: Math.max(5, Number(latestTr.progress ?? 5)),
              stage: `步骤 1/2 · ${latestTr.stage || '正在提取逐字稿…'}`,
            });
          } catch {
            if (!mountedRef.current || ctrl.signal.aborted) return;
            trFailures += 1;
            if (trFailures >= 4) {
              clearInlineWatch(matId);
              setInlineTask(matId, {
                phase: 'failed',
                percent: 0,
                stage: '读取转写进度失败',
                error: '网络波动，请稍后重试',
              });
              return;
            }
          }
          const tmr = window.setTimeout(() => void pollTranscript(), 1300);
          timersRef.current.set(matId, tmr);
        };
        const tmr = window.setTimeout(() => void pollTranscript(), 1100);
        timersRef.current.set(matId, tmr);
        return;
      }

      // 3. Non-video / manual material or XHS multi-image note -> submit writer job directly inline
      await submitInlineWriterJob(r, isImageNote ? '' : String(r.body || ''), isImageNote);
    } catch (err) {
      if (!mountedRef.current || ctrl.signal.aborted) return;
      clearInlineWatch(matId);
      markAutoWriteChain(matId, false);
      const msg = getError(err);
      setInlineTask(matId, {
        phase: 'failed',
        percent: 0,
        stage: '调用写手失败',
        error: msg,
      });
      c.notify(msg);
    }
  }

  function openManualTranscriptModal(r: Row) {
    setManualModalMat(r);
    setManualTab('paste');
    setManualText('');
    setManualFile(null);
    setManualError('');
  }

  async function extractLocalVideoAndTranscribe() {
    if (!manualModalMat || manualBusy) return;
    setManualError('');
    setLocalExtractStatus('正在连接本机执行端并打开本地视频选择框…');
    setManualBusy(true);
    try {
      const ticketRes = await post('/ops/my-agent/local-ticket', {});
      const localPort = Number(ticketRes?.local_port || 18899);
      const localTicket = String(ticketRes?.ticket || '');
      const localBase = `http://127.0.0.1:${localPort}`;
      const extResp = await fetch(`${localBase}/local/media/extract-audio`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(localTicket ? { 'X-Local-Ticket': localTicket } : {}),
        },
        body: JSON.stringify({ pick_file: true, sample_rate: 16000, bitrate_kbps: 32 }),
      });
      const extData = await extResp.json().catch(() => ({}));
      if (!extResp.ok) {
        throw new Error(String(extData?.detail || `本机抽轨失败（HTTP ${extResp.status}）`));
      }
      if (extData?.cancelled) {
        setLocalExtractStatus('');
        return;
      }
      const origMb = (Number(extData.original_size_bytes || 0) / (1024 * 1024)).toFixed(1);
      const audMb = (Number(extData.audio_size_bytes || 0) / (1024 * 1024)).toFixed(2);
      setLocalExtractStatus(
        `本机抽轨完成：原视频 ${origMb} MB → 轻量音频 ${audMb} MB（节省 ${extData.saved_percent ?? 95}% 流量，原视频不上传），正在提交服务端转写…`,
      );
      const audResp = await fetch(`${localBase}${String(extData.preview_path)}`, {
        headers: localTicket ? { 'X-Local-Ticket': localTicket } : undefined,
      });
      if (!audResp.ok) {
        throw new Error(`读取本机抽离音频失败（HTTP ${audResp.status}）`);
      }
      const audBlob = await audResp.blob();
      const audFile = new File([audBlob], String(extData.audio_filename || 'extracted.mp3'), {
        type: audBlob.type || 'audio/mpeg',
      });
      const fd = new FormData();
      fd.append('file', audFile);
      fd.append('source_mode', 'local_extracted_audio');
      fd.append('original_size_bytes', String(extData.original_size_bytes || 0));
      const resp = await fetch(`/api/materials/${encodeURIComponent(String(manualModalMat.id))}/transcript/manual`, {
        method: 'POST',
        body: fd,
        credentials: 'same-origin',
      });
      if (!resp.ok) {
        let detail = `音频转写失败（HTTP ${resp.status}）`;
        try {
          const payload = await resp.json();
          if (payload?.detail) detail = String(payload.detail);
        } catch {
          // ignore
        }
        throw new Error(detail);
      }
      c.notify(`本机零上传抽轨转写成功（原视频 ${origMb} MB → 音频 ${audMb} MB），已解锁「调用写手」`);
      setManualModalMat(null);
      setManualText('');
      setManualFile(null);
      setLocalExtractStatus('');
      setPulse((v) => v + 1);
    } catch (err) {
      const msg = getError(err);
      setManualError(
        /Failed to fetch|NetworkError|ECONNREFUSED/i.test(msg)
          ? '本机执行端未在线，无法执行本机抽轨；请启动本机端，或直接使用下方普通文件上传。'
          : msg,
      );
      setLocalExtractStatus('');
    } finally {
      setManualBusy(false);
    }
  }

  async function submitManualTranscript() {
    if (!manualModalMat || manualBusy) return;
    setManualError('');
    if (manualTab === 'paste' && !manualText.trim()) {
      setManualError('请先粘贴原视频逐字稿或字幕内容');
      return;
    }
    if (manualTab === 'upload' && !manualFile) {
      setManualError('请先选择本地音视频或字幕文件');
      return;
    }
    setManualBusy(true);
    try {
      if (manualTab === 'paste') {
        await post(`/materials/${manualModalMat.id}/transcript/manual`, { text: manualText.trim() });
      } else if (manualFile) {
        const fd = new FormData();
        fd.append('file', manualFile);
        const resp = await fetch(`/api/materials/${encodeURIComponent(String(manualModalMat.id))}/transcript/manual`, {
          method: 'POST',
          body: fd,
          credentials: 'same-origin',
        });
        if (!resp.ok) {
          let detail = `上传转写失败（HTTP ${resp.status}）`;
          try {
            const payload = await resp.json();
            if (payload?.detail) detail = String(payload.detail);
          } catch {
            // ignore
          }
          throw new Error(detail);
        }
      }
      c.notify('逐字稿已保存成功，现在可直接点击「调用写手」生成文案');
      setManualModalMat(null);
      setManualText('');
      setManualFile(null);
      setPulse((v) => v + 1);
      c.refresh?.();
    } catch (err) {
      setManualError(getError(err));
    } finally {
      setManualBusy(false);
    }
  }

  const draftsByMaterial = useMemo(() => {
    const draftById = new Map<string, Row>();
    for (const d of drafts) {
      if (d?.id) draftById.set(String(d.id), d);
    }
    const grouped = new Map<string, Row[]>();
    for (const d of drafts) {
      const mid = resolveDraftMaterialId(d, draftById);
      if (!mid) continue;
      const list = grouped.get(mid);
      if (list) list.push(d);
      else grouped.set(mid, [d]);
    }
    for (const list of grouped.values()) {
      list.sort((a, b) => draftTimestamp(b) - draftTimestamp(a));
    }
    return grouped;
  }, [drafts]);

  const pendingRows = useMemo(
    () =>
      materials.filter(
        (r) =>
          r.status === 'pending_rewrite'
          && (draftsByMaterial.get(r.id)?.length || 0) === 0
          && !Number(r.draft_count || 0),
      ),
    [materials, draftsByMaterial],
  );
  const generatedRows = useMemo(
    () =>
      materials.filter(
        (r) =>
          r.status !== 'excluded'
          && (
            r.status === 'adopted'
            || (draftsByMaterial.get(r.id)?.length || 0) > 0
            || Number(r.draft_count || 0) > 0
          ),
      ),
    [materials, draftsByMaterial],
  );

  // Hydrate active & recently failed writer jobs on mount/refresh so navigating away and back keeps progress bars live.
  useEffect(() => {
    if (!c.can('materials')) return;
    let cancelled = false;
    const ctrl = new AbortController();
    api<{ jobs_by_material?: Record<string, { active_job?: Row | null; recent_job?: Row | null }> }>(
      '/materials/writing/active-jobs',
      { cache: 'no-store', signal: ctrl.signal },
    )
      .then((res) => {
        if (cancelled || !mountedRef.current) return;
        const map = res?.jobs_by_material || {};
        for (const [matId, entry] of Object.entries(map)) {
          const active = entry?.active_job;
          if (active && active.id) {
            const jobId = String(active.id);
            const startedMs = active.started_at
              ? Date.parse(String(active.started_at))
              : (active.created_at ? Date.parse(String(active.created_at)) : Date.now());
            const safeStart = Number.isFinite(startedMs) ? startedMs : Date.now();
            const disp = estimateJobProgress(active, safeStart);
            setInlineTask(matId, {
              phase: 'writing',
              percent: disp.percent,
              stage: disp.stage,
              jobId,
              startedAt: safeStart,
            });
            if (pollingJobIdsRef.current.get(matId) !== jobId) {
              pollInlineWriterJob(matId, jobId, safeStart);
            }
            continue;
          }
          const recent = entry?.recent_job;
          if (recent && recent.status === 'failed' && !pollingJobIdsRef.current.has(matId)) {
            const jobId = String(recent.id || '');
            setInlineTasks((prev) => {
              const cur = prev[matId];
              if (cur && ['starting', 'transcribing', 'submitting', 'writing'].includes(cur.phase)) {
                return prev;
              }
              return {
                ...prev,
                [matId]: {
                  phase: 'failed',
                  percent: Math.max(0, Math.min(100, Math.round(Number(recent.progress ?? 0)))),
                  stage: '写手生成失败',
                  jobId,
                  error: String(recent.error || '写手生成失败，请重试'),
                },
              };
            });
          }
        }
      })
      .catch(() => {
        // Non-blocking hydration
      });
    return () => {
      cancelled = true;
      ctrl.abort();
    };
  }, [version]);

  // Resume step-by-step auto-chain (transcript -> generic copy) if user navigated away during step 1.
  useEffect(() => {
    if (!materials.length) return;
    const chain = readAutoWriteChain();
    const chainIds = Object.keys(chain);
    if (!chainIds.length) return;
    for (const matId of chainIds) {
      const mat = materials.find((item) => String(item.id) === matId);
      if (!mat) continue;
      if (mat.status === 'adopted' || (draftsByMaterial.get(matId)?.length || 0) > 0) {
        markAutoWriteChain(matId, false);
        continue;
      }
      if (mat.transcript_status === 'failed') {
        markAutoWriteChain(matId, false);
        continue;
      }
      const cur = inlineTasks[matId];
      if (cur && ['starting', 'transcribing', 'submitting', 'writing'].includes(cur.phase)) continue;
      if (['queued', 'running', 'completed'].includes(String(mat.transcript_status || ''))) {
        void startInlineWriter(mat);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [materials, draftsByMaterial]);

  const transcriptPending = (r: Row) =>
    ['queued', 'running'].includes(r.transcript_status) || r.transcript_feishu_status === 'pending';
  const processingTranscripts = pendingRows.some(transcriptPending) || generatedRows.some(transcriptPending);

  useEffect(() => {
    if (!processingTranscripts) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') setPulse((v) => v + 1);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [processingTranscripts]);

  const isAdmin = c.me.role === 'admin';
  const matchText = (r: Row, keyword: string) =>
    `${r.title} ${r.body || ''} ${authors.find((a) => a.id === r.author_id)?.title || r.author || ''} ${isAdmin ? (r.collector_name || '') : ''} ${(r.keywords || [r.keyword]).join(' ')}`
      .toLowerCase()
      .includes(keyword.toLowerCase());

  const shown = useMemo(
    () =>
      pendingRows
        .filter((r) => (source === 'all' || sourcePlatform(r) === source) && matchText(r, q))
        .sort((a, b) =>
          sort === 'transcript_sync'
            ? (Number(transcriptSynced(b)) - Number(transcriptSynced(a)))
              || (transcriptSyncTime(b) - transcriptSyncTime(a))
              || (collectedTime(b) - collectedTime(a))
            : sort === 'multiplier'
              ? compareViral(a, b)
              : sort === 'reference'
                ? (b.discovery?.reference_score ?? -1) - (a.discovery?.reference_score ?? -1)
                : sort === 'date'
                  ? (b.published_at || 0) - (a.published_at || 0)
                  : sort === 'comments'
                    ? (b.comments_count || 0) - (a.comments_count || 0)
                    : sort === 'collected'
                      ? collectedTime(b) - collectedTime(a)
                      : (b.likes || 0) - (a.likes || 0),
        ),
    [pendingRows, source, q, sort, authors, isAdmin],
  );
  const pageState = usePagination(shown, JSON.stringify([q, source, sort]));

  const latestDraftTimeFor = (r: Row) => {
    const list = draftsByMaterial.get(r.id);
    if (list && list.length > 0) return draftTimestamp(list[0]);
    return Date.parse(r.updated_at || r.created_at || '') || collectedTime(r);
  };

  const shownGenerated = useMemo(
    () =>
      generatedRows
        .filter((r) => {
          if (genSource !== 'all' && sourcePlatform(r) !== genSource) return false;
          if (!genQ.trim()) return true;
          if (matchText(r, genQ)) return true;
          const ds = draftsByMaterial.get(r.id) || [];
          return ds.some((d) => String(d.title || '').toLowerCase().includes(genQ.toLowerCase()));
        })
        .sort((a, b) =>
          genSort === 'latest_draft'
            ? (latestDraftTimeFor(b) - latestDraftTimeFor(a)) || (collectedTime(b) - collectedTime(a))
            : genSort === 'draft_count'
              ? ((draftsByMaterial.get(b.id)?.length || 0) - (draftsByMaterial.get(a.id)?.length || 0))
                || (latestDraftTimeFor(b) - latestDraftTimeFor(a))
              : genSort === 'multiplier'
                ? compareViral(a, b)
                : genSort === 'collected'
                  ? collectedTime(b) - collectedTime(a)
                  : (b.likes || 0) - (a.likes || 0),
        ),
    [generatedRows, genSource, genQ, genSort, draftsByMaterial, authors, isAdmin],
  );
  const generatedPage = usePagination(shownGenerated, JSON.stringify([genQ, genSource, genSort]));

  // Locate and highlight target material when jumped from Drafts
  useEffect(() => {
    if (!pendingJumpId) return;
    if (materialsLoading && !materials.length) return;
    const inPending = pendingRows.some((r) => r.id === pendingJumpId);
    const inGenerated = generatedRows.some((r) => r.id === pendingJumpId);

    if (inPending) {
      const idx = shown.findIndex((r) => r.id === pendingJumpId);
      if (idx < 0) {
        if (source !== 'all' || q !== '') {
          setSource('all');
          setQ('');
        } else {
          setPendingJumpId(null);
          c.onConsumeInitialMaterial?.();
        }
        return;
      }
      const targetPage = Math.floor(idx / pageState.pageSize) + 1;
      if (pageState.page !== targetPage) {
        pageState.goTo(targetPage);
        return;
      }
      const targetId = pendingJumpId;
      setPendingJumpId(null);
      c.onConsumeInitialMaterial?.();
      setHighlightedRow({ id: targetId, section: 'pending' });
      scrollMaterialRowIntoView('pending', targetId);
      return;
    }

    if (inGenerated) {
      const idx = shownGenerated.findIndex((r) => r.id === pendingJumpId);
      if (idx < 0) {
        if (genSource !== 'all' || genQ !== '') {
          setGenSource('all');
          setGenQ('');
        } else {
          setPendingJumpId(null);
          c.onConsumeInitialMaterial?.();
        }
        return;
      }
      const targetPage = Math.floor(idx / generatedPage.pageSize) + 1;
      if (generatedPage.page !== targetPage) {
        generatedPage.goTo(targetPage);
        return;
      }
      const targetId = pendingJumpId;
      setPendingJumpId(null);
      c.onConsumeInitialMaterial?.();
      setHighlightedRow({ id: targetId, section: 'generated' });
      scrollMaterialRowIntoView('generated', targetId);
      return;
    }

    setPendingJumpId(null);
    c.onConsumeInitialMaterial?.();
  }, [
    pendingJumpId,
    materialsLoading,
    materials.length,
    pendingRows,
    generatedRows,
    shown,
    shownGenerated,
    source,
    q,
    genSource,
    genQ,
    pageState.page,
    pageState.pageSize,
    generatedPage.page,
    generatedPage.pageSize,
  ]);

  function renderMaterialRow(r: Row, section: 'pending' | 'generated') {
    const a = authors.find((item) => item.id === r.author_id);
    const d = r.discovery || {};
    const viral = describeViral(r, d);
    const pubAge = describePublishedAge(r.published_at);
    const sourceKeyword = r.keywords?.join('、') || r.keyword;
    const transcript = transcriptLabel(r);
    const leadCount = Number(r.lead_count ?? r.collected_comments ?? 0);
    const isRowBusy = rowActionBusy?.id === r.id;
    const isHighlighted = highlightedRow?.id === r.id && highlightedRow?.section === section;
    const isManual = isManualMaterial(r);
    const platName = sourcePlatform(r);
    const missingFans = authorMissingFollowers(a, platName);
    const followersDisplay = missingFans ? '—' : count(a?.followers);
    const canRefreshFans = Boolean(!isManual && a && missingFans && canRefreshAuthorProfile(a));
    const followersHint = missingFans
      ? (a?.followers_unavailable_reason
        || (platName === '小红书'
          ? '历史采集未拉取小红书博主详情，点击右侧「刷新」或前往「对标博主」页一键补全'
          : platName === '视频号'
            ? '微信视频号默认搜索不返回粉丝数，可点击右侧「刷新」尝试获取（部分账号未公开）'
            : '历史采集或当日配额耗尽时未补齐抖音作者详情，点击右侧「刷新」或前往「对标博主」页一键补全'))
      : '';
    const matDrafts = draftsByMaterial.get(r.id) || [];
    const showAllDrafts = Boolean(expandedDraftMatIds[r.id]);
    const visibleDrafts = showAllDrafts ? matDrafts : matDrafts.slice(0, 3);
    const rowClasses = [isRowBusy ? 'is-row-busy' : '', isHighlighted ? 'is-jump-highlight' : ''].filter(Boolean).join(' ') || undefined;

    const coverSrc = resolveMaterialCoverSrc(r);
    const proxyCoverSrc = `/api/materials/${encodeURIComponent(String(r.id))}/cover`;

    return (
      <tr
        key={`${section}-${r.id}`}
        data-material-section={section}
        data-material-id={r.id}
        className={rowClasses}
      >
        <td>
          <div className="topic-material">
            {(() => {
              const imgCount = getMaterialImageCount(r);
              const zoomSubtitle = `${platName} · ${a?.title || r.author || ''}`;
              return (
            <div
              className="topic-cover is-zoomable"
              role="button"
              tabIndex={0}
              title={imgCount > 1 ? `点击预览多图（共 ${imgCount} 张，支持左右切换）` : '点击放大查看作品封面'}
              aria-label={`放大查看 ${r.title || '作品'} 封面`}
              onClick={() => coverSrc && openMaterialImageLightbox(r, zoomSubtitle, setZoomCover)}
              onKeyDown={(e) => {
                if ((e.key === 'Enter' || e.key === ' ') && coverSrc) {
                  e.preventDefault();
                  openMaterialImageLightbox(r, zoomSubtitle, setZoomCover);
                }
              }}
            >
              {coverSrc ? (
                <img
                  src={coverSrc}
                  loading="lazy"
                  referrerPolicy="no-referrer"
                  alt="作品封面"
                  onError={(e) => {
                    if (!e.currentTarget.dataset.proxied && r.id) {
                      e.currentTarget.dataset.proxied = '1';
                      e.currentTarget.src = proxyCoverSrc;
                    }
                  }}
                />
              ) : (
                <span>素材</span>
              )}
              {imgCount > 1 && <span className="topic-cover-multi-badge">{imgCount}图</span>}
            </div>
              );
            })()}
            <div>
              <strong className="table-title">{r.title}</strong>
              <small>
                <span className={platformBadgeClass(platName)}>{platName}</span>{' '}
                {isManual ? (
                  <span>{manualAuthorDisplay(r, c.me.name || c.me.username)}</span>
                ) : (
                  <>
                    <button className="text-button" onClick={() => c.go('authors')}>
                      {a?.title || r.author || '未记录作者'}
                    </button>{' '}
                    · <span title={followersHint}>粉丝 {followersDisplay}</span>
                    {canRefreshFans && a && (
                      <>
                        {' '}
                        <button
                          type="button"
                          className="text-button"
                          style={{ fontSize: 11, padding: '0 2px' }}
                          disabled={Boolean(rowActionBusy)}
                          title="立即获取该博主实时粉丝数（消耗 1 次当日采集配额）"
                          onClick={() =>
                            void runRowAction(
                              r.id,
                              'refresh-author',
                              `正在获取博主「${a.title}」最新粉丝数，请稍等…`,
                              () => post(`/authors/${a.id}/refresh-profile`, {}),
                              `已刷新博主「${a.title}」粉丝数`,
                            )
                          }
                        >
                          {isRowBusy && rowActionBusy?.action === 'refresh-author' ? '刷新中…' : '刷新'}
                        </button>
                      </>
                    )}{' '}
                    · <span title={r.duration != null && Number(r.duration) > 0 ? `原视频时长约 ${Math.round(Number(r.duration))} 秒` : '图文笔记或暂无视频时长信息'}>{formatDuration(r.duration, r)}</span>
                  </>
                )}
              </small>
              <small>
                来源词：
                {sourceKeyword ? (
                  <mark className="topic-source-keyword">{sourceKeyword}</mark>
                ) : r.legacy_source ? (
                  '保险行业历史存档'
                ) : (
                  '手工录入'
                )}
              </small>
              <div className="button-row">
                {shouldPreviewSourceInModal(r) ? (
                  <button type="button" className="text-button" onClick={() => setSourcePreviewMat(r)}>
                    看原内容 <ExternalLink size={12} />
                  </button>
                ) : (
                  r.source?.startsWith('https://') && (
                    <a href={r.source} target="_blank" rel="noreferrer">
                      看原内容 <ExternalLink size={12} />
                    </a>
                  )
                )}
                <Badge value={r.status} />
                {section === 'pending' && matDrafts.length > 0 && (
                  <span className="badge good">已生成 {matDrafts.length} 篇</span>
                )}
              </div>
            </div>
          </div>
        </td>
        {isAdmin && (
          <td className="topic-collector">
            <strong>{r.collector_name || '—'}</strong>
          </td>
        )}
        {section === 'generated' ? (
          <td className="generated-drafts-cell">
            <div className="generated-drafts-head">
              <strong>{matDrafts.length > 0 ? `已生成 ${matDrafts.length} 篇文案` : '已生成文案'}</strong>
              <small className="muted">
                {matDrafts[0]
                  ? `最近 ${fmt(matDrafts[0].updated_at || matDrafts[0].created_at)}`
                  : fmt(r.updated_at || r.created_at)}
              </small>
            </div>
            {matDrafts.length > 0 && c.can('drafts') && (
              <div className="generated-drafts-list">
                {visibleDrafts.map((dItem) => (
                  <button
                    key={dItem.id}
                    type="button"
                    className="generated-draft-chip"
                    title={`点击前往审稿页查看《${dItem.title || '未命名稿件'}》`}
                    onClick={() => c.go('drafts', dItem.id)}
                  >
                    <FileText size={12} />
                    <span className="generated-draft-chip-title">{dItem.title || '未命名稿件'}</span>
                    <Badge value={dItem.status} />
                  </button>
                ))}
                {matDrafts.length > 3 && (
                  <button
                    type="button"
                    className="text-button"
                    style={{ fontSize: 11, justifyContent: 'flex-start', padding: '0 2px' }}
                    onClick={() =>
                      setExpandedDraftMatIds((prev) => ({ ...prev, [r.id]: !prev[r.id] }))
                    }
                  >
                    {showAllDrafts ? '收起其余稿件' : `展开全部 ${matDrafts.length} 篇稿件`}
                  </button>
                )}
              </div>
            )}
            <div className="topic-publish-meta" style={{ marginTop: 6 }}>
              <small className="muted">
                采集：{r.collected_at ? fmt(r.collected_at) : (r.created_at ? fmt(r.created_at) : '手工记录')}
              </small>
              <span
                className={`topic-publish-age is-${pubAge.tone}`}
                title={pubAge.dateText ? `原发布日期：${pubAge.dateText}` : '暂无原始发布时间'}
              >
                {pubAge.label}
              </span>
            </div>
          </td>
        ) : (
          <td className="topic-time-cell">
            <div className="topic-collected-time">
              {r.collected_at ? fmt(r.collected_at) : r.legacy_source ? '历史存档（采集时间未知）' : (r.created_at ? fmt(r.created_at) : '手工记录')}
            </div>
            <div className="topic-publish-meta">
              <span
                className={`topic-publish-age is-${pubAge.tone}`}
                title={pubAge.dateText ? `原发布日期：${pubAge.dateText}` : '暂无原始发布时间'}
              >
                {pubAge.label}
              </span>
            </div>
          </td>
        )}
        <td>
          <div className="topic-metrics">
            <strong>
              赞 {count(r.likes)} · 评 {count(r.comments_count)}
            </strong>
            <small>
              藏 {count(r.collects)} · 转 {count(r.shares)}
            </small>
            {isManual ? (
              <div className="topic-comment-sub">
                <small className="muted">本人手工录入素材</small>
              </div>
            ) : (
              <div className="topic-comment-sub">
                <button
                  type="button"
                  className="text-button topic-leads-toggle"
                  onClick={() => setLeadsMaterial(r)}
                >
                  <MessageSquareText size={13} />
                  <span>查看客户线索</span>
                  {leadCount > 0 && <span className="topic-leads-count">{leadCount}</span>}
                </button>
              </div>
            )}
          </div>
        </td>
        <td>
          <div className="viral-cell">
            <div className="viral-head">
              <span className={`viral-verdict tone-${viral.tone}`}>{viral.verdict}</span>
              {d.excluded_reason && (
                <span className={d.excluded_reason === '博主已停用' ? 'badge badge-author-disabled' : 'badge'}>
                  {d.excluded_reason}
                </span>
              )}
            </div>
            <div className="viral-reasons">
              {viral.reasons.length > 0 ? (
                viral.reasons.map((item) => (
                  <div className="viral-reason-row" key={item.key}>
                    <span className="viral-tag">{item.tag}</span>
                    <span className="viral-why">{item.why}</span>
                  </div>
                ))
              ) : (
                <small className="muted">{viral.noHitText}</small>
              )}
            </div>
          </div>
        </td>
        <td>
          {(() => {
            const inlineTask = inlineTasks[r.id];
            const inlineRunning = Boolean(
              inlineTask && ['starting', 'transcribing', 'submitting', 'writing'].includes(inlineTask.phase),
            );
            const serverTranscriptRunning = ['queued', 'running'].includes(r.transcript_status);
            const transcriptFailed = r.transcript_status === 'failed';
            const writerDisabled = inlineRunning;
            const writerDisabledTitle = inlineRunning
              ? (inlineTask?.stage || '正在按步骤执行逐字稿提取与对标通用文案生成…')
              : transcriptFailed
                ? `上次逐字稿提取失败${r.transcript_error ? `（${r.transcript_error}）` : ''}，点击将重新按步骤提取逐字稿并生成对标通用文案，或使用下方「补录逐字稿」`
                : '按步骤自动完成逐字稿提取并生成对标通用文案';

            return (
              <div className="topic-actions">
                <button
                  type="button"
                  className={`text-button${writerDisabled ? ' is-disabled' : ''}`}
                  disabled={writerDisabled}
                  title={writerDisabledTitle}
                  onClick={() => void startInlineWriter(r)}
                >
                  {inlineRunning ? (
                    <>
                      <Loader2 size={12} className="inline-spin" />
                      {inlineTask?.phase === 'transcribing'
                        ? '转写中…'
                        : inlineTask?.phase === 'writing' || inlineTask?.phase === 'submitting'
                          ? '生成中…'
                          : '准备中…'}
                    </>
                  ) : (
                    '调用写手'
                  )}
                </button>

                {inlineRunning && inlineTask && (
                  <div className="inline-writer-progress" role="status" aria-live="polite">
                    <div className="inline-writer-progress-head">
                      <span className="inline-writer-progress-stage" title={inlineTask.stage}>
                        {inlineTask.stage}
                      </span>
                      <strong>{Math.max(0, Math.min(100, Math.round(inlineTask.percent)))}%</strong>
                    </div>
                    <progress
                      className="inline-writer-progress-bar"
                      max={100}
                      value={Math.max(0, Math.min(100, Math.round(inlineTask.percent)))}
                    />
                  </div>
                )}

                {!inlineRunning && serverTranscriptRunning && (
                  <div className="inline-writer-progress is-transcript" role="status">
                    <div className="inline-writer-progress-head">
                      <span className="inline-writer-progress-stage" title={r.transcript_stage || '正在后台提取逐字稿'}>
                        {r.transcript_stage || '逐字稿提取中'}
                      </span>
                      <strong>{Math.max(0, Math.min(100, Math.round(Number(r.transcript_progress ?? 0))))}%</strong>
                    </div>
                    <progress
                      className="inline-writer-progress-bar"
                      max={100}
                      value={Math.max(0, Math.min(100, Math.round(Number(r.transcript_progress ?? 0))))}
                    />
                  </div>
                )}

                {inlineTask?.phase === 'completed' && (
                  <div className="inline-writer-done">
                    <small className="inline-writer-done-label">
                      <CheckCircle2 size={12} />
                      文案已生成
                    </small>
                    {inlineTask.draftId && c.can('drafts') && (
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => c.go('drafts', inlineTask.draftId)}
                      >
                        去审稿查看
                      </button>
                    )}
                  </div>
                )}

                {inlineTask?.phase === 'failed' && inlineTask.error && (
                  <small className="error-text inline-writer-err" title={inlineTask.error}>
                    {inlineTask.error}
                  </small>
                )}

                {section === 'generated' && matDrafts[0] && c.can('drafts') && !inlineTask?.draftId && (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => c.go('drafts', matDrafts[0].id)}
                  >
                    去审稿查看
                  </button>
                )}
                {section === 'pending' && !r.read_only && (
                  <button
                    type="button"
                    className="text-button"
                    disabled={Boolean(rowActionBusy) || inlineRunning}
                    onClick={() =>
                      void runRowAction(
                        r.id,
                        'restore',
                        '正在将素材移回「选题库」，请稍等…',
                        () => patch(`/records/materials/${r.id}`, { status: 'new' }),
                        '已移回「选题库」',
                      )
                    }
                  >
                    {isRowBusy && rowActionBusy?.action === 'restore' ? <><Loader2 size={12} className="inline-spin" /> 处理中…</> : '移回选题库'}
                  </button>
                )}
                {r.read_only && <small>共享 · 只读</small>}
                {transcript && !inlineRunning && !serverTranscriptRunning && (
                  <small
                    className={transcriptFailed ? 'error-text' : 'muted'}
                    title={transcriptFailed ? r.transcript_error || '逐字稿提取失败' : r.transcript_stage || ''}
                  >
                    {transcript}
                  </small>
                )}
                {transcriptFailed && !r.read_only && (
                  <div className="transcript-recovery-actions">
                    <button
                      type="button"
                      className="text-button"
                      disabled={Boolean(rowActionBusy)}
                      onClick={() =>
                        void runRowAction(
                          r.id,
                          'retry_transcript',
                          '正在使用增强低码率/直连流式提取重新加入队列，请稍等…',
                          () => post(`/materials/${r.id}/transcript?background=true`, {}),
                          '已重新加入逐字稿提取队列（已启用长视频直连流式提取）',
                        )
                      }
                    >
                      {isRowBusy && rowActionBusy?.action === 'retry_transcript'
                        ? <><Loader2 size={12} className="inline-spin" /> 提交中…</>
                        : '重试提取'}
                    </button>
                    <button
                      type="button"
                      className="text-button"
                      disabled={Boolean(rowActionBusy)}
                      title="手工粘贴逐字稿，或上传本地视频/音频文件自动转写保存"
                      onClick={() => openManualTranscriptModal(r)}
                    >
                      <Upload size={12} />
                      补录逐字稿
                    </button>
                  </div>
                )}
                {canOpenMaterialReport(r, a) && c.can('reports') && (
                  <button type="button" className="text-button" onClick={() => c.go('reports', r.id)}>
                    数据复盘
                  </button>
                )}
              </div>
            );
          })()}
        </td>
      </tr>
    );
  }

  return (
    <>
      <Card
        title="待处理素材"
        subtitle={`共 ${pendingRows.length} 条准备复写的素材 · 可直接调用写手改写、查看客户线索或移回选题库`}
        action={
          <div className="button-row">
            <button type="button" onClick={() => c.go('materials')}>
              返回选题库挑选素材
            </button>
            <button type="button" className="icon-button" aria-label="刷新待处理素材" onClick={() => { setPulse((v) => v + 1); c.refresh?.(); }}>
              <RefreshCw size={16} />
            </button>
          </div>
        }
      >
        <div className="toolbar topic-toolbar">
          <div className="muted">在「选题库」点击右侧「选为对标素材」即可将想要复写的素材集中收纳到这里处理。</div>
          <div className="button-row">
            <select aria-label="素材来源" value={source} onChange={(e) => setSource(e.target.value)}>
              <option value="all">全部平台来源</option>
              {['抖音', '小红书', '视频号', ...Array.from(new Set(pendingRows.map(sourcePlatform))).filter((p) => !['抖音', '小红书', '视频号'].includes(p))].map((p) => (
                <option key={p} value={p}>{p}</option>
              ))}
            </select>
            <select aria-label="列表排序" value={sort} onChange={(e) => setSort(e.target.value)}>
              <option value="collected">按采集时间倒序</option>
              <option value="transcript_sync">是否同步逐字稿按时间倒序</option>
              <option value="likes">按点赞排序</option>
              <option value="multiplier">按爆款指标</option>
              <option value="reference">按综合参考分</option>
              <option value="date">按发布时间</option>
              <option value="comments">按评论排序</option>
            </select>
            <div className="search-box">
              <Search size={15} />
              <input
                aria-label="搜索待处理素材"
                placeholder={isAdmin ? '搜标题、文案、博主或获取人' : '搜标题、文案或博主'}
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </div>
          </div>
        </div>

        {rowActionBusy && (
          <CartoonLoading compact floating text={rowActionBusy.label} />
        )}
        {processingTranscripts && (
          <CartoonLoading compact text="部分素材的逐字稿正在后台提取与同步，行内进度条实时更新状态，请稍等…" />
        )}
        {materialsError && !pendingRows.length && (
          <div className="button-row">
            <p className="error-text" role="alert">待处理素材读取失败：{materialsError}</p>
            <button type="button" onClick={reloadMaterials}>重新加载</button>
          </div>
        )}

        {materialsLoading && !materials.length ? (
          <CartoonLoading text="正在加载待处理素材，请稍等…" />
        ) : shown.length ? (
          <div className="table-scroll">
            <table className="topics-table">
              <thead>
                <tr>
                  <th>素材 / 来源博主</th>
                  {isAdmin && <th>获取人</th>}
                  <th>采集时间</th>
                  <th>互动数据</th>
                  <th>爆款指标</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {pageState.items.map((r) => renderMaterialRow(r, 'pending'))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="暂无待处理素材"
            body="在「选题库 → 爆款素材」列表中点击操作栏的「选为对标素材」，即可将想复写的素材移到这里集中处理。"
          >
            <button className="primary" onClick={() => c.go('materials')}>
              去选题库挑选素材
            </button>
          </Empty>
        )}
        <Pagination label="待处理素材" state={pageState} />
      </Card>

      <Card
        className="generated-materials-card"
        title="已生成文案素材"
        subtitle={`共 ${generatedRows.length} 条已生成文案的素材 · 不影响继续调用写手再次生成新文案`}
      >
        <div className="toolbar topic-toolbar">
          <div className="muted">调用写手并生成文案后的素材会自动汇总在此，点击已生成稿件可直达审稿页，也可继续点击「调用写手」多角度复写。</div>
          <div className="button-row">
            <select aria-label="已生成素材来源" value={genSource} onChange={(e) => setGenSource(e.target.value)}>
              <option value="all">全部平台来源</option>
              {['抖音', '小红书', '视频号', ...Array.from(new Set(generatedRows.map(sourcePlatform))).filter((p) => !['抖音', '小红书', '视频号'].includes(p))].map((p) => (
                <option key={p} value={p}>{p}</option>
              ))}
            </select>
            <select aria-label="已生成素材排序" value={genSort} onChange={(e) => setGenSort(e.target.value)}>
              <option value="latest_draft">按最新生成时间倒序</option>
              <option value="draft_count">按生成篇数倒序</option>
              <option value="collected">按采集时间倒序</option>
              <option value="likes">按点赞排序</option>
              <option value="multiplier">按爆款指标</option>
            </select>
            <div className="search-box">
              <Search size={15} />
              <input
                aria-label="搜索已生成文案素材"
                placeholder="搜素材标题、已生成稿件或博主"
                value={genQ}
                onChange={(e) => setGenQ(e.target.value)}
              />
            </div>
          </div>
        </div>

        {materialsLoading && !materials.length ? (
          <p className="muted" style={{ padding: '16px 0' }}>正在同步已生成文案素材…</p>
        ) : shownGenerated.length ? (
          <div className="table-scroll">
            <table className="topics-table">
              <thead>
                <tr>
                  <th>素材 / 来源博主</th>
                  {isAdmin && <th>获取人</th>}
                  <th>已生成文案</th>
                  <th>互动数据</th>
                  <th>爆款指标</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {generatedPage.items.map((r) => renderMaterialRow(r, 'generated'))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="暂无已生成文案素材"
            body="在上方「待处理素材」中点击「调用写手」并生成文案后，对应素材会自动展示在这里，并支持继续生成新文案。"
          />
        )}
        <Pagination label="已生成文案素材" state={generatedPage} />
      </Card>

      {leadsMaterial && (
        <MaterialLeadsModal
          c={c}
          material={leadsMaterial}
          onClose={() => setLeadsMaterial(null)}
          onSearchKeywords={(kws, autoRun) => {
            setLeadsMaterial(null);
            if (c.onSearchFromTopic) {
              c.onSearchFromTopic(kws, autoRun);
            } else {
              c.go('materials');
            }
          }}
          onRewriteWithTopic={(mat, lead, title) => {
            setLeadsMaterial(null);
            setWriting({ material: mat, topicLead: lead, topicTitle: title });
          }}
        />
      )}

      {writing && (
        <MaterialWriterDialog
          c={c}
          material={writing.material}
          initialTopicLead={writing.topicLead || null}
          initialTopicTitle={writing.topicTitle || ''}
          preferredWriter={c.preferredWriter}
          onClose={() => {
            setWriting(null);
            setPulse((v) => v + 1);
            c.refresh?.();
          }}
        />
      )}

      {manualModalMat && (
        <Modal
          title="长视频逐字稿补录 / 本地文件转写"
          onClose={() => {
            if (!manualBusy) setManualModalMat(null);
          }}
        >
          <p style={{ marginTop: 0 }}>
            <strong>{manualModalMat.title}</strong>
            {manualModalMat.source?.startsWith('https://') && (
              <>
                {' '}·{' '}
                <a href={manualModalMat.source} target="_blank" rel="noreferrer">
                  打开原视频 <ExternalLink size={12} />
                </a>
              </>
            )}
          </p>
          {manualModalMat.transcript_error && (
            <Notice>
              上次自动提取失败原因：{manualModalMat.transcript_error}。
              系统已升级「低码率优先 + 直连音轨流式提取 + 自动分段断点续传」；若原视频加密或不可公网读取，可通过下方任一方式快速补录并立即解锁「调用写手」。
            </Notice>
          )}
          <div className="tabs" role="tablist" style={{ marginBottom: 12 }}>
            <button
              type="button"
              role="tab"
              aria-selected={manualTab === 'paste'}
              className={manualTab === 'paste' ? 'active' : ''}
              onClick={() => { setManualTab('paste'); setManualError(''); }}
            >
              方式一：粘贴逐字稿 / 字幕
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={manualTab === 'upload'}
              className={manualTab === 'upload' ? 'active' : ''}
              onClick={() => { setManualTab('upload'); setManualError(''); }}
            >
              方式二：上传本地音视频自动转写
            </button>
          </div>

          {manualTab === 'paste' ? (
            <>
              <Field label="原视频逐字稿全文（支持直接粘贴 SRT/VTT 字幕，系统自动去除时间轴）">
                <textarea
                  rows={8}
                  maxLength={20000}
                  disabled={manualBusy}
                  placeholder="可将抖音/视频号分享链接放入剪映、通义听悟或豆包提取逐字稿后直接粘贴于此…"
                  value={manualText}
                  onChange={(e) => setManualText(e.target.value)}
                />
              </Field>
            </>
          ) : (
            <>
              <div
                style={{
                  padding: '10px 12px',
                  borderRadius: 10,
                  background: '#ecfdf5',
                  border: '1px solid #a7f3d0',
                  marginBottom: 10,
                  display: 'grid',
                  gap: 6,
                }}
              >
                <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                  <strong style={{ fontSize: 13, color: '#065f46' }}>
                    ⚡ 推荐：本机零上传抽轨转写（大视频不上传服务器）
                  </strong>
                  <button
                    type="button"
                    className="primary"
                    disabled={manualBusy}
                    onClick={() => void extractLocalVideoAndTranscribe()}
                  >
                    选择本机大视频（仅传轻量音频）
                  </button>
                </div>
                <span style={{ fontSize: 12, color: '#047857' }}>
                  自动在本机用 FFmpeg 抽离 16kHz 单声道音频（几百 MB 视频压缩至约 1–2 MB），再交给服务端转写，零视频上传等待；本机端离线时可直接使用下方普通上传。
                </span>
                {localExtractStatus && (
                  <span style={{ fontSize: 12, fontWeight: 600, color: '#065f46' }}>{localExtractStatus}</span>
                )}
              </div>

              <Field label="备选普通上传：选择本地音视频或字幕文件（MP4 / MOV / MP3 / M4A / WAV / SRT / TXT，上限 200 MB）">
                <input
                  type="file"
                  disabled={manualBusy}
                  accept=".mp4,.mov,.webm,.mkv,.mp3,.wav,.m4a,.aac,.ogg,.flac,.txt,.md,.srt,.vtt"
                  onChange={(e) => setManualFile(e.target.files?.[0] || null)}
                />
              </Field>
              <p className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                上传后系统自动抽离 16kHz 纯音轨并按 2 分钟分段执行语音转写；转写完成后自动保存并解锁「调用写手」。
              </p>
            </>
          )}

          {manualBusy && (
            <CartoonLoading
              compact
              text={manualTab === 'upload' ? '正在抽取音轨并分段转写逐字稿，请耐心稍候…' : '正在保存逐字稿…'}
            />
          )}
          {manualError && <p className="error-text" role="alert">{manualError}</p>}
          <div className="modal-actions">
            <button type="button" disabled={manualBusy} onClick={() => setManualModalMat(null)}>
              取消
            </button>
            <button
              type="button"
              className="primary"
              disabled={manualBusy || (manualTab === 'paste' ? !manualText.trim() : !manualFile)}
              onClick={() => void submitManualTranscript()}
            >
              {manualBusy ? '处理中…' : (manualTab === 'upload' ? '上传并自动转写保存' : '保存逐字稿并解锁写手')}
            </button>
          </div>
        </Modal>
      )}

      {sourcePreviewMat && (
        <MaterialSourceModal
          material={sourcePreviewMat}
          onClose={() => setSourcePreviewMat(null)}
          notify={c.notify}
        />
      )}
      <ImageLightbox image={zoomCover} onClose={() => setZoomCover(null)} />
    </>
  );
}
