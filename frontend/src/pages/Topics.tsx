import { Pagination, usePagination } from "../components/Pagination";
import DiscoveryRules from './DiscoveryRules';
import MaterialLeadsModal from './MaterialLeadsModal';
import MaterialSourceModal from './MaterialSourceModal';
import MaterialWriterDialog, { type WriterPreference } from './MaterialWriterDialog';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  Search, Plus, ExternalLink, RefreshCw, ArrowUpRight, SlidersHorizontal,
  Link2, ChevronDown, Check, HelpCircle, MessageSquareText, RotateCcw, Trash2, Loader2, Sparkles,
} from 'lucide-react';
import { api, post, patch, type Row } from '../api';
import { Card, Field, Notice, Badge, Empty, Modal, fmt } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import ImageLightbox, { type LightboxImage } from '../components/ImageLightbox';
import { type Ctx, useRows, useRowsState } from '../context';
import {
  PLATFORMS,
  authorMissingFollowers,
  canOpenMaterialReport,
  canRefreshAuthorProfile,
  collectedTime,
  compareViral,
  count,
  describePublishedAge,
  describeViral,
  formatDuration,
  getMaterialImageCount,
  isManualMaterial,
  manualAuthorDisplay,
  openMaterialImageLightbox,
  platformBadgeClass,
  resolveMaterialCoverSrc,
  scrollMaterialRowIntoView,
  shouldPreviewSourceInModal,
  sourcePlatform,
  transcriptLabel,
  transcriptSynced,
  transcriptSyncTime,
} from './materialHelpers';

const DEFAULT_PLATFORMS = ['douyin', 'xiaohongshu', 'wechat_channels'];
const DEFAULT_PUBLISH_TIME = '180';
const PUBLISH_TIME_PRESETS = [
  { value: '0', label: '时间不限' },
  { value: '30', label: '最近一个月' },
  { value: '90', label: '最近三个月' },
  { value: '180', label: '最近半年' },
] as const;
const NATIVE_PUBLISH_TIMES = new Set(['0', '180']);
function publishTimeLabel(value: string) {
  const preset = PUBLISH_TIME_PRESETS.find((item) => item.value === value);
  return preset ? preset.label : `最近 ${value} 天`;
}
function publishTimeHelp(value: string, douyinMode: string) {
  if (value === '180' && douyinMode === 'low_fan_v3') {
    return '抖音「官方低粉爆款直搜」接口原生仅支持近 30 天或不限，选「最近半年」时按不限时间拉取后自动精准筛选最近 180 天内发布的作品。';
  }
  if (value === '30') {
    return douyinMode === 'low_fan_v3'
      ? '抖音「官方低粉爆款」原生支持近 30 天筛选；其他平台按最近半年拉取后自动精准截断近 30 天。'
      : '平台按最近半年拉取后，自动精准筛选最近 30 天内发布的作品（常青爆款建议选「最近三个月」或「最近半年」）。';
  }
  if (value === '90') {
    return '平台按最近半年拉取后，自动精准筛选最近 90 天（三个月）内发布的作品。';
  }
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
    tip: '每页约 10–20 条；抖音「官方低粉爆款直搜」固定消耗 1 次不翻页',
  },
  {
    key: 'max_videos',
    label: '每平台最多采集作品数',
    min: 1,
    max: 20,
    initial: 5,
    tip: '控制本次在每个平台总共最多入库的作品数量（1–20 条，默认 5 条）。输入多个关键词时，系统自动均分名额并跨词去重。',
  },
  {
    key: 'comment_limit',
    label: '每作品最多采评条数',
    min: 0,
    max: 100,
    initial: 20,
    tip: '填 0 表示搜索时暂不采评（最省额度，可先筛爆款再一键批量补采）；大于 0 时按分页拉取，约每 15–20 条评论消耗 1 次调用，采满目标条数即停。',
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

const KNOWN_PRODUCT_KEYWORDS = [
  '尊享e生', '众民保', '蓝医保', '好医保', '金医保', '长相安', '星相守',
  'e生保', '微医保', '医保加', '医享无忧', '超越保', '心医保',
  '超级玛丽', '达尔文', '守卫者', '小青龙', '大黄蜂', '青云卫', '慧馨安',
  '大护甲', '小蜜蜂', '定海柱', '大麦', '岁岁享', '星海赢家', '快享福',
  '福满佳', '一生中意', '鑫玺越', '普惠e生', '水滴保',
];

function looksLikeProductKeyword(raw: string): boolean {
  const terms = raw.split(/[,，、\n]+/).map((s) => s.trim()).filter(Boolean);
  return terms.some((t) => {
    const low = t.toLowerCase();
    if (KNOWN_PRODUCT_KEYWORDS.some((p) => low.includes(p.toLowerCase()))) return true;
    const hasCjk = /[\u4e00-\u9fff]/.test(t);
    const hasMixedProductCode = /[a-z]/i.test(t) || /(?:20\d{2}版?|\d+号|plus|pro|max|升级版)$/i.test(t);
    return hasCjk && hasMixedProductCode && t.length <= 20;
  });
}

type PlatformSuggestionItem = { term: string; platforms: string[] };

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
    initialMaterialId?: string;
    onConsumeInitialMaterial?: () => void;
  },
) {
  const [pulse, setPulse] = useState(0),
    [service, setService] = useState<Row>({}),
    [keywords, setKeywords] = useState(''),
    [advanced, setAdvanced] = useState(false),
    [busy, setBusy] = useState(false),
    [platforms, setPlatforms] = useState(DEFAULT_PLATFORMS),
    [limitDrafts, setLimitDrafts] = useState(DEFAULT_LIMITS),
    [showLimitErrors, setShowLimitErrors] = useState(false),
    [publishTime, setPublishTime] = useState(DEFAULT_PUBLISH_TIME),
    [sortType, setSortType] = useState<'0' | '1' | '2' | 'comment' | 'collect'>('0'),
    [douyinSearchMode, setDouyinSearchMode] = useState<'video' | 'low_fan_v3' | 'general'>('general'),
    [douyinLabelType, setDouyinLabelType] = useState<'0' | '1' | '2' | '3' | '4'>('1'),
    [durationFilter, setDurationFilter] = useState<'all' | 'short' | 'medium' | 'long'>('all'),
    [lowFanOnly, setLowFanOnly] = useState(true),
    [platformSuggestions, setPlatformSuggestions] = useState<PlatformSuggestionItem[]>([]),
    [suggestSources, setSuggestSources] = useState<string[]>([]),
    [calibrateRationale, setCalibrateRationale] = useState(''),
    [calibratedProductQuery, setCalibratedProductQuery] = useState(false),
    [publishMenuOpen, setPublishMenuOpen] = useState(false),
    [sourcePreviewMat, setSourcePreviewMat] = useState<Row | null>(null),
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
    [importingLink, setImportingLink] = useState(false),
    [dismissedSearchRunId, setDismissedSearchRunId] = useState(''),
    [personaCtx, setPersonaCtx] = useState<Row | null>(null),
    [personaExcludeText, setPersonaExcludeText] = useState(''),
    [personaExcludeTouched, setPersonaExcludeTouched] = useState(false),
    [calibratingPersona, setCalibratingPersona] = useState(false),
    [editingExcludeModal, setEditingExcludeModal] = useState(false),
    [excludeDraft, setExcludeDraft] = useState(''),
    [zoomCover, setZoomCover] = useState<LightboxImage | null>(null);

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
  const activeRows = rows.filter(
    (r) =>
      r.status !== 'excluded'
      && r.status !== 'pending_rewrite'
      && r.status !== 'adopted'
      && !Number(r.draft_count || 0),
  );
  const excludedRows = rows.filter((r) => r.status === 'excluded');
  const pendingCount = rows.filter(
    (r) => r.status === 'pending_rewrite' && !Number(r.draft_count || 0),
  ).length;
  const generatedCount = rows.filter(
    (r) => r.status !== 'excluded' && (r.status === 'adopted' || Number(r.draft_count || 0) > 0),
  ).length;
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

  useEffect(() => {
    let activeReq = true;
    api<Row>('/collection/persona-context', { cache: 'no-store' })
      .then((res) => {
        if (!activeReq) return;
        setPersonaCtx(res);
        if (!personaExcludeTouched && Array.isArray(res?.default_exclude_terms)) {
          setPersonaExcludeText(res.default_exclude_terms.join('，'));
        }
      })
      .catch(() => {});
    return () => {
      activeReq = false;
    };
  }, [c.version]);

  async function handleCalibrateWithPersona() {
    const seed = keywords.trim() || String(personaCtx?.industry || '').trim();
    if (!seed) {
      c.notify('请先输入一个想搜索的关键词，再点击按关键词联想校准');
      keywordInputRef.current?.focus();
      return;
    }
    setCalibratingPersona(true);
    try {
      const res = await post('/collection/persona-calibrate', {
        keywords: seed,
        include_platform_suggest: true,
        platforms,
      });
      const sug: string[] = Array.isArray(res?.suggested_keywords)
        ? res.suggested_keywords.map((s: any) => String(s || '').trim()).filter(Boolean)
        : [];
      const exc: string[] = Array.isArray(res?.exclude_terms)
        ? res.exclude_terms.map((s: any) => String(s || '').trim()).filter(Boolean)
        : [];
      const platSugs: PlatformSuggestionItem[] = Array.isArray(res?.platform_suggestions)
        ? res.platform_suggestions
            .filter((item: any) => item && typeof item.term === 'string' && item.term.trim())
            .map((item: any) => ({
              term: String(item.term).trim(),
              platforms: Array.isArray(item.platforms) ? item.platforms.map((p: any) => String(p)) : [],
            }))
        : [];
      const sources: string[] = Array.isArray(res?.suggest_sources)
        ? res.suggest_sources.map((s: any) => String(s || '').trim()).filter(Boolean)
        : [];
      setPlatformSuggestions(platSugs);
      setSuggestSources(sources);
      setCalibrateRationale(String(res?.rationale || '').trim());
      setCalibratedProductQuery(Boolean(res?.is_product_query));
      if (sources.length) {
        setBudgetPulse((v) => v + 1);
      }
      if (sug.length) {
        setKeywords(sug.join('，'));
      }
      if (exc.length && !personaExcludeTouched) {
        setPersonaExcludeText(exc.join('，'));
      }
      const sourceText = sources.length ? `（已融合${sources.join('/')}实时热词）` : '';
      c.notify(
        sug.length
          ? `已联想校准并填充 ${sug.length} 个推荐搜索词${sourceText}`
          : '已完成关键词联想校准',
      );
      keywordInputRef.current?.focus();
    } catch (err) {
      c.notify(err instanceof Error ? err.message : '关键词联想校准失败，请稍后重试');
    } finally {
      setCalibratingPersona(false);
    }
  }

  const currentKeywordTerms = keywords
    .split(/[,，、\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  const isProductQueryDetected = calibratedProductQuery || looksLikeProductKeyword(keywords);
  const activeSearchPreset: 'viral' | 'product' = lowFanOnly ? 'viral' : 'product';

  function applySearchPreset(mode: 'viral' | 'product') {
    if (mode === 'product') {
      setLowFanOnly(false);
      setDurationFilter('all');
      setSortType('0');
      setDouyinSearchMode('general');
      setLimitDrafts((prev) => ({ ...prev, pages: '2', max_videos: '10' }));
      c.notify('已切换「具体产品 · 深度找素材」：关闭低粉硬拦截、不限视频时长、每词深挖 2 页 / 10 条');
    } else {
      setLowFanOnly(true);
      setDurationFilter('all');
      setLimitDrafts((prev) => ({ ...prev, pages: '1', max_videos: '5' }));
      c.notify('已切换「泛选题 · 低粉爆款」：优先筛选小号高赞黑马爆款');
    }
  }

  function toggleSuggestionTerm(term: string) {
    const exists = currentKeywordTerms.some((t) => t.toLowerCase() === term.toLowerCase());
    if (exists) {
      const next = currentKeywordTerms.filter((t) => t.toLowerCase() !== term.toLowerCase());
      setKeywords(next.join('，'));
      return;
    }
    if (currentKeywordTerms.length >= 5) {
      c.notify('每次最多填写 5 个关键词，可先点掉一个再添加');
      return;
    }
    setKeywords([...currentKeywordTerms, term].join('，'));
  }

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
  const latestSearchRun = runs.find(
    (r) =>
      r.task === 'collection' &&
      r.options?.keywords &&
      (!r.owner_id || r.owner_id === c.me.id),
  );
  const latestSearchFeedback = (() => {
    if (!latestSearchRun || latestSearchRun.id === dismissedSearchRunId) return null;
    const kw = String(latestSearchRun.options?.keywords || '').trim();
    if (!kw) return null;
    if (['queued', 'running'].includes(latestSearchRun.status)) {
      return {
        id: latestSearchRun.id,
        tone: 'info' as const,
        dismissible: false,
        text: `正在检索「${kw}」… ${latestSearchRun.progress || '正在请求平台数据，预计 10–50 秒内完成'}`,
      };
    }
    const ts = Date.parse(latestSearchRun.finished_at || latestSearchRun.created_at || '');
    if (!Number.isFinite(ts) || Date.now() - ts > 15 * 60 * 1000) return null;
    const added = Number(latestSearchRun.materials || 0);
    const kwStats: Row[] = Array.isArray(latestSearchRun.keyword_stats) ? latestSearchRun.keyword_stats : [];
    const formatKwSummary = () =>
      kwStats
        .map((st) => {
          const term = String(st.keyword || '');
          const adm = Number(st.admitted || 0);
          const rawN = Number(st.raw_fetched || 0);
          const dedupN = Number(st.deduped || 0);
          return `${term}（入库 ${adm}${dedupN > 0 ? `+复用 ${dedupN}` : ''} / 候选 ${rawN}）`;
        })
        .join(' · ');
    const relaxations: Row[] = Array.isArray(latestSearchRun.low_fan_relaxations)
      ? latestSearchRun.low_fan_relaxations
      : [];
    const formatRelaxations = () =>
      relaxations
        .map((rx) => {
          const rRule = rx.effective_rule || {};
          const ruleText = rx.is_fallback
            ? '兜底不限低粉指标'
            : `标准降低 ${rx.relax_pct}%：点赞 ${Number(rRule.min_likes || 0) > 0 ? `≥ ${count(Number(rRule.min_likes))}` : '不限'} · 评论 ${Number(rRule.min_comments || 0) > 0 ? `≥ ${count(Number(rRule.min_comments))}` : '不限'} · 粉丝 ${Number(rRule.max_followers || 0) > 0 ? `≤ ${count(Number(rRule.max_followers))}` : '不限'}${Number(rRule.min_like_fan_ratio || 0) > 0 ? ` · 赞/粉 ≥ ${Number(Number(rRule.min_like_fan_ratio).toFixed(4))}` : ''}`;
          return `${rx.platform}·${rx.keyword} 第 ${rx.round} 轮（${ruleText}）命中 ${rx.admitted} 条`;
        })
        .join('；');
    if (added > 0) {
      if (latestSearchRun.status === 'completed' && relaxations.length > 0) {
        return {
          id: latestSearchRun.id,
          tone: 'info' as const,
          dismissible: true,
          text: `「${kw}」首轮低粉标准未命中，已按默认 20% 阶梯轮循放宽并成功入库 ${added} 条：${formatRelaxations()}`,
        };
      }
      if (latestSearchRun.status === 'completed' && kwStats.length > 1) {
        const rawFetched = Number(latestSearchRun.raw_fetched || 0);
        const byPersona = Number(latestSearchRun.skipped_by_persona || 0);
        const byRel = Number(latestSearchRun.skipped_by_relevance || 0);
        const filteredHint =
          byRel + byPersona > 0
            ? `（已拦截弱相关 ${byRel} 条${byPersona > 0 ? `、人设排除 ${byPersona} 条` : ''}）`
            : '';
        return {
          id: latestSearchRun.id,
          tone: 'info' as const,
          dismissible: true,
          text: `多词逐一检索完成，共拉回 ${rawFetched} 条候选、入库 ${added} 条${filteredHint}：${formatKwSummary()}`,
        };
      }
      return null;
    }
    const errText = String(latestSearchRun.error || '');
    if (latestSearchRun.status === 'failed' && /(超时|连接|网络|未扣费|400|余额不足)/.test(errText)) {
      const runPlatforms: string[] = Array.isArray(latestSearchRun.options?.platforms)
        ? latestSearchRun.options.platforms
        : [];
      const isXhsOnly = runPlatforms.length === 1 && runPlatforms[0] === 'xiaohongshu';
      if (/余额不足/.test(errText)) {
        return {
          id: latestSearchRun.id,
          tone: 'warn' as const,
          dismissible: true,
          text: `「${kw}」${errText}（本次未扣减今日采集配额）。`,
        };
      }
      if (isXhsOnly && /400/.test(errText)) {
        return {
          id: latestSearchRun.id,
          tone: 'warn' as const,
          dismissible: true,
          text: `「${kw}」主采集源（TikHub）小红书搜索接口当前处于上游临时异常（HTTP 400，已自动退回配额、未扣减今日次数）。管理员可在「系统设置 → TikHub / 多源采集」启用 JustOneAPI 或 302.ai 备用采集源自动容灾，或先通过小红书笔记分享链接直接导入素材。`,
        };
      }
      return {
        id: latestSearchRun.id,
        tone: 'warn' as const,
        dismissible: true,
        text: `「${kw}」本次平台响应较慢或上游临时异常，暂未获取到内容，已自动退回本次配额（未扣减今日次数）。${runPlatforms.includes('douyin') ? '建议稍后重试，或切换为「综合排序 + 视频爆款搜」提高获取成功率。' : '建议稍后重试，或联系管理员启用备用采集源自动容灾。'}`,
      };
    }
    if (latestSearchRun.status === 'completed') {
      const rawFetched = Number(latestSearchRun.raw_fetched || 0);
      const byPersona = Number(latestSearchRun.skipped_by_persona || 0);
      const byFilter = Number(latestSearchRun.skipped_by_filter || 0);
      const byTime = Number(latestSearchRun.skipped_by_time || 0);
      const byRel = Number(latestSearchRun.skipped_by_relevance || 0);
      if (rawFetched > 0) {
        const parts: string[] = [];
        if (byPersona > 0) parts.push(`人设精筛过滤 ${byPersona} 条`);
        if (byFilter > 0) parts.push(`互动门槛淘汰 ${byFilter} 条`);
        if (byTime > 0) parts.push(`时间范围淘汰 ${byTime} 条`);
        if (byRel > 0) parts.push(`弱相关过滤 ${byRel} 条`);
        const floorHit = kwStats.some((st) => Boolean(st?.low_fan_floor_exhausted));
        const kwDetail = kwStats.length > 1 ? `｜逐词明细：${formatKwSummary()}` : '';
        return {
          id: latestSearchRun.id,
          tone: 'info' as const,
          dismissible: true,
          text: floorHit
            ? `「${kw}」共拉回 ${rawFetched} 条候选，已按 20% 阶梯放宽至质量底线仍无达标内容（${parts.join(' · ') || '已全部过滤'}）${kwDetail}；低互动内容已拦截，避免污染选题库。可更换更聚焦的关键词、调长发布时间或切换搜索模式后再试。`
            : `「${kw}」共拉回 ${rawFetched} 条候选，但均未通过当前条件（${parts.join(' · ') || '已全部过滤'}）${kwDetail}。可适当调整关键词/排除词、调低点赞/评论门槛或放宽发布时间后再搜。`,
        };
      }
      return {
        id: latestSearchRun.id,
        tone: 'info' as const,
        dismissible: true,
        text: `「${kw}」在当前平台与筛选条件下暂未匹配到内容，建议更换更贴近业务的关键词或切换搜索模式（如综合搜索 / 视频爆款搜）后重试。`,
      };
    }
    return null;
  })();
  const shown = activeRows.filter((r) =>
    (tab === 'all'
      || (tab === 'recommended' && r.discovery?.recommended)
      || (tab === 'candidate' && r.discovery?.candidate)
      || (tab === 'rising' && r.discovery?.rising)
      || (tab === 'low_fan' && r.discovery?.low_fan_hit)
      || (tab === 'unknown_time' && ['unknown', 'future'].includes(r.discovery?.freshness))
      || (tab === 'available' && r.discovery?.available))
    && (source === 'all' || sourcePlatform(r) === source)
    && `${r.title} ${r.body || ''} ${authors.find((a) => a.id === r.author_id)?.title || r.manual_author_label || r.author || ''} ${isAdmin ? (r.collector_name || '') : ''} ${(r.keywords || [r.keyword]).join(' ')}`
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

  const [pendingJumpId, setPendingJumpId] = useState<string | null>(c.initialMaterialId || null);
  const [highlightedRow, setHighlightedRow] = useState<{ id: string; section: 'active' | 'excluded' } | null>(null);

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

  const filteredExcluded = excludedRows.filter((r) =>
    `${r.title} ${r.body || ''} ${authors.find((a) => a.id === r.author_id)?.title || r.manual_author_label || r.author || ''} ${(r.keywords || [r.keyword]).join(' ')}`
      .toLowerCase()
      .includes(excludedQ.toLowerCase()),
  ).sort((a, b) => collectedTime(b) - collectedTime(a));
  const excludedPage = usePagination(filteredExcluded, excludedQ);

  useEffect(() => {
    if (!pendingJumpId) return;
    if (materialsLoading && !materials.length) return;
    const inActive = activeRows.some((r) => r.id === pendingJumpId);
    const inExcluded = excludedRows.some((r) => r.id === pendingJumpId);

    if (inActive) {
      const idx = shown.findIndex((r) => r.id === pendingJumpId);
      if (idx < 0) {
        if (tab !== 'all' || source !== 'all' || q !== '') {
          setTab('all');
          setSource('all');
          setQ('');
        } else {
          setPendingJumpId(null);
          c.onConsumeInitialMaterial?.();
        }
        return;
      }
      const targetPage = Math.floor(idx / materialPage.pageSize) + 1;
      if (materialPage.page !== targetPage) {
        materialPage.goTo(targetPage);
        return;
      }
      const targetId = pendingJumpId;
      setPendingJumpId(null);
      c.onConsumeInitialMaterial?.();
      setHighlightedRow({ id: targetId, section: 'active' });
      scrollMaterialRowIntoView('active', targetId);
      return;
    }

    if (inExcluded) {
      const idx = filteredExcluded.findIndex((r) => r.id === pendingJumpId);
      if (idx < 0) {
        if (excludedQ !== '') {
          setExcludedQ('');
        } else {
          setPendingJumpId(null);
          c.onConsumeInitialMaterial?.();
        }
        return;
      }
      const targetPage = Math.floor(idx / excludedPage.pageSize) + 1;
      if (excludedPage.page !== targetPage) {
        excludedPage.goTo(targetPage);
        return;
      }
      const targetId = pendingJumpId;
      setPendingJumpId(null);
      c.onConsumeInitialMaterial?.();
      setHighlightedRow({ id: targetId, section: 'excluded' });
      scrollMaterialRowIntoView('excluded', targetId);
      return;
    }

    const inPendingPage = rows.some(
      (r) =>
        r.id === pendingJumpId
        && r.status !== 'excluded'
        && (r.status === 'pending_rewrite' || r.status === 'adopted' || Number(r.draft_count || 0) > 0),
    );
    if (inPendingPage) {
      const targetId = pendingJumpId;
      setPendingJumpId(null);
      c.onConsumeInitialMaterial?.();
      c.go('pending-materials', targetId);
      return;
    }

    setPendingJumpId(null);
    c.onConsumeInitialMaterial?.();
  }, [
    pendingJumpId,
    materialsLoading,
    materials.length,
    activeRows,
    excludedRows,
    shown,
    filteredExcluded,
    tab,
    source,
    q,
    excludedQ,
    materialPage.page,
    materialPage.pageSize,
    excludedPage.page,
    excludedPage.pageSize,
  ]);

  const runPage = usePagination(runs);
  const limits = Object.fromEntries(LIMIT_FIELDS.map(({ key }) => [key, Number(limitDrafts[key])])) as Record<LimitKey, number>;
  const invalidLimits = LIMIT_FIELDS.filter(({ key, min, max }) => !/^\d+$/.test(limitDrafts[key].trim()) || limits[key] < min || limits[key] > max);
  const { pages, max_videos: maxVideos, comment_limit: commentLimit } = limits;
  const effectiveCommentPages = commentLimit === 0 ? 0 : Math.min(5, Math.max(1, Math.ceil(commentLimit / 20)));
  const lowFanRules = (service.low_fan_rules || {}) as Record<
    string,
    { min_likes?: number; min_comments?: number; max_followers?: number; min_like_fan_ratio?: number }
  >;
  const lowFanDefaults: Record<string, { min_likes: number; min_comments: number; max_followers: number; min_like_fan_ratio: number }> = {
    douyin: { min_likes: 500, min_comments: 15, max_followers: 30000, min_like_fan_ratio: 0.1 },
    xiaohongshu: { min_likes: 150, min_comments: 10, max_followers: 10000, min_like_fan_ratio: 0.08 },
    wechat_channels: { min_likes: 100, min_comments: 5, max_followers: 20000, min_like_fan_ratio: 0.05 },
  };
  const fmtLowFanLimit = (val: number | undefined, prefix: string, fallback: number) => {
    const n = val == null ? fallback : Number(val);
    return n > 0 ? `${prefix} ${count(n)}` : '不限';
  };
  const fmtLowFanRatio = (val: number | undefined, fallback: number) => {
    const n = val == null ? fallback : Number(val);
    return n > 0 ? `≥ ${Number(n.toFixed(4))}` : '不限';
  };
  const onlyDouyinV3 = platforms.length === 1 && platforms[0] === 'douyin' && douyinSearchMode === 'low_fan_v3';
  const lowFanPlatformSummary: Array<{ id: string; label: string; text: string }> = [
    { id: 'douyin', label: '抖音' },
    { id: 'xiaohongshu', label: '小红书' },
    { id: 'wechat_channels', label: '视频号' },
  ].map(({ id, label }) => {
    const defs = lowFanDefaults[id];
    const r = lowFanRules[id] || {};
    const baseText = `点赞 ${fmtLowFanLimit(r.min_likes, '≥', defs.min_likes)} · 评论 ${fmtLowFanLimit(r.min_comments, '≥', defs.min_comments)} · 粉丝 ${fmtLowFanLimit(r.max_followers, '≤', defs.max_followers)} · 赞/粉 ${fmtLowFanRatio(r.min_like_fan_ratio, defs.min_like_fan_ratio)}`;
    const text = id === 'douyin' && platforms.includes('douyin') && douyinSearchMode === 'low_fan_v3'
      ? `官方低粉爆款直搜（常规阈值：${baseText}）`
      : baseText;
    return {
      id,
      label,
      text,
    };
  });
  const budgetExhausted =
    service.today_calls != null
    && service.daily_budget != null
    && Number(service.today_calls) >= Number(service.daily_budget);
  const remainingBudget =
    service.today_calls != null && service.daily_budget != null
      ? Math.max(0, Number(service.daily_budget) - Number(service.today_calls))
      : null;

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
    const skipPrefilter = onlyDouyinV3;
    return {
      platforms,
      keywords: kwString,
      pages,
      per_word_limit: perWord,
      max_videos: maxVideos,
      comment_pages: effectiveCommentPages,
      comment_limit: commentLimit,
      enrich_authors: true,
      sort_type: sortType,
      publish_time: publishTime,
      douyin_search_mode: douyinSearchMode,
      douyin_label_type: douyinLabelType,
      duration_filter: durationFilter,
      xhs_note_type: '不限',
      filter_min_likes: 0,
      filter_min_comments: 0,
      filter_max_followers: 0,
      low_fan_only: skipPrefilter ? false : lowFanOnly,
      persona_filter_enabled: true,
      persona_ai_filter: Boolean(personaCtx?.ai_available),
      persona_exclude_terms: personaExcludeText.split(/[,，、\n;；]+/).map((s) => s.trim()).filter(Boolean).slice(0, 30),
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
    if (rowActionBusy) return;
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

  async function handleRecollectComments(r: Row) {
    if (rowActionBusy) return;
    if (budgetExhausted) {
      showQuotaAlert('重试采评');
      return;
    }
    const perWorkComments = commentLimit > 0 ? commentLimit : 20;
    setRowActionBusy({ id: r.id, action: 'recollect-comments', label: '正在提交补采评论任务，请稍等…' });
    try {
      await post(`/collection/materials/${r.id}/comments`, { comment_limit: perWorkComments });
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
          <div className="topic-search-row" data-tour="topics-search-area">
            <Field label="搜索关键词"><input ref={keywordInputRef} placeholder="多个词用逗号分隔，如：老人保险怎么买，或具体产品：尊享e生" value={keywords} onChange={(e) => { setKeywords(e.target.value); if (calibratedProductQuery) setCalibratedProductQuery(false); }} required maxLength={300} /></Field>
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
          {publishTimeHelp(publishTime, douyinSearchMode) && <p className="muted topic-help">{publishTimeHelp(publishTime, douyinSearchMode)}</p>}

          <div
            style={{
              margin: '10px 0 12px',
              padding: '10px 14px',
              borderRadius: 10,
              background: '#f8fafc',
              border: '1px solid #e2e8f0',
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              width: '100%',
              maxWidth: '100%',
              minWidth: 0,
              boxSizing: 'border-box',
              overflow: 'hidden',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap', minWidth: 0, width: '100%' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 13, minWidth: 0 }}>
                <Sparkles size={15} style={{ color: '#2563eb', flexShrink: 0 }} />
                <strong>当前角色人设预判：</strong>
                <span className="badge good">{personaCtx?.source_label || '正在读取人设…'}</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', flexShrink: 0 }}>
                <button
                  type="button"
                  className="persona-calibrate-btn"
                  disabled={calibratingPersona}
                  onClick={handleCalibrateWithPersona}
                  title="结合当前输入词与老板档案联想推荐词，并直接填充到搜索关键词输入框"
                >
                  {calibratingPersona ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
                  {calibratingPersona ? '联想校准中…' : '按关键词联想校准'}
                </button>
              </div>
            </div>

            {personaCtx?.summary && (
              <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.55, overflowWrap: 'anywhere' }}>
                {personaCtx.summary}
              </p>
            )}

            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, minWidth: 0, width: '100%', fontSize: 12 }}>
              <span
                className="muted"
                title={personaExcludeText.trim() || '暂未设置非目标过滤词'}
                style={{
                  minWidth: 0,
                  flex: '1 1 0%',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  whiteSpace: 'nowrap',
                }}
              >
                非目标词：{personaExcludeText.trim() ? personaExcludeText.trim() : '暂未设置非目标过滤词'}
              </span>
              <button
                type="button"
                className="text-button"
                style={{ fontSize: 12, fontWeight: 600, flexShrink: 0, whiteSpace: 'nowrap' }}
                onClick={() => {
                  setExcludeDraft(personaExcludeText);
                  setEditingExcludeModal(true);
                }}
              >
                修改
              </button>
            </div>

            {(platformSuggestions.length > 0 || calibrateRationale) && (
              <div
                style={{
                  marginTop: 2,
                  paddingTop: 8,
                  borderTop: '1px dashed #cbd5e1',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                }}
              >
                {calibrateRationale && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', fontSize: 12, color: '#334155' }}>
                    {suggestSources.length > 0 && (
                      <span
                        style={{
                          padding: '1px 7px',
                          borderRadius: 999,
                          background: '#dbeafe',
                          color: '#1d4ed8',
                          fontWeight: 600,
                          fontSize: 11,
                        }}
                      >
                        {suggestSources.join(' / ')}实时下拉热词
                      </span>
                    )}
                    <span>{calibrateRationale}</span>
                  </div>
                )}
                {platformSuggestions.length > 0 && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <span className="muted" style={{ fontSize: 11.5 }}>点选增减关键词（最多5词）：</span>
                    {platformSuggestions.map((item) => {
                      const activeChip = currentKeywordTerms.some((t) => t.toLowerCase() === item.term.toLowerCase());
                      return (
                        <button
                          key={item.term}
                          type="button"
                          onClick={() => toggleSuggestionTerm(item.term)}
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: 4,
                            padding: '3px 9px',
                            borderRadius: 999,
                            fontSize: 12,
                            cursor: 'pointer',
                            border: activeChip ? '1px solid #2563eb' : '1px solid #cbd5e1',
                            background: activeChip ? '#eff6ff' : '#fff',
                            color: activeChip ? '#1d4ed8' : '#334155',
                            fontWeight: activeChip ? 600 : 400,
                          }}
                          title={`来源：${item.platforms.join(' / ') || '平台联想'}（点击${activeChip ? '移出' : '加入'}搜索框）`}
                        >
                          <span>{activeChip ? '✓ ' : '+ '}{item.term}</span>
                          {item.platforms.length > 0 && (
                            <span style={{ fontSize: 10, opacity: 0.72 }}>
                              {item.platforms.map((p) => (p === '抖音' ? '抖' : p === '小红书' ? '红' : p[0])).join('/')}
                            </span>
                          )}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            )}
          </div>

          {!onlyDouyinV3 && (
            <div className="topic-prefilter-panel" style={{ padding: '10px 14px', marginTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 12.5, fontWeight: 600, color: '#334155' }}>找素材模式：</span>
                  <button
                    type="button"
                    onClick={() => applySearchPreset('viral')}
                    style={{
                      padding: '4px 11px',
                      borderRadius: 999,
                      fontSize: 12,
                      fontWeight: 600,
                      cursor: 'pointer',
                      border: activeSearchPreset === 'viral' ? '1px solid #2563eb' : '1px solid #cbd5e1',
                      background: activeSearchPreset === 'viral' ? '#eff6ff' : '#fff',
                      color: activeSearchPreset === 'viral' ? '#1d4ed8' : '#475569',
                    }}
                  >
                    泛选题 · 低粉爆款
                  </button>
                  <button
                    type="button"
                    onClick={() => applySearchPreset('product')}
                    style={{
                      padding: '4px 11px',
                      borderRadius: 999,
                      fontSize: 12,
                      fontWeight: 600,
                      cursor: 'pointer',
                      border: activeSearchPreset === 'product' ? '1px solid #0f766e' : '1px solid #cbd5e1',
                      background: activeSearchPreset === 'product' ? '#f0fdfa' : '#fff',
                      color: activeSearchPreset === 'product' ? '#0f766e' : '#475569',
                    }}
                  >
                    具体产品 · 深度找素材
                  </button>
                </div>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <label className="check-row" style={{ margin: 0 }}>
                    <input
                      type="checkbox"
                      checked={lowFanOnly}
                      onChange={(e) => setLowFanOnly(e.target.checked)}
                    />
                    <span><strong>优先筛选小号高赞爆款</strong>（普通人更好跟拍）</span>
                  </label>
                  <span
                    className="topic-field-tip-wrap"
                    tabIndex={0}
                    data-tip-for="low-fan-only"
                    aria-label="查看低粉爆款说明与系统配置"
                  >
                    <HelpCircle size={14} className="topic-field-tip-icon" />
                    <span className="topic-field-tip-pop tip-align-left tip-wide" role="tooltip">
                      <span style={{ display: 'block', lineHeight: 1.5, marginBottom: 6, color: '#e2e8f0' }}>
                        泛选题建议开启「低粉爆款」抓小号黑马；搜索具体产品名（如尊享e生、众民保）建议切到「具体产品 · 深度找素材」，保留高干货长视频与精细测评笔记。
                      </span>
                      <strong style={{ display: 'block', color: '#fff', fontSize: 11.5, marginBottom: 4 }}>系统设置 · 低粉爆款配置</strong>
                      {lowFanPlatformSummary.map((item) => (
                        <span key={item.id} style={{ display: 'block', lineHeight: 1.55 }}>
                          {item.label}：{item.text}
                        </span>
                      ))}
                    </span>
                  </span>
                </div>
              </div>
              {isProductQueryDetected && lowFanOnly && (
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 10,
                    flexWrap: 'wrap',
                    padding: '7px 11px',
                    borderRadius: 8,
                    background: '#fffbeb',
                    border: '1px solid #fde68a',
                    fontSize: 12,
                    color: '#92400e',
                  }}
                >
                  <span>
                    检测到具体产品词：产品测评与条款拆解多为小众精细笔记或 5 分钟以上精讲，「低粉爆款」门槛容易误筛高价值素材。
                  </span>
                  <button
                    type="button"
                    onClick={() => applySearchPreset('product')}
                    style={{
                      padding: '3px 10px',
                      borderRadius: 6,
                      border: '1px solid #d97706',
                      background: '#fef3c7',
                      color: '#92400e',
                      fontSize: 12,
                      fontWeight: 600,
                      cursor: 'pointer',
                      flexShrink: 0,
                    }}
                  >
                    一键切到产品深度模式
                  </button>
                </div>
              )}
            </div>
          )}

          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginTop: 12 }}>
            <button
              type="button"
              className="text-button topic-advanced-button"
              style={{ margin: 0 }}
              onClick={() => setAdvanced(!advanced)}
              aria-expanded={advanced}
              aria-controls="topic-options"
            >
              <SlidersHorizontal size={14} />
              高级采集参数（默认推荐，新手无需修改）{advanced ? ' · 收起' : ' · 展开'}
            </button>
            {!advanced && (
              <span className="muted" style={{ fontSize: 12 }}>
                当前默认：{sortType === '0' ? '综合排序' : sortType === '1' ? '最多点赞' : sortType === '2' ? '最新发布' : sortType === 'comment' ? '最多评论' : '最多收藏'}
                {' · '}{durationFilter === 'all' ? '不限时长' : durationFilter === 'short' ? '1分钟以内' : durationFilter === 'medium' ? '1–5分钟' : '5分钟以上'}
                {' · '}每词 {limits.pages} 页 · {limits.max_videos} 作品 · {limits.comment_limit} 评论
              </span>
            )}
          </div>
          {showLimitErrors && invalidLimits.length > 0 && <p className="error-text" role="alert">请检查采集范围中的数字。</p>}
          <div id="topic-options" className={'topic-options ' + (!advanced ? 'is-collapsed' : '')}>
            <div className="topic-api-params-row" style={{ gridColumn: '1 / -1', marginTop: 4 }}>
              <div className="field">
                <div className="topic-field-label-row">
                  <label htmlFor="topic-sort-type">搜索排序</label>
                  <span className="topic-field-tip-wrap" tabIndex={0} data-tip-for="sort_type" aria-label="查看搜索排序说明">
                    <HelpCircle size={14} className="topic-field-tip-icon" />
                    <span className="topic-field-tip-pop tip-align-left tip-wide" role="tooltip">
                      综合排序：按平台算法综合评估内容相关性、点赞、评论、完播与时效后的默认推荐排序，最贴近用户在 App 中直接搜索看到的结果；也可切换为最多点赞、最新发布、最多评论或最多收藏。
                    </span>
                  </span>
                </div>
                <select id="topic-sort-type" value={sortType} onChange={(e) => setSortType(e.target.value as any)}>
                  <option value="0">综合排序</option>
                  <option value="1">最多点赞（推荐找爆款）</option>
                  <option value="2">最新发布</option>
                  <option value="comment">最多评论</option>
                  <option value="collect">最多收藏</option>
                </select>
              </div>
              {platforms.includes('douyin') && (
                <div className="field">
                  <div className="topic-field-label-row">
                    <label htmlFor="topic-douyin-mode">抖音搜索模式</label>
                    <span className="topic-field-tip-wrap" tabIndex={0} data-tip-for="douyin_search_mode" aria-label="查看抖音搜索模式说明">
                      <HelpCircle size={14} className="topic-field-tip-icon" />
                      <span className="topic-field-tip-pop tip-wide" role="tooltip">
                        综合搜索：抖音默认全量综合检索模式，召回范围最广、适合通用兜底；返回结果默认不带作者粉丝数，入库时会额外补查博主详情。「视频爆款搜」与「官方低粉爆款直搜」则自带粉丝数，更省额度。
                      </span>
                    </span>
                  </div>
                  <select
                    id="topic-douyin-mode"
                    value={douyinSearchMode}
                    onChange={(e) => {
                      const next = e.target.value as 'video' | 'low_fan_v3' | 'general';
                      setDouyinSearchMode(next);
                    }}
                  >
                    <option value="general">综合搜索</option>
                    <option value="video">视频爆款搜（自带粉丝，省额度）</option>
                    <option value="low_fan_v3">官方低粉爆款直搜（抖音精选）</option>
                  </select>
                </div>
              )}
              {platforms.includes('douyin') && douyinSearchMode === 'low_fan_v3' && (
                <Field label="抖音精选标签">
                  <select value={douyinLabelType} onChange={(e) => setDouyinLabelType(e.target.value as any)}>
                    <option value="1">低粉爆款（官方认证）</option>
                    <option value="4">高点赞率</option>
                    <option value="2">高完播率</option>
                    <option value="3">高涨粉率</option>
                    <option value="0">不限标签</option>
                  </select>
                </Field>
              )}
              {(platforms.includes('douyin') || platforms.includes('wechat_channels')) && (
                <Field label="视频时长">
                  <select value={durationFilter} onChange={(e) => setDurationFilter(e.target.value as any)}>
                    <option value="all">不限时长</option>
                    <option value="short">短视频（1分钟以内）</option>
                    <option value="medium">中长干货（1–5分钟）</option>
                    <option value="long">深度长视频（5分钟以上）</option>
                  </select>
                </Field>
              )}
            </div>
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
                <small id={id + '-range'} className={showLimitErrors && invalid ? 'error-text' : 'muted'}>
                  {key === 'comment_limit' ? '整数 0–100（填 0 暂不采评）' : `整数 ${count(min)}–${count(max)}`}
                </small>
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
                {!budgetExhausted && remainingBudget != null && (
                  <p className="muted" style={{ color: '#b45309' }}>
                    提示：今日剩余配额 <strong>{count(remainingBudget)}</strong> 次
                  </p>
                )}
              </div>
              {invalidLimits.length > 0 && (
                <p className="error-text topic-help">
                  {invalidLimits.map(({ label, min, max }) => `${label}需为 ${min}–${max} 的整数`).join('，')}。
                </p>
              )}
              {serviceLoaded && (!service.configured || !service.enabled) && <p className="muted topic-help">请管理员在系统设置中配置并启用采集服务。{c.me.role === 'admin' && <button type="button" className="text-button" onClick={() => c.go('settings')}>打开系统设置 <ArrowUpRight size={13} /></button>}</p>}
            </div>
            <div className="topic-search-submit">
              <button className="primary" disabled={busy || !serviceLoaded || budgetExhausted || !service.enabled || !service.configured || !platforms.length}><Search size={16} />{!serviceLoaded ? (budgetError ? '状态读取失败' : '读取状态中…') : budgetExhausted ? '今日配额已用满' : busy ? '正在提交…' : '搜索并自动入库'}</button>
            </div>
          </div>
          {latestSearchFeedback && (
            <div
              role="status"
              style={{
                marginTop: 12,
                padding: '10px 14px',
                borderRadius: 10,
                fontSize: 13,
                lineHeight: 1.55,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
                background: latestSearchFeedback.tone === 'warn' ? '#fffbeb' : '#f1f5f9',
                border: latestSearchFeedback.tone === 'warn' ? '1px solid #fde68a' : '1px solid #cbd5e1',
                color: latestSearchFeedback.tone === 'warn' ? '#92400e' : '#334155',
              }}
            >
              <span>{latestSearchFeedback.text}</span>
              {latestSearchFeedback.dismissible && (
                <button
                  type="button"
                  className="text-button"
                  style={{ flexShrink: 0 }}
                  onClick={() => setDismissedSearchRunId(latestSearchFeedback.id)}
                >
                  知道了
                </button>
              )}
            </div>
          )}
        </form>
      </Card>
    </div>

    <Card
      title="爆款素材"
      subtitle={`当前池内 ${activeRows.length} 条待挑选题 · 筛选后 ${shown.length} 条${pendingCount > 0 ? ` · ${pendingCount} 条在「待处理素材」` : ''}${generatedCount > 0 ? ` · ${generatedCount} 条在「已生成文案素材」` : ''}${excludedRows.length > 0 ? ` · ${excludedRows.length} 条已移至底部不要池` : ''}`}
      action={
        <div className="button-row">
          {(pendingCount > 0 || generatedCount > 0) && (
            <button type="button" onClick={() => c.go('pending-materials')}>
              {pendingCount > 0 ? `前往待处理素材（${pendingCount}）` : `查看已生成文案素材（${generatedCount}）`}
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
          {[['all', '全部'], ['recommended', '推荐'], ['candidate', '候选池'], ['rising', '起量'], ['low_fan', '低粉高赞'], ['unknown_time', '时间待核实'], ['available', '可用素材']].map(([k, t]) => (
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
      {(active || processingTranscripts) && <CartoonLoading compact text={active ? '搜索任务正在后台执行，内容与评论将自动刷新，请稍等…' : '逐字稿正在后台提取与同步，选为对标素材后可在「待处理素材」查看详情，请稍等…'} />}
      {materialsError && !rows.length && <div className="button-row"><p className="error-text" role="alert">素材列表读取失败：{materialsError}</p><button type="button" onClick={reloadMaterials}>重新加载</button></div>}
      {materialsLoading && !rows.length ? <CartoonLoading text="正在加载爆款素材，请稍等…" /> : shown.length ? <div className="table-scroll"><table className="topics-table"><thead><tr><th>素材 / 来源博主</th>{isAdmin && <th>获取人</th>}<th>采集时间</th><th>互动数据</th><th>爆款指标</th><th>操作</th></tr></thead><tbody>{materialPage.items.map((r) => {
        const a = authors.find((item) => item.id === r.author_id), d = r.discovery || {};
        const viral = describeViral(r, d);
        const pubAge = describePublishedAge(r.published_at);
        const sourceKeyword = r.keywords?.join('、') || r.keyword;
        const transcript = transcriptLabel(r);
        const transcriptIncomplete = r.transcript_status && ['failed', 'queued', 'running'].includes(r.transcript_status);
        const synced = r.transcript_feishu_status
          ? r.transcript_feishu_status === 'synced'
          : (!transcriptIncomplete && !!r.feishu_synced_at);
        const syncStateLabel = synced
          ? '逐字稿已同步'
          : r.transcript_feishu_status === 'pending'
            ? '逐字稿同步中'
            : r.transcript_feishu_status === 'failed'
              ? '逐字稿同步失败'
              : r.transcript_feishu_status === 'conflict'
                ? '逐字稿同步冲突'
                : transcriptIncomplete && r.feishu_synced_at
                  ? '作品信息已同步'
                  : '逐字稿未同步';
        const syncStateTitle = String(r.transcript_feishu_message || '逐字稿同步状态')
          .replace(/飞书多维表|飞书作品表/g, '云端作品表')
          .replace(/飞书逐字稿同步|飞书回写|飞书同步/g, '逐字稿同步')
          .replace(/飞书/g, '逐字稿');
        const syncStateError = r.transcript_feishu_status === 'failed' || r.transcript_feishu_status === 'conflict';
        const canRetryTranscriptFeishu = !r.read_only && feishuReady && r.transcript_status === 'completed'
          && r.transcript_feishu_status && !['synced', 'pending'].includes(r.transcript_feishu_status);
        const leadCount = Number(r.lead_count ?? r.collected_comments ?? 0);
        const isRowBusy = rowActionBusy?.id === r.id;
        const isManual = isManualMaterial(r);
        const platName = sourcePlatform(r);
        const missingFans = authorMissingFollowers(a, platName);
        const followersDisplay = missingFans ? '—' : count(a?.followers);
        const canRefreshFans = Boolean(!isManual && a && missingFans && canRefreshAuthorProfile(a));
        const followersHint =
          missingFans
            ? (a?.followers_unavailable_reason
              || (platName === '小红书'
                ? '历史采集未拉取小红书博主详情，点击右侧「刷新」可立即补全'
                : platName === '视频号'
                  ? '微信视频号默认搜索不返回粉丝数，可点击右侧「刷新」尝试获取（部分账号未公开）'
                  : '历史采集或当日配额耗尽时未补齐抖音作者详情，点击右侧「刷新」可立即补全'))
            : '';
        const isHighlighted = highlightedRow?.id === r.id && highlightedRow?.section === 'active';
        const rowClass = [isRowBusy ? 'is-row-busy' : '', isHighlighted ? 'is-jump-highlight' : ''].filter(Boolean).join(' ') || undefined;
        const coverSrc = resolveMaterialCoverSrc(r);
        const proxyCoverSrc = `/api/materials/${encodeURIComponent(String(r.id))}/cover`;
        const imgCount = getMaterialImageCount(r);
        const zoomSubtitle = `${platName} · ${a?.title || r.author || ''}`;
        return <tr key={r.id} data-material-section="active" data-material-id={r.id} className={rowClass}>
          <td><div className="topic-material"><div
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
          >{coverSrc ? <img src={coverSrc} loading="lazy" referrerPolicy="no-referrer" alt="作品封面" onError={(e) => {
            if (!e.currentTarget.dataset.proxied && r.id) {
              e.currentTarget.dataset.proxied = '1';
              e.currentTarget.src = proxyCoverSrc;
            }
          }} /> : <span>素材</span>}{imgCount > 1 && <span className="topic-cover-multi-badge">{imgCount}图</span>}</div><div><strong className="table-title">{r.title}</strong><small><span className={platformBadgeClass(platName)}>{platName}</span> {isManual ? (
            <span>{manualAuthorDisplay(r, c.me.name || c.me.username)}</span>
          ) : (
            <>
              <button className="text-button" onClick={() => c.go('authors')}>{a?.title || r.author || '未记录作者'}</button> · <span title={followersHint}>粉丝 {followersDisplay}</span>{canRefreshFans && a && <> <button type="button" className="text-button" style={{ fontSize: 11, padding: '0 2px' }} disabled={Boolean(rowActionBusy)} title="立即获取该博主实时粉丝数（消耗 1 次当日采集配额）" onClick={() => void handleRefreshAuthorFollowers(r.id, a)}>{isRowBusy && rowActionBusy?.action === 'refresh-author' ? '刷新中…' : '刷新'}</button></>} · <span title={r.duration != null && Number(r.duration) > 0 ? `原视频时长约 ${Math.round(Number(r.duration))} 秒` : '图文笔记或暂无视频时长信息'}>{formatDuration(r.duration, r)}</span>
            </>
          )}</small><small>
            来源词：{sourceKeyword ? <mark className="topic-source-keyword">{sourceKeyword}</mark> : (r.legacy_source ? '保险行业历史存档' : '手工录入')}
          </small><div className="button-row">{shouldPreviewSourceInModal(r) ? <button type="button" className="text-button" onClick={() => setSourcePreviewMat(r)}>看原内容 <ExternalLink size={12} /></button> : (r.source?.startsWith('https://') && <a href={r.source} target="_blank" rel="noreferrer">看原内容 <ExternalLink size={12} /></a>)}<Badge value={r.status} /></div></div></div></td>
          {isAdmin && <td className="topic-collector"><strong>{r.collector_name || '—'}</strong></td>}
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
          <td>
            <div className="topic-metrics">
              <strong>赞 {count(r.likes)} · 评 {count(r.comments_count)}</strong>
              <small>藏 {count(r.collects)} · 转 {count(r.shares)}</small>
              {isManual ? (
                <div className="topic-comment-sub">
                  <small className="muted">本人手工录入素材</small>
                </div>
              ) : (
                <div className="topic-comment-sub">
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
                    {(r.comments_status === 'failed' || r.comments_status === 'skipped') && !r.read_only && r.platform_id && r.comments_count !== 0 && (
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
                        {r.comments_status === 'skipped' ? '补采评论' : '重试采评'}
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>
          </td>
          <td>
            <div className="viral-cell">
              <div className="viral-head">
                <span className={`viral-verdict tone-${viral.tone}`}>{viral.verdict}</span>
                {Array.isArray(r.v3_tags) && r.v3_tags.map((tag: string) => (
                  <span key={tag} className="badge good">{tag}</span>
                ))}
                {d.excluded_reason && (
                  <span className={d.excluded_reason === '博主已停用' ? 'badge badge-author-disabled' : 'badge'}>
                    {d.excluded_reason}
                  </span>
                )}
              </div>
              <div className="viral-reasons">
                {viral.reasons.length > 0 ? viral.reasons.map((item) => (
                  <div className="viral-reason-row" key={item.key}>
                    <span className="viral-tag">{item.tag}</span>
                    <span className="viral-why">{item.why}</span>
                  </div>
                )) : <small className="muted">{viral.noHitText}</small>}
              </div>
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
              {feishuReady && (
                <small className={syncStateError ? 'error-text' : (transcriptIncomplete && r.feishu_synced_at ? 'muted' : undefined)} title={syncStateTitle}>{syncStateLabel}</small>
              )}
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
              {canOpenMaterialReport(r, a) && c.can('reports') && <button className="text-button" onClick={() => c.go('reports', r.id)}>数据复盘</button>}
            </div>
          </td>
        </tr>;
      })}</tbody></table></div> : <Empty title="暂无符合条件的素材" body="在上方选择平台并搜索关键词，内容和评论会自动入库。" />}
      <Pagination label="爆款素材" state={materialPage} />
      <details className="topic-criteria"><summary>爆款指标怎么算？</summary><DiscoveryRules version={c.version} isAdmin={c.me.role === 'admin'} /></details>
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
                  <th>采集时间</th>
                  <th>互动数据</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {excludedPage.items.map((r) => {
                  const a = authors.find((item) => item.id === r.author_id);
                  const sourceKeyword = r.keywords?.join('、') || r.keyword;
                  const pubAge = describePublishedAge(r.published_at);
                  const isHighlighted = highlightedRow?.id === r.id && highlightedRow?.section === 'excluded';
                  return (
                    <tr
                      key={r.id}
                      data-material-section="excluded"
                      data-material-id={r.id}
                      className={isHighlighted ? 'is-jump-highlight' : undefined}
                    >
                      <td>
                        <div className="topic-material">
                          <div className="topic-cover is-zoomable">
                            {(() => {
                              const exCover = resolveMaterialCoverSrc(r);
                              const exProxy = `/api/materials/${encodeURIComponent(String(r.id))}/cover`;
                              const exCount = getMaterialImageCount(r);
                              return exCover ? (
                                <>
                                  <img
                                    src={exCover}
                                    loading="lazy"
                                    referrerPolicy="no-referrer"
                                    alt="作品封面"
                                    style={{ cursor: 'zoom-in' }}
                                    onClick={() => openMaterialImageLightbox(r, sourcePlatform(r), setZoomCover)}
                                    onError={(e) => {
                                      if (!e.currentTarget.dataset.proxied && r.id) {
                                        e.currentTarget.dataset.proxied = '1';
                                        e.currentTarget.src = exProxy;
                                      }
                                    }}
                                  />
                                  {exCount > 1 && <span className="topic-cover-multi-badge">{exCount}图</span>}
                                </>
                              ) : <span>素材</span>;
                            })()}
                          </div>
                          <div>
                            <strong className="table-title">{r.title}</strong>
                            <small>
                              <span className={platformBadgeClass(sourcePlatform(r))}>{sourcePlatform(r)}</span> {isManualMaterial(r) ? manualAuthorDisplay(r, c.me.name || c.me.username) : (a?.title || r.author || '未记录作者')}
                              {sourceKeyword ? <> · 来源词：<mark className="topic-source-keyword">{sourceKeyword}</mark></> : null}
                            </small>
                            <div className="button-row">
                              {shouldPreviewSourceInModal(r) ? (
                                <button type="button" className="text-button" onClick={() => setSourcePreviewMat(r)}>看原内容 <ExternalLink size={12} /></button>
                              ) : (
                                r.source?.startsWith('https://') && <a href={r.source} target="_blank" rel="noreferrer">看原内容 <ExternalLink size={12} /></a>
                              )}
                              <Badge value="excluded" />
                            </div>
                          </div>
                        </div>
                      </td>
                      <td className="topic-time-cell">
                        <div className="topic-collected-time">
                          {r.collected_at ? fmt(r.collected_at) : (r.created_at ? fmt(r.created_at) : '手工记录')}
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
                                onClick={() => {
                                  const hasDrafts = Number(r.draft_count || 0) > 0;
                                  void runRowAction(
                                    r.id,
                                    'restore',
                                    hasDrafts
                                      ? '正在恢复素材到「已生成文案素材」，请稍等…'
                                      : '正在恢复素材到爆款素材列表，请稍等…',
                                    () => patch(`/records/materials/${r.id}`, { status: hasDrafts ? 'adopted' : 'new' }),
                                    hasDrafts ? '已恢复到「待处理素材 → 已生成文案素材」' : '已恢复到爆款素材列表',
                                  );
                                }}
                              >
                                {rowActionBusy?.id === r.id && rowActionBusy?.action === 'restore'
                                  ? <><Loader2 size={12} className="inline-spin" /> 恢复中…</>
                                  : <><RotateCcw size={12} /> {Number(r.draft_count || 0) > 0 ? '恢复到已生成文案' : '恢复到爆款素材'}</>}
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
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
          <span>统计日期（北京时间）：</span>
          <strong style={{ fontVariantNumeric: 'tabular-nums', color: '#0f172a' }}>
            {usageDate || service.budget_date || '今日'}
          </strong>
        </div>
        <button type="button" onClick={() => void loadUsageLog(usageDate || service.budget_date)} disabled={usageLoading}><RefreshCw size={14} />刷新明细</button>
      </div>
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
        </table></div> : <Empty title="今日暂无调用记录" body="" />}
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
          <Field label="作者"><input name="author" readOnly value={`本人-${c.me.name || c.me.username}`} disabled={importingLink} /></Field>
          <Field label="来源平台"><select name="platform" disabled={importingLink}><option>抖音</option><option>小红书</option><option>视频号</option><option>公众号</option><option>其他</option></select></Field>
          <Field label="来源链接（可选）"><input name="source" disabled={importingLink} /></Field>
          <div className="modal-actions"><button type="submit" disabled={importingLink}>手工保存素材</button></div>
        </form>
      </details>
    </Modal>}

    {editingExcludeModal && (
      <Modal title="修改非目标排除词" onClose={() => setEditingExcludeModal(false)}>
        <p className="muted" style={{ marginTop: 0, lineHeight: 1.6 }}>
          多个非目标词请用中文或英文逗号分隔，搜索命中非目标词的作品会在入库前自动过滤。
        </p>
        <Field label="当前非目标词">
          <textarea
            rows={4}
            value={excludeDraft}
            onChange={(e) => setExcludeDraft(e.target.value)}
            placeholder="例如：城乡居民养老保险，农保缴费，社保开户，政务服务中心"
          />
        </Field>
        <div className="modal-actions">
          {Array.isArray(personaCtx?.default_exclude_terms) && personaCtx.default_exclude_terms.length > 0 && (
            <button
              type="button"
              onClick={() => setExcludeDraft(personaCtx.default_exclude_terms.join('，'))}
            >
              恢复默认推荐词
            </button>
          )}
          <button type="button" onClick={() => setEditingExcludeModal(false)}>取消</button>
          <button
            type="button"
            className="primary"
            onClick={() => {
              setPersonaExcludeText(excludeDraft.trim());
              setPersonaExcludeTouched(true);
              setEditingExcludeModal(false);
              c.notify('非目标词已更新');
            }}
          >
            保存非目标词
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
  </>;
}
