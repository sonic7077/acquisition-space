import { Pagination, usePagination } from "../components/Pagination";
import DiscoveryRules from './DiscoveryRules';
import MaterialLeadsModal from './MaterialLeadsModal';
import MaterialWriterDialog, { type WriterPreference } from './MaterialWriterDialog';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  Search, Plus, ExternalLink, RefreshCw, ArrowUpRight, SlidersHorizontal,
  Link2, ChevronDown, Check, HelpCircle, MessageSquareText, RotateCcw, Trash2, Loader2,
} from 'lucide-react';
import { api, post, patch, type Row } from '../api';
import { Card, Field, Notice, Badge, Empty, Modal, fmt } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import { type Ctx, useRows, useRowsState } from '../context';
import {
  PLATFORMS,
  authorMissingFollowers,
  canRefreshAuthorProfile,
  collectedTime,
  commentLabel,
  compareViral,
  count,
  date,
  describeViral,
  formatDuration,
  sourcePlatform,
  transcriptLabel,
  transcriptSynced,
  transcriptSyncTime,
} from './materialHelpers';

const DEFAULT_PLATFORMS = ['douyin', 'xiaohongshu'];
const DEFAULT_PUBLISH_TIME = '30';
const PUBLISH_TIME_PRESETS = [
  { value: '1', label: '最近一天' },
  { value: '7', label: '最近一周' },
  { value: '30', label: '最近一个月' },
  { value: '180', label: '最近半年' },
] as const;
const NATIVE_PUBLISH_TIMES = new Set(['1', '7', '180']);
function publishTimeLabel(value: string) {
  const preset = PUBLISH_TIME_PRESETS.find((item) => item.value === value);
  return preset ? preset.label : `最近 ${value} 天`;
}
function publishTimeHelp(value: string) {
  if (value === '30') return '平台按最近半年拉取后，自动精准筛选最近 30 天内发布的作品。';
  if (!NATIVE_PUBLISH_TIMES.has(value)) return `已自定义最近 ${value} 天：平台按最接近时间范围拉取后，自动精准筛选最近 ${value} 天内发布的作品。`;
  return '';
}
const LIMIT_FIELDS = [
  {
    key: 'pages',
    label: '每词每平台搜索页数',
    min: 1,
    max: 5,
    initial: 1,
    tip: '每页约 10–20 条',
  },
  {
    key: 'max_videos',
    label: '每平台最多采集作品数',
    min: 1,
    max: 20,
    initial: 20,
    tip: '控制本次在每个平台总共最多入库的作品数量（1–20 条）。输入多个关键词时，系统会自动将名额尽量均分给各个关键词，避免首个词占满名额；跨词重复作品会自动去重不占名额。',
  },
  {
    key: 'comment_pages',
    label: '每作品自动评论页数',
    min: 1,
    max: 5,
    initial: 1,
    tip: '每页约 10–20 条',
  },
] as const;
type LimitKey = (typeof LIMIT_FIELDS)[number]['key'];
type LimitDrafts = Record<LimitKey, string>;
const DEFAULT_LIMITS = Object.fromEntries(LIMIT_FIELDS.map(({ key, initial }) => [key, String(initial)])) as LimitDrafts;

function detectLinkPlatform(raw: string): string {
  const m = raw.match(/https?:\/\/[^\s<>"'，。！？、；：）】》]+/i);
  if (!m) return '';
  const u = m[0].toLowerCase();
  if (u.includes('douyin.com') || u.includes('iesdouyin.com')) return '抖音';
  if (u.includes('xiaohongshu.com') || u.includes('xhslink.com') || u.includes('xhslink.cn')) return '小红书';
  if (u.includes('weixin.qq.com/sph') || u.includes('channels.weixin.qq.com')) return '视频号';
  if (u.includes('mp.weixin.qq.com')) return '公众号';
  return '公开网页';
}

export type TopicSearchRequest = {
  keywords: string;
  autoRun: boolean;
  nonce: number;
};

export default function Topics(
  c: Ctx & {
    preferredWriter?: WriterPreference | null;
    initialSearch?: TopicSearchRequest | null;
    onConsumeInitialSearch?: () => void;
  },
) {
  const [pulse, setPulse] = useState(0),
    [service, setService] = useState<Row>({}),
    [keywords, setKeywords] = useState(''),
    [advanced, setAdvanced] = useState(true),
    [busy, setBusy] = useState(false),
    [platforms, setPlatforms] = useState(DEFAULT_PLATFORMS),
    [limitDrafts, setLimitDrafts] = useState(DEFAULT_LIMITS),
    [showLimitErrors, setShowLimitErrors] = useState(false),
    [publishTime, setPublishTime] = useState(DEFAULT_PUBLISH_TIME),
    [publishMenuOpen, setPublishMenuOpen] = useState(false),
    [customDaysDraft, setCustomDaysDraft] = useState(''),
    [customDaysError, setCustomDaysError] = useState(''),
    [q, setQ] = useState(''),
    [excludedQ, setExcludedQ] = useState(''),
    [tab, setTab] = useState('all'),
    [sort, setSort] = useState('collected'),
    [source, setSource] = useState('all'),
    [modal, setModal] = useState(false),
    [writing, setWriting] = useState<{ material: Row; topicLead?: Row | null; topicTitle?: string } | null>(null),
    [leadsMaterial, setLeadsMaterial] = useState<Row | null>(null),
    [rowActionBusy, setRowActionBusy] = useState<{ id: string; action: string; label: string } | null>(null),
    [linkInput, setLinkInput] = useState(''),
    [importingLink, setImportingLink] = useState(false);

  async function runRowAction(
    id: string,
    action: string,
    label: string,
    fn: () => Promise<any>,
    successMsg: string,
  ) {
    if (rowActionBusy) return;
    setRowActionBusy({ id, action, label });
    try {
      await c.run(fn, successMsg);
      setPulse((v) => v + 1);
    } finally {
      setRowActionBusy(null);
    }
  }

  const publishMenuRef = useRef<HTMLDivElement | null>(null);
  const searchCardRef = useRef<HTMLDivElement | null>(null);
  const keywordInputRef = useRef<HTMLInputElement | null>(null);
  const handledSearchNonceRef = useRef<number>(0);

  useEffect(() => {
    if (!publishMenuOpen) return;
    function onPointerDown(event: MouseEvent) {
      if (publishMenuRef.current && !publishMenuRef.current.contains(event.target as Node)) {
        setPublishMenuOpen(false);
      }
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') setPublishMenuOpen(false);
    }
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [publishMenuOpen]);

  function applyCustomPublishDays() {
    const trimmed = customDaysDraft.trim();
    if (!/^\d+$/.test(trimmed)) {
      setCustomDaysError('请输入 1–365 的整数');
      return;
    }
    const days = Number(trimmed);
    if (days < 1 || days > 365) {
      setCustomDaysError('请输入 1–365 的整数');
      return;
    }
    setPublishTime(String(days));
    setCustomDaysDraft(String(days));
    setCustomDaysError('');
    setPublishMenuOpen(false);
  }

  const [budgetPulse, setBudgetPulse] = useState(0);
  const [budgetError, setBudgetError] = useState(false);
  const [budgetAutoRetries, setBudgetAutoRetries] = useState(0);
  const [quotaAlert, setQuotaAlert] = useState<{ title: string; detail: string } | null>(null);
  const [backfillingFollowers, setBackfillingFollowers] = useState(false);
  const [syncingFeishu, setSyncingFeishu] = useState(false);
  const [usageOpen, setUsageOpen] = useState(false);
  const [usageDate, setUsageDate] = useState('');
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState('');
  const [usageData, setUsageData] = useState<Row | null>(null);

  async function loadUsageLog(targetDate?: string) {
    setUsageLoading(true);
    setUsageError('');
    try {
      const d = targetDate || usageDate || service.budget_date || '';
      const qs = d ? `?date=${encodeURIComponent(d)}` : '';
      const res = await api<Row>('/collection/usage-log' + qs, { cache: 'no-store' });
      setUsageData(res);
      if (res.date) setUsageDate(res.date);
    } catch (err) {
      setUsageError(err instanceof Error ? err.message : '读取调用明细失败');
    } finally {
      setUsageLoading(false);
    }
  }
  function openUsageLog(defaultDate?: string) {
    const nextDate = defaultDate || service.budget_date || '';
    setUsageDate(nextDate);
    setUsageOpen(true);
    void loadUsageLog(nextDate);
  }

  const feishuReady = service.feishu_ready ?? Boolean(service.feishu_enabled);
  const serviceLoaded = typeof service.configured === 'boolean';
  const version = c.version + pulse;
  const { rows: materials, loading: materialsLoading, error: materialsError, reload: reloadMaterials } = useRowsState('/records/materials', version);
  const allRuns = useRows('/collection/runs', version);
  const authors = useRows(c.can('authors') ? '/records/authors' : '', version);

  const rows = materials;
  const activeRows = rows.filter((r) => r.status !== 'excluded' && r.status !== 'pending_rewrite');
  const excludedRows = rows.filter((r) => r.status === 'excluded');
  const pendingCount = rows.filter((r) => r.status === 'pending_rewrite').length;
  const runs = allRuns;

  useEffect(() => {
    let current = true;
    const controller = new AbortController();
    api<Row>('/collection/status', { cache: 'no-store', signal: controller.signal }).then((result) => {
      if (current) {
        setService(result);
        setBudgetError(false);
        setBudgetAutoRetries(0);
      }
    }).catch((err) => {
      if (current && !(err instanceof DOMException && err.name === 'AbortError')) {
        setBudgetError(true);
      }
    });
    return () => {
      current = false;
      controller.abort();
    };
  }, [version, budgetPulse]);

  // Self-heal quickly if initial /collection/status hit a brief deploy restart (502/503/504)
  useEffect(() => {
    if (!budgetError || serviceLoaded || budgetAutoRetries >= 3) return;
    const timer = window.setTimeout(() => {
      setBudgetAutoRetries((n) => n + 1);
      setBudgetPulse((v) => v + 1);
    }, 4000);
    return () => window.clearTimeout(timer);
  }, [budgetError, serviceLoaded, budgetAutoRetries]);

  const active = runs.some((r) => r.task === 'collection' && ['queued', 'running'].includes(r.status));
  const transcriptPending = (r: Row) =>
    ['queued', 'running'].includes(r.transcript_status) || r.transcript_feishu_status === 'pending';
  const processingTranscripts = rows.some(transcriptPending);
  const backgroundActive = allRuns.some((r) => ['queued', 'running'].includes(r.status)) ||
    materials.some(transcriptPending);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      if (backgroundActive) setPulse((value) => value + 1);
      else setBudgetPulse((value) => value + 1);
    }, backgroundActive ? 5000 : 30000);
    return () => window.clearInterval(timer);
  }, [backgroundActive]);

  const isAdmin = c.me.role === 'admin';
  const shown = activeRows.filter((r) =>
    (tab === 'all'
      || (tab === 'recommended' && r.discovery?.recommended)
      || (tab === 'candidate' && r.discovery?.candidate)
      || (tab === 'rising' && r.discovery?.rising)
      || (tab === 'low_fan' && r.discovery?.low_fan_hit)
      || (tab === 'unknown_time' && ['unknown', 'future'].includes(r.discovery?.freshness))
      || (tab === 'adopted' && r.status === 'adopted')
      || (tab === 'available' && r.discovery?.available))
    && (source === 'all' || sourcePlatform(r) === source)
    && `${r.title} ${r.body || ''} ${authors.find((a) => a.id === r.author_id)?.title || r.author || ''} ${isAdmin ? (r.collector_name || '') : ''} ${(r.keywords || [r.keyword]).join(' ')}`
      .toLowerCase()
      .includes(q.toLowerCase()),
  ).sort((a, b) =>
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
  );
  const materialPage = usePagination(shown, JSON.stringify([q, tab, source, sort]));

  const filteredExcluded = excludedRows.filter((r) =>
    `${r.title} ${r.body || ''} ${authors.find((a) => a.id === r.author_id)?.title || r.author || ''} ${(r.keywords || [r.keyword]).join(' ')}`
      .toLowerCase()
      .includes(excludedQ.toLowerCase()),
  ).sort((a, b) => collectedTime(b) - collectedTime(a));
  const excludedPage = usePagination(filteredExcluded, excludedQ);

  const runPage = usePagination(runs);
  const searchTerms = [...new Set(keywords.split(/[,，、\n]/).map((s) => s.trim()).filter(Boolean))];
  const validKeywords = searchTerms.length >= 1 && searchTerms.length <= 5 &&
    searchTerms.every((term) => Array.from(term).length <= 100);
  const limits = Object.fromEntries(LIMIT_FIELDS.map(({ key }) => [key, Number(limitDrafts[key])])) as Record<LimitKey, number>;
  const invalidLimits = LIMIT_FIELDS.filter(({ key, min, max }) => !/^\d+$/.test(limitDrafts[key].trim()) || limits[key] < min || limits[key] > max);
  const { pages, max_videos: maxVideos, comment_pages: commentPages } = limits;
  const effectivePerWord = Math.max(1, Math.min(maxVideos, Math.ceil(maxVideos / Math.max(1, searchTerms.length))));
  const maxWorksPerPlatform = Math.min(maxVideos, effectivePerWord * Math.max(1, searchTerms.length));
  const budgetExhausted =
    service.today_calls != null
    && service.daily_budget != null
    && Number(service.today_calls) >= Number(service.daily_budget);
  const remainingBudget =
    service.today_calls != null && service.daily_budget != null
      ? Math.max(0, Number(service.daily_budget) - Number(service.today_calls))
      : null;
  const estimate = invalidLimits.length || !validKeywords || !platforms.length ? null :
    searchTerms.length * pages * platforms.length + maxWorksPerPlatform * (
      commentPages * platforms.length + Number(platforms.includes('wechat_channels')) +
      Number(platforms.includes('douyin')) + Number(platforms.includes('xiaohongshu'))
    );

  function buildSearchOptionsFor(kwString: string) {
    const terms = [...new Set(kwString.split(/[,，、\n]/).map((s) => s.trim()).filter(Boolean))];
    if (invalidLimits.length) {
      setAdvanced(true);
      setShowLimitErrors(true);
      const { key } = invalidLimits[0];
      requestAnimationFrame(() => document.getElementById('topic-limit-' + key)?.focus());
      return null;
    }
    if (!platforms.length) {
      c.notify('请至少选择一个搜索平台');
      return null;
    }
    if (terms.length < 1 || terms.length > 5 || terms.some((term) => Array.from(term).length > 100)) {
      c.notify('请填写 1 至 5 个关键词，每个最多 100 字');
      return null;
    }
    setShowLimitErrors(false);
    const perWord = Math.max(1, Math.min(maxVideos, Math.ceil(maxVideos / Math.max(1, terms.length))));
    return {
      platforms,
      keywords: kwString,
      pages,
      per_word_limit: perWord,
      max_videos: maxVideos,
      comment_pages: commentPages,
      enrich_authors: true,
      sort_type: '0',
      publish_time: publishTime,
    };
  }

  async function triggerSearch(kwString: string, autoRun: boolean) {
    setKeywords(kwString);
    requestAnimationFrame(() => {
      searchCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      keywordInputRef.current?.focus();
    });
    if (!autoRun) {
      c.notify('已将选题关键词填入搜索框，可调整平台或时间后点击「搜索并自动入库」');
      return;
    }
    if (!serviceLoaded) {
      c.notify('已填入选题关键词；采集服务状态正在读取，请稍后点击搜索');
      return;
    }
    if (!service.enabled || !service.configured) {
      c.notify('已填入选题关键词；采集服务尚未启用，请管理员检查系统设置');
      return;
    }
    if (budgetExhausted) {
      c.notify(`当前账号今日采集次数已用满（${count(service.today_calls)}/${count(service.daily_budget)} 次），明日 00:00（北京时间）自动重置或联系管理员调高配额`);
      return;
    }
    const options = buildSearchOptionsFor(kwString);
    if (!options) return;
    setBusy(true);
    try {
      await c.run(() => post('/collection/search', options), '已按评论选题关键词提交素材再搜索任务');
      setPulse((v) => v + 1);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!c.initialSearch || !c.initialSearch.keywords) return;
    if (handledSearchNonceRef.current === c.initialSearch.nonce) return;
    if (c.initialSearch.autoRun && service.configured == null) return;
    handledSearchNonceRef.current = c.initialSearch.nonce;
    const req = c.initialSearch;
    c.onConsumeInitialSearch?.();
    void triggerSearch(req.keywords, req.autoRun);
  }, [c.initialSearch, service.configured, service.enabled]);

  async function collect(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (budgetExhausted) {
      c.notify(`当前账号今日采集次数已用满（${count(service.today_calls)}/${count(service.daily_budget)} 次），明日 00:00（北京时间）自动重置，或联系管理员调高每日配额`);
      return;
    }
    const options = buildSearchOptionsFor(keywords);
    if (!options) return;
    setBusy(true);
    try {
      await c.run(() => post('/collection/search', options), '搜索任务已提交，视频入库后将自动排队转写');
    } finally {
      setBusy(false);
    }
  }

  const missingFollowerAuthors = (() => {
    const seen = new Set<string>();
    const list: Row[] = [];
    for (const r of activeRows) {
      if (!r.author_id || seen.has(r.author_id)) continue;
      const a = authors.find((item) => item.id === r.author_id);
      if (!a) continue;
      const plat = String(a.platform || sourcePlatform(r));
      if ((plat === '抖音' || plat === '小红书') && authorMissingFollowers(a, plat) && canRefreshAuthorProfile(a)) {
        seen.add(a.id);
        list.push(a);
      }
    }
    return list;
  })();

  function showQuotaAlert(actionName: string) {
    const usage = service.today_calls != null && service.daily_budget != null
      ? `（今日已用 ${count(service.today_calls)} / ${count(service.daily_budget)} 次）`
      : '';
    setQuotaAlert({
      title: '当日请求额度已经用完',
      detail: `当日请求额度已经用完，请明日再试${usage}。「${actionName}」与「关键词采集」共用同一套每日采集次数限制，明日 00:00（北京时间）自动重置。`,
    });
  }

  async function handleRefreshAuthorFollowers(materialId: string, authorRow: Row) {
    if (rowActionBusy || backfillingFollowers) return;
    if (budgetExhausted) {
      showQuotaAlert('刷新博主粉丝数');
      return;
    }
    setRowActionBusy({
      id: materialId,
      action: 'refresh-author',
      label: `正在获取博主「${authorRow.title}」最新粉丝数，请稍等…`,
    });
    try {
      const res = await post(`/authors/${authorRow.id}/refresh-profile`, {});
      c.notify(res?.notice || `已刷新博主「${authorRow.title}」粉丝数`);
      setPulse((v) => v + 1);
      setBudgetPulse((v) => v + 1);
    } catch (err) {
      const msg = err instanceof Error ? err.message : '刷新粉丝数失败，请稍后重试';
      if (msg.includes('已用满') || msg.includes('额度')) {
        setBudgetPulse((v) => v + 1);
        showQuotaAlert('刷新博主粉丝数');
      } else {
        c.notify(msg);
      }
    } finally {
      setRowActionBusy(null);
    }
  }

  async function handleBackfillFollowers() {
    if (rowActionBusy || backfillingFollowers || !missingFollowerAuthors.length) return;
    if (budgetExhausted) {
      showQuotaAlert('补全缺失粉丝数');
      return;
    }
    setBackfillingFollowers(true);
    try {
      const res = await post('/authors/backfill-followers', {
        limit: Math.min(20, missingFollowerAuthors.length),
        platform: source === 'all' ? null : source,
        include_channels: source === '视频号',
      });
      c.notify(res?.notice || '已完成博主粉丝数补全');
      setPulse((v) => v + 1);
      setBudgetPulse((v) => v + 1);
    } catch (err) {
      const msg = err instanceof Error ? err.message : '批量补全粉丝数失败，请稍后重试';
      if (msg.includes('已用满') || msg.includes('额度')) {
        setBudgetPulse((v) => v + 1);
        showQuotaAlert('补全缺失粉丝数');
      } else {
        c.notify(msg);
      }
    } finally {
      setBackfillingFollowers(false);
    }
  }

  async function handleRecollectComments(r: Row) {
    if (rowActionBusy) return;
    if (budgetExhausted) {
      showQuotaAlert('重试采评');
      return;
    }
    setRowActionBusy({ id: r.id, action: 'recollect-comments', label: '正在提交重新采集评论任务，请稍等…' });
    try {
      await post(`/collection/materials/${r.id}/comments`, { pages: 1 });
      c.notify('已提交评论补采任务，入库后将自动刷新');
      setPulse((v) => v + 1);
      setBudgetPulse((v) => v + 1);
    } catch (err) {
      const msg = err instanceof Error ? err.message : '提交重新采集评论失败，请稍后重试';
      if (msg.includes('已用满') || msg.includes('额度')) {
        setBudgetPulse((v) => v + 1);
        showQuotaAlert('重试采评');
      } else {
        c.notify(msg);
      }
    } finally {
      setRowActionBusy(null);
    }
  }

  return <>
    <div ref={searchCardRef}>
      <Card
        className="topic-search-card"
        title="按关键词找对标内容"
        subtitle="多平台关键词搜索，作品与评论一次入库"
        action={
          <span className={'badge ' + (serviceLoaded && service.enabled && service.configured ? 'good' : '')}>
            {!serviceLoaded
              ? (budgetError ? '状态读取失败' : '状态读取中…')
              : (service.enabled && service.configured ? '已配置服务' : '等待管理员配置')}
          </span>
        }
      >
        <form className="topic-search" onSubmit={collect}>
          <p className="muted">关键词建议：业务词（你提供什么）、客户问题词（客户会问什么）、场景词（何时何地使用）。每次1至5词，以逗号、顿号或换行分隔；英文短语中的空格保留。</p>
          <fieldset className="topic-platforms"><legend>搜索平台（可多选）</legend>{PLATFORMS.map(([id, name]) => <label className="check-row" key={id}><input type="checkbox" checked={platforms.includes(id)} onChange={(e) => setPlatforms((p) => e.target.checked ? [...p, id] : p.filter((x) => x !== id))} />{name}</label>)}</fieldset>
          <div className="topic-search-row">
            <Field label="搜索关键词"><input ref={keywordInputRef} placeholder="多个词用逗号分隔，如：职场沟通，咨询服务" value={keywords} onChange={(e) => setKeywords(e.target.value)} required maxLength={300} /></Field>
            <div className="field publish-time-field" ref={publishMenuRef}>
              <label htmlFor="topic-publish-time-trigger">发布时间</label>
              <button
                id="topic-publish-time-trigger"
                type="button"
                className={'publish-time-trigger' + (publishMenuOpen ? ' is-open' : '')}
                aria-haspopup="listbox"
                aria-expanded={publishMenuOpen}
                data-value={publishTime}
                onClick={() => { setCustomDaysError(''); setPublishMenuOpen((open) => !open); }}
              >
                <span>{publishTimeLabel(publishTime)}</span>
                <ChevronDown size={15} className="publish-time-chevron" />
              </button>
              {publishMenuOpen && (
                <div className="publish-time-menu" role="dialog" aria-label="发布时间选项">
                  <div className="publish-time-options" role="listbox" aria-label="预设发布时间">
                    {PUBLISH_TIME_PRESETS.map((opt) => {
                      const selected = publishTime === opt.value;
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          role="option"
                          aria-selected={selected}
                          className={'publish-time-option' + (selected ? ' is-selected' : '')}
                          onClick={() => { setPublishTime(opt.value); setCustomDaysError(''); setPublishMenuOpen(false); }}
                        >
                          <span>{opt.label}</span>
                          {selected && <Check size={14} />}
                        </button>
                      );
                    })}
                  </div>
                  <div className="publish-time-custom">
                    <span className="publish-time-custom-label">自定义天数</span>
                    <div className="publish-time-custom-row">
                      <input
                        type="text"
                        inputMode="numeric"
                        aria-label="自定义发布天数"
                        placeholder="1–365"
                        value={customDaysDraft}
                        onChange={(e) => { setCustomDaysDraft(e.target.value); if (customDaysError) setCustomDaysError(''); }}
                        onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); applyCustomPublishDays(); } }}
                      />
                      <span className="publish-time-custom-unit">天内</span>
                      <button type="button" className="publish-time-apply" onClick={applyCustomPublishDays}>确定</button>
                    </div>
                    {customDaysError && <small className="error-text" role="alert">{customDaysError}</small>}
                  </div>
                </div>
              )}
            </div>
          </div>
          {publishTimeHelp(publishTime) && <p className="muted topic-help">{publishTimeHelp(publishTime)}</p>}
          <button type="button" className="text-button topic-advanced-button" onClick={() => setAdvanced(!advanced)} aria-expanded={advanced} aria-controls="topic-options"><SlidersHorizontal size={14} />采集范围{advanced ? ' · 收起' : ' · 展开'}</button>
          {showLimitErrors && invalidLimits.length > 0 && <p className="error-text" role="alert">请检查采集范围中的数字。</p>}
          <div id="topic-options" className={'topic-options ' + (!advanced ? 'is-collapsed' : '')}>
            {LIMIT_FIELDS.map((field) => {
              const { key, label, min, max, tip } = field;
              const id = 'topic-limit-' + key;
              const invalid = invalidLimits.includes(field);
              return <div key={key} className="field topic-limit-field">
                <div className="topic-field-label-row">
                  <label htmlFor={id}>{label}</label>
                  <span className="topic-field-tip-wrap" tabIndex={0} data-tip-for={key} aria-label="查看说明">
                    <HelpCircle size={14} className="topic-field-tip-icon" />
                    <span className="topic-field-tip-pop" role="tooltip">{tip}</span>
                  </span>
                </div>
                <input id={id} name={key} type="text" inputMode="numeric" aria-label={label} aria-describedby={id + '-range'}
                  aria-invalid={showLimitErrors && invalid || undefined}
                  value={limitDrafts[key]}
                  onChange={(e) => { const value = e.target.value; setLimitDrafts((drafts) => ({ ...drafts, [key]: value })); }}
                  onBlur={() => {
                    const normalized = String(limits[key]);
                    if (!invalid && normalized !== limitDrafts[key]) setLimitDrafts((drafts) => ({ ...drafts, [key]: normalized }));
                  }}
                />
                <small id={id + '-range'} className={showLimitErrors && invalid ? 'error-text' : 'muted'}>整数 {count(min)}–{count(max)}</small>
              </div>;
            })}
          </div>
          <div className="topic-search-footer">
            <div className="topic-search-meta">
              <div className="topic-help" aria-live="polite">
                {service.today_calls != null
                  ? <><strong>采集服务今日已用 {count(service.today_calls)} / {count(service.daily_budget)} 次</strong> <button type="button" className="text-button" onClick={() => openUsageLog(service.budget_date)}>查看调用明细</button></>
                  : budgetError
                    ? <span className="error-text">采集服务状态暂时无法读取（可能正在服务更新或网络波动）。<button type="button" className="text-button" onClick={() => { setBudgetError(false); setBudgetAutoRetries(0); setBudgetPulse((v) => v + 1); }}>立即重试</button></span>
                    : <span className="muted">正在读取采集调用统计…</span>}
                {budgetError && service.today_calls != null && <p className="error-text">调用统计暂时无法刷新，显示上次结果。<button type="button" className="text-button" onClick={() => setBudgetPulse((v) => v + 1)}>重试</button></p>}
                {budgetExhausted && (
                  <p className="error-text" role="alert">
                    今日采集服务调用次数已用满（{count(service.today_calls)} / {count(service.daily_budget)} 次），明日 00:00（北京时间）自动重置或联系管理员调高每日配额。关键词搜索、补采评论与链接导入共享该配额；已入库视频的逐字稿提取与重试不受此限制。
                  </p>
                )}
                {!budgetExhausted && remainingBudget != null && estimate != null && estimate > remainingBudget && (
                  <p className="muted" style={{ color: '#b45309' }}>
                    提示：今日剩余配额 <strong>{count(remainingBudget)}</strong> 次，低于本次预估上限 {count(estimate)} 次；达到配额上限后将自动停止并保留已获取的数据。
                  </p>
                )}
              </div>
              <p className="muted topic-help">
                {invalidLimits.length > 0
                  ? <span className="error-text">调整采集范围后估算调用次数。{invalidLimits.map(({ label, min, max }) => `${label}需为 ${min}–${max} 的整数`).join('，')}。</span>
                  : estimate == null
                    ? '填写 1 至 5 个有效关键词并选择平台后，可查看本次调用上界。'
                    : <>本次采集最多调用 <strong>{count(estimate)}</strong> 次，包括搜索、评论、视频号作品详情及抖音/小红书作者详情（24 小时内已补齐粉丝数的博主不重复计次）。已入库视频的逐字稿提取与重试优先复用本地缓存与视频直链，不占用搜索配额。</>}
              </p>
              <p className="muted topic-help">作品入库后，按系统设置中的作品推荐规则统一计算。</p>
              {serviceLoaded && (!service.configured || !service.enabled) && <p className="muted topic-help">请管理员在系统设置中配置并启用采集服务。{c.me.role === 'admin' && <button type="button" className="text-button" onClick={() => c.go('settings')}>打开系统设置 <ArrowUpRight size={13} /></button>}</p>}
            </div>
            <div className="topic-search-submit">
              <button className="primary" disabled={busy || !serviceLoaded || budgetExhausted || !service.enabled || !service.configured || !platforms.length}><Search size={16} />{!serviceLoaded ? (budgetError ? '状态读取失败' : '读取状态中…') : budgetExhausted ? '今日配额已用满' : busy ? '正在提交…' : '搜索并自动入库'}</button>
            </div>
          </div>
        </form>
      </Card>
    </div>

    <Card
      title="爆款素材"
      subtitle={`当前池内 ${activeRows.length} 条内容 · 筛选后 ${shown.length} 条${pendingCount > 0 ? ` · 另有 ${pendingCount} 条在「待处理素材」` : ''}${excludedRows.length > 0 ? ` · ${excludedRows.length} 条已移至底部不要池` : ''}`}
      action={
        <div className="button-row">
          {missingFollowerAuthors.length > 0 && c.can('authors') && (
            <button
              type="button"
              disabled={Boolean(rowActionBusy) || backfillingFollowers}
              title="批量拉取当前列表中缺失粉丝数的历史博主资料（抖音 / 小红书），按实际调用计入当日采集配额"
              onClick={() => void handleBackfillFollowers()}
            >
              <RefreshCw size={15} className={backfillingFollowers ? 'inline-spin' : undefined} />
              {backfillingFollowers ? '正在补全粉丝数…' : `补全缺失粉丝数（${missingFollowerAuthors.length}）`}
            </button>
          )}
          {pendingCount > 0 && (
            <button type="button" onClick={() => c.go('pending-materials')}>
              前往待处理素材（{pendingCount}）
            </button>
          )}
          <button type="button" disabled={syncingFeishu || !feishuReady} title={feishuReady ? '将当前权限范围内的博主、作品、评论及已提取逐字稿同步到外部多维表' : '请管理员先在系统设置配置并启用同步服务'} onClick={async () => { setSyncingFeishu(true); try { const payload = c.me.role === 'admin' ? { all_scopes: true } : { writable_scopes: true }; await c.run(() => post('/integrations/feishu/sync', payload), isAdmin ? '已提交数据同步任务，可在下方采集与同步记录查看进度' : '已提交数据同步任务，完成后将在右上角消息通知展示结果'); setPulse((value) => value + 1); } finally { setSyncingFeishu(false); } }}>
            <RefreshCw size={15} />{syncingFeishu ? '正在提交…' : '同步数据'}
          </button>
          <button onClick={() => { setLinkInput(''); setModal(true); }}><Plus size={15} />手工新增素材</button>
        </div>
      }
    >
      <div className="toolbar topic-toolbar">
        <div className="tabs">
          {[['all', '全部'], ['recommended', '推荐'], ['candidate', '候选池'], ['rising', '起量'], ['low_fan', '低粉高赞'], ['unknown_time', '时间待核实'], ['available', '可用素材'], ['adopted', '已写稿']].map(([k, t]) => (
            <button key={k} className={tab === k ? 'active' : ''} onClick={() => setTab(k)}>{t}</button>
          ))}
        </div>
        <div className="button-row">
          <select aria-label="素材来源" value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="all">全部平台来源</option>
            {['抖音', '小红书', '视频号', ...Array.from(new Set(activeRows.map(sourcePlatform))).filter((p) => !['抖音', '小红书', '视频号'].includes(p))].map((p) => (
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
            <input aria-label="搜索素材" placeholder={isAdmin ? '搜标题、文案、博主或获取人' : '搜标题、文案或博主'} value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
        </div>
      </div>

      {rowActionBusy && (
        <CartoonLoading compact floating text={rowActionBusy.label} />
      )}
      {backfillingFollowers && (
        <CartoonLoading compact floating text={`正在批量补全历史博主粉丝数（本批最多 ${Math.min(20, missingFollowerAuthors.length)} 位），请稍等…`} />
      )}
      {(active || processingTranscripts) && <CartoonLoading compact text={active ? '搜索任务正在后台执行，内容与评论将自动刷新，请稍等…' : '逐字稿正在后台提取与同步，选为对标素材后可在「待处理素材」查看详情，请稍等…'} />}
      {materialsError && !rows.length && <div className="button-row"><p className="error-text" role="alert">素材列表读取失败：{materialsError}</p><button type="button" onClick={reloadMaterials}>重新加载</button></div>}
      {materialsLoading && !rows.length ? <CartoonLoading text="正在加载爆款素材，请稍等…" /> : shown.length ? <div className="table-scroll"><table className="topics-table"><thead><tr><th>素材 / 来源博主</th>{isAdmin && <th>获取人</th>}<th>发布时间</th><th>互动数据</th><th>爆款指标</th><th>操作</th></tr></thead><tbody>{materialPage.items.map((r) => {
        const a = authors.find((item) => item.id === r.author_id), d = r.discovery || {};
        const viral = describeViral(r, d);
        const sourceKeyword = r.keywords?.join('、') || r.keyword;
        const transcript = transcriptLabel(r);
        const transcriptIncomplete = r.transcript_status && ['failed', 'queued', 'running'].includes(r.transcript_status);
        const synced = r.transcript_feishu_status
          ? r.transcript_feishu_status === 'synced'
          : (!transcriptIncomplete && !!r.feishu_synced_at);
        const syncStateLabel = synced
          ? '已同步'
          : r.transcript_feishu_status === 'pending'
            ? '同步中'
            : r.transcript_feishu_status === 'failed'
              ? '同步失败'
              : r.transcript_feishu_status === 'conflict'
                ? '同步冲突'
                : transcriptIncomplete && r.feishu_synced_at
                  ? '作品信息已同步'
                  : '未同步';
        const syncStateError = r.transcript_feishu_status === 'failed' || r.transcript_feishu_status === 'conflict';
        const canRetryTranscriptFeishu = !r.read_only && feishuReady && r.transcript_status === 'completed'
          && r.transcript_feishu_status && !['synced', 'pending'].includes(r.transcript_feishu_status);
        const leadCount = Number(r.lead_count ?? r.collected_comments ?? 0);
        const isRowBusy = rowActionBusy?.id === r.id;
        const platName = sourcePlatform(r);
        const missingFans = authorMissingFollowers(a, platName);
        const followersDisplay = missingFans ? '—' : count(a?.followers);
        const canRefreshFans = Boolean(a && missingFans && canRefreshAuthorProfile(a));
        const followersHint =
          missingFans
            ? (a?.followers_unavailable_reason
              || (platName === '小红书'
                ? '历史采集未拉取小红书博主详情，点击右侧「刷新」或顶部「补全缺失粉丝数」可立即补全'
                : platName === '视频号'
                  ? '微信视频号默认搜索不返回粉丝数，可点击右侧「刷新」尝试获取（部分账号未公开）'
                  : '历史采集或当日配额耗尽时未补齐抖音作者详情，点击右侧「刷新」或顶部「补全缺失粉丝数」可立即补全'))
            : '';
        return <tr key={r.id} className={isRowBusy ? 'is-row-busy' : undefined}>
          <td><div className="topic-material"><div className="topic-cover">{r.cover ? <img src={r.cover} loading="lazy" referrerPolicy="no-referrer" alt="作品封面" onError={(e) => { e.currentTarget.style.display = 'none'; }} /> : <span>素材</span>}</div><div><strong className="table-title">{r.title}</strong><small><span className="badge">{platName}</span> <button className="text-button" onClick={() => c.go('authors')}>{a?.title || r.author || '未记录作者'}</button> · <span title={followersHint}>粉丝 {followersDisplay}</span>{canRefreshFans && a && <> <button type="button" className="text-button" style={{ fontSize: 11, padding: '0 2px' }} disabled={Boolean(rowActionBusy) || backfillingFollowers} title="立即获取该博主实时粉丝数（消耗 1 次当日采集配额）" onClick={() => void handleRefreshAuthorFollowers(r.id, a)}>{isRowBusy && rowActionBusy?.action === 'refresh-author' ? '刷新中…' : '刷新'}</button></>} · <span title={r.duration != null && Number(r.duration) > 0 ? `原视频时长约 ${Math.round(Number(r.duration))} 秒` : '暂无视频时长信息'}>{formatDuration(r.duration)}</span></small><small>
            来源词：{sourceKeyword ? <mark className="topic-source-keyword">{sourceKeyword}</mark> : (r.legacy_source ? '保险行业历史存档' : '手工录入')}
          </small><div className="button-row">{r.source?.startsWith('https://') && <a href={r.source} target="_blank" rel="noreferrer">看原内容 <ExternalLink size={12} /></a>}<Badge value={r.status} /></div></div></div></td>
          {isAdmin && <td className="topic-collector"><strong>{r.collector_name || '—'}</strong></td>}
          <td>{date(r.published_at)}<small>采集：{r.collected_at ? fmt(r.collected_at) : r.legacy_source ? '历史存档（采集时间未知）' : '手工记录'}</small></td>
          <td>
            <div className="topic-metrics">
              <strong>赞 {count(r.likes)} · 评 {count(r.comments_count)}</strong>
              <small>藏 {count(r.collects)} · 转 {count(r.shares)} · 播 {count(r.plays)}</small>
              <div className="topic-comment-sub">
                <small className={r.comments_status === 'failed' ? 'error-text' : 'muted'} title={r.comments_error || ''}>
                  已入库评论 {r.collected_comments || 0} 条 · {commentLabel(r)}
                </small>
                <div className="button-row" style={{ gap: 8 }}>
                  <button
                    type="button"
                    className="text-button topic-leads-toggle"
                    onClick={() => setLeadsMaterial(r)}
                  >
                    <MessageSquareText size={13} />
                    <span>查看客户线索</span>
                    {leadCount > 0 && <span className="topic-leads-count">{leadCount}</span>}
                  </button>
                  {r.comments_status === 'failed' && !r.read_only && r.platform_id && (
                    <button
                      type="button"
                      className="text-button"
                      disabled={Boolean(rowActionBusy)}
                      title={
                        budgetExhausted
                          ? '当日请求额度已经用完，请明日再试（与关键词采集共用每日次数限制）'
                          : '消耗 1 次采集配额补采该作品评论（与关键词采集共用每日次数限制）'
                      }
                      onClick={() => void handleRecollectComments(r)}
                    >
                      重试采评
                    </button>
                  )}
                </div>
              </div>
            </div>
          </td>
          <td>
            <div className="viral-cell">
              <div className="viral-head">
                <span className={`viral-verdict tone-${viral.tone}`}>{viral.verdict}</span>
                {d.excluded_reason && <span className="badge">{d.excluded_reason}</span>}
              </div>
              <div className="viral-reasons">
                {viral.reasons.length > 0 ? viral.reasons.map((item) => (
                  <div className="viral-reason-row" key={item.key}>
                    <span className="viral-tag">{item.tag}</span>
                    <span className="viral-why">{item.why}</span>
                  </div>
                )) : <small className="muted">{viral.noHitText}</small>}
              </div>
              <div className="viral-metrics-inline">
                <span>倍数 <strong>{d.multiplier != null ? `${d.multiplier.toFixed(1)}倍` : '待补样本'}</strong></span>
                <span>评赞比 <strong>{d.comment_ratio != null ? `${(d.comment_ratio * 100).toFixed(1)}%` : '—'}</strong></span>
                <span>爆款分 <strong>{d.reference_score != null ? Number(d.reference_score).toFixed(2) : '—'}</strong></span>
              </div>
              <details className="viral-detail">
                <summary>指标明细</summary>
                <small>同博主有效样本 {r.author_sample_count || 0} 条 · 中位赞 {count(r.author_sample_median_likes)} · 分母 {count(d.denominator)}</small>
                <small>点赞档位：{d.like_level || '未知'} · 评赞比档位：{d.comment_ratio_level || '未知'}</small>
                <small>{d.likes_delta != null ? `本轮涨赞 ${d.likes_delta} · 观测间隔 ${Math.round(d.observation_seconds / 60)} 分钟` : '需至少两轮采集快照才可计算涨赞'}</small>
              </details>
            </div>
          </td>
          <td>
            <div className="topic-actions">
              {r.read_only ? (
                <small>共享 · 只读</small>
              ) : (
                <>
                  <button
                    type="button"
                    className="text-button topic-action-pending"
                    disabled={Boolean(rowActionBusy)}
                    onClick={() =>
                      void runRowAction(
                        r.id,
                        'pending',
                        '正在将素材选为对标素材并移入左侧「待处理素材」，请稍等…',
                        () => patch(`/records/materials/${r.id}`, { status: 'pending_rewrite' }),
                        '已选为对标素材，移入左侧「待处理素材」',
                      )
                    }
                  >
                    {isRowBusy && rowActionBusy?.action === 'pending' ? <><Loader2 size={12} className="inline-spin" /> 处理中…</> : '选为对标素材'}
                  </button>
                  <button
                    type="button"
                    className="text-button"
                    disabled={Boolean(rowActionBusy)}
                    onClick={() =>
                      void runRowAction(
                        r.id,
                        'exclude',
                        '正在将该素材移至底部「已标记不要的素材」，请稍等…',
                        () => patch(`/records/materials/${r.id}`, { status: 'excluded' }),
                        '已移至底部「已标记不要的素材」',
                      )
                    }
                  >
                    {isRowBusy && rowActionBusy?.action === 'exclude' ? <><Loader2 size={12} className="inline-spin" /> 处理中…</> : '不要'}
                  </button>
                </>
              )}
              {transcript && (
                <small
                  className={
                    r.transcript_status === 'failed'
                      ? 'error-text'
                      : ['queued', 'running'].includes(r.transcript_status)
                        ? 'transcript-inline-busy'
                        : 'muted'
                  }
                  title={r.transcript_status === 'failed' ? (r.transcript_error || '逐字稿提取失败') : (r.transcript_stage || '')}
                >
                  {['queued', 'running'].includes(r.transcript_status) && <Loader2 size={12} className="inline-spin" />}
                  {transcript}
                </small>
              )}
              {r.transcript_status === 'failed' && !r.read_only && (
                <button
                  type="button"
                  className="text-button"
                  disabled={Boolean(rowActionBusy)}
                  onClick={() =>
                    void runRowAction(
                      r.id,
                      'retry_transcript',
                      '正在重新加入逐字稿提取队列，请稍等…',
                      () => post(`/materials/${r.id}/transcript?background=true`, {}),
                      '已重新加入逐字稿提取队列',
                    )
                  }
                >
                  {isRowBusy && rowActionBusy?.action === 'retry_transcript' ? <><Loader2 size={12} className="inline-spin" /> 提交中…</> : '重试提取'}
                </button>
              )}
              <small className={syncStateError ? 'error-text' : (transcriptIncomplete && r.feishu_synced_at ? 'muted' : undefined)} title={r.transcript_feishu_message || ''}>{syncStateLabel}</small>
              {canRetryTranscriptFeishu && (
                <button
                  type="button"
                  className="text-button"
                  disabled={Boolean(rowActionBusy)}
                  onClick={() =>
                    void runRowAction(
                      r.id,
                      'retry_sync',
                      '正在提交逐字稿同步，请稍等…',
                      () => post(`/materials/${r.id}/transcript/feishu`, {}),
                      '已提交逐字稿同步',
                    )
                  }
                >
                  {isRowBusy && rowActionBusy?.action === 'retry_sync' ? <><Loader2 size={12} className="inline-spin" /> 同步中…</> : '重新同步'}
                </button>
              )}
              {r.transcript_status === 'completed' && c.can('reports') && <button className="text-button" onClick={() => c.go('reports', r.id)}>数据复盘</button>}
            </div>
          </td>
        </tr>;
      })}</tbody></table></div> : <Empty title="暂无符合条件的素材" body="在上方选择平台并搜索关键词，内容和评论会自动入库。" />}
      <Pagination label="爆款素材" state={materialPage} />
      <details className="topic-criteria"><summary>爆款指标怎么算？</summary><DiscoveryRules version={c.version} /></details>
    </Card>

    <Card
      className="topic-excluded-card"
      title={`已标记不要的素材（${excludedRows.length}）`}
      subtitle="在上方点击「不要」的素材将集中存放在此卡片，支持恢复到爆款素材或彻底删除。"
      action={excludedRows.length > 0 ? (
        <div className="search-box">
          <Search size={15} />
          <input
            aria-label="搜索已标记不要的素材"
            placeholder="搜不要的素材标题或博主"
            value={excludedQ}
            onChange={(e) => setExcludedQ(e.target.value)}
          />
        </div>
      ) : undefined}
    >
      {filteredExcluded.length ? (
        <>
          <div className="table-scroll">
            <table className="topics-table excluded-materials-table">
              <thead>
                <tr>
                  <th>素材 / 来源博主</th>
                  <th>发布时间</th>
                  <th>互动数据</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {excludedPage.items.map((r) => {
                  const a = authors.find((item) => item.id === r.author_id);
                  const sourceKeyword = r.keywords?.join('、') || r.keyword;
                  return (
                    <tr key={r.id}>
                      <td>
                        <div className="topic-material">
                          <div className="topic-cover">
                            {r.cover ? <img src={r.cover} loading="lazy" referrerPolicy="no-referrer" alt="作品封面" onError={(e) => { e.currentTarget.style.display = 'none'; }} /> : <span>素材</span>}
                          </div>
                          <div>
                            <strong className="table-title">{r.title}</strong>
                            <small>
                              <span className="badge">{sourcePlatform(r)}</span> {a?.title || r.author || '未记录作者'}
                              {sourceKeyword ? <> · 来源词：<mark className="topic-source-keyword">{sourceKeyword}</mark></> : null}
                            </small>
                            <div className="button-row">
                              {r.source?.startsWith('https://') && <a href={r.source} target="_blank" rel="noreferrer">看原内容 <ExternalLink size={12} /></a>}
                              <Badge value="excluded" />
                            </div>
                          </div>
                        </div>
                      </td>
                      <td>
                        {date(r.published_at)}
                        <small>采集：{r.collected_at ? fmt(r.collected_at) : '手工记录'}</small>
                      </td>
                      <td>
                        <div className="topic-metrics">
                          <strong>赞 {count(r.likes)} · 评 {count(r.comments_count)}</strong>
                          <small>藏 {count(r.collects)} · 转 {count(r.shares)}</small>
                        </div>
                      </td>
                      <td>
                        <div className="topic-actions">
                          {r.read_only ? (
                            <small>共享 · 只读</small>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="text-button"
                                disabled={Boolean(rowActionBusy)}
                                onClick={() =>
                                  void runRowAction(
                                    r.id,
                                    'restore',
                                    '正在恢复素材到爆款素材列表，请稍等…',
                                    () => patch(`/records/materials/${r.id}`, { status: 'new' }),
                                    '已恢复到爆款素材列表',
                                  )
                                }
                              >
                                {rowActionBusy?.id === r.id && rowActionBusy?.action === 'restore' ? <><Loader2 size={12} className="inline-spin" /> 恢复中…</> : <><RotateCcw size={12} /> 恢复到爆款素材</>}
                              </button>
                              <button
                                type="button"
                                className="text-button error-text"
                                disabled={Boolean(rowActionBusy)}
                                onClick={() => {
                                  if (!window.confirm(`确定彻底移除「${r.title}」吗？`)) return;
                                  void runRowAction(
                                    r.id,
                                    'delete',
                                    '正在移除该素材，请稍等…',
                                    () => api(`/records/materials/${r.id}`, { method: 'DELETE' }),
                                    '已移除该素材',
                                  );
                                }}
                              >
                                {rowActionBusy?.id === r.id && rowActionBusy?.action === 'delete' ? <><Loader2 size={12} className="inline-spin" /> 删除中…</> : <><Trash2 size={12} /> 删除</>}
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <Pagination label="已标记不要的素材" state={excludedPage} />
        </>
      ) : (
        <p className="muted excluded-empty-hint">
          {excludedRows.length === 0 ? '暂无已标记「不要」的素材。在上方列表点击「不要」后，素材会自动移至此处存放处理。' : '当前搜索条件下无匹配的不要素材。'}
        </p>
      )}
    </Card>

    {isAdmin && <Card title="采集与同步记录" subtitle="同一任务自动搜索并采集评论；重试会按原范围重新调用并去重，不会无限补采。" action={<button className="icon-button" aria-label="刷新采集记录" onClick={() => setPulse((v) => v + 1)}><RefreshCw size={16} /></button>}>
      {runs.length ? <div className="table-scroll"><table>
        <thead><tr><th>任务 / 范围</th><th>状态</th><th>调用 / 处理</th><th>结果说明</th><th>时间</th></tr></thead>
        <tbody>{runPage.items.map((r) => {
          const isFeishu = r.task === 'feishu_sync';
          const platformNames = isFeishu ? [] : r.options?.material_id
            ? rows.filter((m) => m.id === r.options.material_id).map(sourcePlatform)
            : (r.options?.platforms || ['douyin']).map((p: string) => PLATFORMS.find(([id]) => id === p)?.[1] || p);
          return <tr key={r.id}>
            <td><strong>{isFeishu ? '飞书三表同步' : r.options?.material_id ? '作品评论补采' : r.options?.keywords}</strong><small>{platformNames.join(' · ')}</small></td>
            <td><Badge value={r.status} />{['failed', 'partial'].includes(r.status) && <button className="text-button" onClick={() => c.run(() => post('/collection/retry/' + r.id, {}), '已提交重试任务')}>手动重试</button>}</td>
            <td><span>{isFeishu ? '飞书 API' : 'TikHub'} 已调用 {count(r.calls ?? 0)} 次</span>
              {!isFeishu && r.estimated_calls > 0 && <small>采集预计上界 {count(r.estimated_calls)} 次</small>}
              <small>{isFeishu ? `已同步 ${r.processed || 0} 条` : `${r.materials || 0} 作品 / ${r.authors || 0} 博主 / ${r.comments || 0} 评论处理`}</small>
            </td>
            <td><span className={r.error ? 'error-text' : 'muted'}>{r.error || r.progress || '等待后台执行'}</span>{r.conflict && <details><summary>查看字段差异</summary><pre className="sync-conflict">{JSON.stringify(r.conflict, null, 2)}</pre></details>}{r.sync_run_id && <small>另有数据同步任务</small>}</td>
            <td>{fmt(r.created_at)}</td>
          </tr>;
        })}</tbody>
      </table></div> : <Empty title="暂无采集记录" body="提交后显示搜索和评论入库进度、调用次数与错误。" />}
      <Pagination label="采集与同步记录" state={runPage} />
    </Card>}

    <Notice>评论自动按平台ID去重入库，点击每条素材的「查看客户线索」即可弹窗查看全部回复评论并转为选题（生成关键词再搜索或结合原文章二次改稿）。作品描述不等于语音逐字稿。</Notice>

    {leadsMaterial && (
      <MaterialLeadsModal
        c={c}
        material={leadsMaterial}
        budgetExhausted={serviceLoaded ? budgetExhausted : undefined}
        budgetNotice={
          budgetExhausted
            ? `当日请求额度已经用完，请明日再试（今日已用 ${count(service.today_calls)}/${count(service.daily_budget)} 次）。「重试采评 / 补采评论」与「关键词采集」共用同一套每日采集次数限制，明日 00:00（北京时间）自动重置。`
            : undefined
        }
        onClose={() => setLeadsMaterial(null)}
        onSearchKeywords={(kws, autoRun) => {
          setLeadsMaterial(null);
          void triggerSearch(kws, autoRun);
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
        onClose={() => { setWriting(null); setPulse((value) => value + 1); }}
      />
    )}

    {quotaAlert && (
      <Modal title={quotaAlert.title} onClose={() => setQuotaAlert(null)}>
        <p style={{ margin: '4px 0 12px', fontSize: 15, fontWeight: 600, color: '#b91c1c' }}>
          当日请求额度已经用完，请明日再试。
        </p>
        <p className="muted" style={{ margin: '0 0 16px', lineHeight: 1.6 }}>
          {quotaAlert.detail}
          {isAdmin ? ' 如需今日继续采集，可在系统设置中调高每日配额。' : ' 如需今日继续采集，可联系管理员调高每日配额；已入库视频的逐字稿「重试提取」不受此额度限制。'}
        </p>
        <div className="modal-actions">
          {isAdmin && (
            <button type="button" onClick={() => { setQuotaAlert(null); c.go('settings'); }}>
              打开系统设置 <ArrowUpRight size={13} />
            </button>
          )}
          <button type="button" className="primary" onClick={() => setQuotaAlert(null)}>
            我知道了
          </button>
        </div>
      </Modal>
    )}

    {usageOpen && <Modal title={isAdmin ? '采集服务调用明细（全员）' : '采集服务调用明细（当前账号）'} onClose={() => setUsageOpen(false)}>
      <div className="button-row" style={{ marginBottom: 12, justifyContent: 'space-between', flexWrap: 'wrap' }}>
        <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
          <span>统计日期（北京时间）：</span>
          <input type="date" value={usageDate} onChange={(e) => { setUsageDate(e.target.value); void loadUsageLog(e.target.value); }} />
        </label>
        <button type="button" onClick={() => void loadUsageLog(usageDate)} disabled={usageLoading}><RefreshCw size={14} />刷新明细</button>
      </div>
      <Notice>关键词搜索、评论/博主采集与链接导入计入所属账号当日 100 次采集配额；已入库视频的逐字稿提取与重试优先使用本机转写与视频直链，不占用采集搜索配额。</Notice>
      {usageError && <p className="error-text" role="alert">{usageError}</p>}
      {usageLoading && !usageData ? <CartoonLoading compact text="正在查询调用明细，请稍等…" /> : usageData ? <>
        {usageData.summary?.length ? <div className="table-scroll" style={{ marginTop: 12, marginBottom: 12 }}><table>
          <thead><tr><th>调用用户</th><th>当日已用</th><th>首次调用时间</th><th>最近调用时间</th></tr></thead>
          <tbody>{usageData.summary.map((s: Row, idx: number) => <tr key={s.user_id || idx}>
            <td><strong>{s.user_name}</strong>{s.role && s.role !== 'system' && <small> · {s.role === 'admin' ? '管理员' : s.role === 'leader' ? '团队长' : '成员'}</small>}</td>
            <td><strong>{count(s.calls)}</strong> / {count(s.daily_budget)} 次</td>
            <td>{s.first_call_at ? fmt(s.first_call_at) : '—'}</td>
            <td>{s.last_call_at ? fmt(s.last_call_at) : '—'}</td>
          </tr>)}</tbody>
        </table></div> : <Empty title="该日期暂无调用记录" body="切换上方日期可查看历史调用明细。" />}
        {usageData.items?.length > 0 && <div className="table-scroll"><table>
          <thead><tr><th>时间</th><th>调用人</th><th>接口 / 功能</th><th>关联素材 / 关键词</th><th>次数 / 状态</th></tr></thead>
          <tbody>{usageData.items.map((it: Row, idx: number) => <tr key={`${it.at}-${it.target_id}-${idx}`}>
            <td>{it.at ? fmt(it.at) : '—'}</td>
            <td>{it.user_name}</td>
            <td><strong>{it.feature}</strong>{it.api_path && <small>{it.api_path}</small>}</td>
            <td>{it.target_label || '—'}</td>
            <td><strong>{it.calls > 0 ? `+${it.calls}` : it.calls} 次</strong><small>{it.status}{it.source === 'reconstructed' ? ' · 历史回溯' : ''}</small></td>
          </tr>)}</tbody>
        </table></div>}
      </> : null}
    </Modal>}

    {modal && <Modal title="新增素材" onClose={() => { if (!importingLink) setModal(false); }}>
      <form onSubmit={async (e) => {
        e.preventDefault();
        if (!linkInput.trim() || importingLink) return;
        setImportingLink(true);
        try {
          const res = await c.run(() => post('/materials/import-link', { source: linkInput.trim() }));
          if (res) {
            c.notify(res.notice || '素材已通过来源链接匹配加入');
            setLinkInput('');
            setModal(false);
            setBudgetPulse((v) => v + 1);
          }
        } finally {
          setImportingLink(false);
        }
      }}>
        <p className="muted link-import-hint">粘贴抖音、小红书、视频号或公众号的作品链接或分享口令，点击「加入」后系统将自动搜索匹配并加载标题、正文、作者及互动数据入库（视频作品自动排队提取逐字稿）。</p>
        <Field label="来源链接">
          <textarea
            name="source"
            required
            rows={3}
            disabled={importingLink}
            value={linkInput}
            onChange={(e) => setLinkInput(e.target.value)}
            placeholder="粘贴作品链接或完整分享口令，例如：https://v.douyin.com/... 或 https://www.xiaohongshu.com/explore/..."
          />
        </Field>
        {detectLinkPlatform(linkInput) && (
          <div className="link-detect-row">
            <span className="link-detect-badge"><Link2 size={12} /> 已识别来源：{detectLinkPlatform(linkInput)}</span>
          </div>
        )}
        {importingLink && <CartoonLoading compact text="正在识别来源链接并加载匹配素材内容，请稍等…" />}
        <div className="modal-actions">
          <button type="button" disabled={importingLink} onClick={() => setModal(false)}>取消</button>
          <button className="primary" type="submit" disabled={importingLink || !linkInput.trim()}>{importingLink ? '正在匹配加入…' : '加入'}</button>
        </div>
      </form>
      <details className="manual-fallback-details">
        <summary>没有来源链接？展开手工填写</summary>
        <form onSubmit={(e) => { e.preventDefault(); const data = Object.fromEntries(new FormData(e.currentTarget)); c.run(async () => { await post('/records/materials', data); setModal(false); }, '素材已保存'); }}>
          <Field label="标题"><input name="title" required disabled={importingLink} /></Field>
          <Field label="正文 / 原话"><textarea name="body" rows={4} disabled={importingLink} /></Field>
          <Field label="作者"><input name="author" disabled={importingLink} /></Field>
          <Field label="来源平台"><select name="platform" disabled={importingLink}><option>抖音</option><option>小红书</option><option>视频号</option><option>公众号</option><option>其他</option></select></Field>
          <Field label="来源链接（可选）"><input name="source" disabled={importingLink} /></Field>
          <div className="modal-actions"><button type="submit" disabled={importingLink}>手工保存素材</button></div>
        </form>
      </details>
    </Modal>}
  </>;
}
