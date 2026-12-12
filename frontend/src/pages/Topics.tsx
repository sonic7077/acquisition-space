import { Pagination, usePagination } from "../components/Pagination";
import DiscoveryRules from './DiscoveryRules';
import MaterialWriterDialog, { type WriterPreference } from './MaterialWriterDialog';
import { Fragment, useEffect, useRef, useState, type FormEvent } from 'react';
import { Search, Plus, ExternalLink, RefreshCw, ArrowUpRight, SlidersHorizontal, Link2, ChevronDown, Check, HelpCircle, Sparkles } from 'lucide-react';
import { api, post, patch, type Row } from '../api';
import { Card, Field, Notice, Badge, Empty, Modal, STATE, fmt } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import { type Ctx, useRows, useRowsState } from '../context';
const PLATFORMS=[['douyin','抖音'],['xiaohongshu','小红书'],['wechat_channels','视频号']];
const DEFAULT_PLATFORMS=['douyin','xiaohongshu'];
const DEFAULT_PUBLISH_TIME='30';
const PUBLISH_TIME_PRESETS=[
  {value:'1',label:'最近一天'},
  {value:'7',label:'最近一周'},
  {value:'30',label:'最近一个月'},
  {value:'180',label:'最近半年'},
] as const;
const NATIVE_PUBLISH_TIMES=new Set(['1','7','180']);
function publishTimeLabel(value:string) {
  const preset=PUBLISH_TIME_PRESETS.find(item=>item.value===value);
  return preset?preset.label:`最近 ${value} 天`;
}
function publishTimeHelp(value:string) {
  if(value==='30')return '平台按最近半年拉取后，自动精准筛选最近 30 天内发布的作品。';
  if(!NATIVE_PUBLISH_TIMES.has(value))return `已自定义最近 ${value} 天：平台按最接近时间范围拉取后，自动精准筛选最近 ${value} 天内发布的作品。`;
  return '';
}
const LIMIT_FIELDS=[
  {
    key:'pages',
    label:'每词每平台搜索页数',
    min:1,
    max:5,
    initial:1,
    tip:'每页约 10–20 条',
  },
  {
    key:'max_videos',
    label:'每平台最多采集作品数',
    min:1,
    max:20,
    initial:20,
    tip:'控制本次在每个平台总共最多入库的作品数量（1–20 条）。输入多个关键词时，系统会自动将名额尽量均分给各个关键词，避免首个词占满名额；跨词重复作品会自动去重不占名额。',
  },
  {
    key:'comment_pages',
    label:'每作品自动评论页数',
    min:1,
    max:5,
    initial:1,
    tip:'每页约 10–20 条',
  },
] as const;
const LEAD_TYPES = ['需求', '反对', '追问', '共鸣', '待核实'];
const LEAD_INTENTS = ['问价格', '要资料', '问方案', '无关', '待核实', '有意向'];
const LEAD_GRADES = ['S', 'A', 'B', 'C'];
const LEAD_FOLLOWUP = ['new', '待回复', '已回复', '咨询中', '已成交', '已流失'];
type LimitKey=(typeof LIMIT_FIELDS)[number]['key'];
type LimitDrafts=Record<LimitKey,string>;
const DEFAULT_LIMITS=Object.fromEntries(LIMIT_FIELDS.map(({key,initial})=>[key,String(initial)])) as LimitDrafts;
const count=(n:any)=>n==null?'—':Number(n).toLocaleString('zh-CN');
function collectedTime(row: Row) {
  if (typeof row.collected_at === 'number') return row.collected_at * 1000;
  return Date.parse(row.collected_at || (row.legacy_source ? '' : row.created_at)) || 0;
}
const date=(n:any)=>n?new Date(Number(n)*1000).toLocaleDateString('zh-CN'):'未知';
function sourcePlatform(r:Row) {
  if(r.platform)return r.platform;
  const url=r.source||'';
  if(/douyin\.com/.test(url))return '抖音';
  if(/xiaohongshu\.com|xhslink\./.test(url))return '小红书';
  if(/weixin\.qq\.com\/sph|channels\.weixin/.test(url))return '视频号';
  if(/mp\.weixin\.qq\.com/.test(url))return '公众号';
  return '其他';
}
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
const commentLabel=(r:Row)=>r.comments_status==='legacy_partial'?'历史存档评论，非全量':r.comments_status==='failed'?'评论入库失败':r.comments_status==='pending'?'评论自动入库中':r.comments_has_more?'已采本次页数，仍有更多评论':r.comments_fetched_at?'本次评论已入库':'尚未采集';
function transcriptLabel(row: Row) {
  switch (row.transcript_status) {
    case 'queued':
      if (row.transcript_retries && row.transcript_retries > 0) {
        return row.transcript_stage || `等待自动重试提取（${row.transcript_retries}/${row.transcript_max_retries ?? 3}）`;
      }
      return row.transcript_stage && row.transcript_stage !== '已排队' ? row.transcript_stage : '逐字稿已排队';
    case 'running': return `逐字稿提取中 ${row.transcript_progress ?? 0}%`;
    case 'completed': return '';
    case 'failed': return '逐字稿提取失败';
    default: return row.transcript_supported ? '逐字稿待提取' : '';
  }
}
function transcriptSynced(row: Row) {
  return row.transcript_status === 'completed' && row.transcript_feishu_status === 'synced';
}
function transcriptSyncTime(row: Row) {
  return Date.parse(row.transcript_synced_at || row.transcript_updated_at || row.feishu_synced_at || '') || collectedTime(row);
}
function viralTier(d: Row) {
  if (d.excluded_reason) return 0;
  if (d.recommended) {
    if ((d.reasons?.length || 0) >= 2 || (d.multiplier != null && d.multiplier >= 5) || d.low_fan_hit) return 3;
    return 2;
  }
  return 1;
}
function compareViral(a: Row, b: Row) {
  const da = a.discovery || {}, db = b.discovery || {};
  return (viralTier(db) - viralTier(da))
    || ((db.reference_score ?? -1) - (da.reference_score ?? -1))
    || ((db.multiplier ?? -1) - (da.multiplier ?? -1))
    || ((b.likes || 0) - (a.likes || 0));
}
function describeViral(r: Row, d: Row) {
  const tier = viralTier(d);
  let verdict = '普通表现 · 仅供研究';
  let tone = 'plain';
  if (d.excluded_reason) {
    verdict = '暂不推荐';
    tone = 'muted';
  } else if (tier === 3) {
    verdict = '强爆款 · 建议复刻';
    tone = 'strong';
  } else if (tier === 2) {
    verdict = '潜力爆款 · 推荐参考';
    tone = 'good';
  } else if ((d.multiplier != null && d.multiplier >= 1.5) || (r.likes || 0) >= 300 || (d.comment_ratio != null && d.comment_ratio >= 0.02 && (r.comments_count || 0) >= 10)) {
    verdict = '表现尚可 · 仅供研究';
    tone = 'mid';
  }
  const reasons: Array<{ key: string; tag: string; why: string }> = [];
  for (const reason of (d.reasons || []) as string[]) {
    if (reason === '超基线倍数达标') {
      reasons.push({
        key: reason,
        tag: reason,
        why: d.multiplier != null ? `点赞超该博主平时 ${d.multiplier.toFixed(1)} 倍` : '明显跑赢同博主平时水平',
      });
    } else if (reason === '低粉高赞') {
      reasons.push({
        key: reason,
        tag: reason,
        why: d.low_fan_ratio != null ? `小号出爆款（赞/粉 ${d.low_fan_ratio.toFixed(1)} 倍）` : '低粉丝撬动高点赞',
      });
    } else if (reason === '高评赞比') {
      const per100 = d.comment_ratio != null ? Math.round(d.comment_ratio * 100) : null;
      reasons.push({
        key: reason,
        tag: reason,
        why: per100 != null ? `每100赞约 ${per100} 条评论，互动咨询活跃` : '评论互动显著活跃',
      });
    } else if (reason === '起量') {
      reasons.push({
        key: reason,
        tag: reason,
        why: d.likes_delta != null && d.likes_delta > 0 ? `近期涨赞 +${count(d.likes_delta)}，正在起量` : '新发布势头强，快速起量中',
      });
    } else {
      reasons.push({ key: reason, tag: reason, why: '命中爆款规则' });
    }
  }
  let noHitText = '';
  if (!reasons.length) {
    if (d.excluded_reason) {
      noHitText = '触发排除条件，不纳入推荐池';
    } else if ((r.author_sample_count || 0) < 3) {
      noHitText = `该博主仅采 ${r.author_sample_count || 0} 条作品，暂不足 3 条算平时水平`;
    } else if (r.author_sample_median_likes === 0) {
      noHitText = '该博主平时中位赞为 0，暂无法计算倍数';
    } else if (d.multiplier != null) {
      noHitText = `约为博主平时 ${d.multiplier.toFixed(1)} 倍，未达爆款门槛`;
    } else {
      noHitText = '暂未触发高倍数、低粉高赞或高评赞比规则';
    }
  }
  return { verdict, tone, reasons, noHitText };
}
export default function Topics(c:Ctx & {preferredWriter?: WriterPreference | null}) {
  const [pulse,setPulse]=useState(0),[service,setService]=useState<Row>({}),
    [keywords,setKeywords]=useState(''),[advanced,setAdvanced]=useState(true),[busy,setBusy]=useState(false),
    [platforms,setPlatforms]=useState(DEFAULT_PLATFORMS),[limitDrafts,setLimitDrafts]=useState(DEFAULT_LIMITS),
    [showLimitErrors,setShowLimitErrors]=useState(false),
    [publishTime,setPublishTime]=useState(DEFAULT_PUBLISH_TIME),
    [publishMenuOpen,setPublishMenuOpen]=useState(false),[customDaysDraft,setCustomDaysDraft]=useState(''),[customDaysError,setCustomDaysError]=useState(''),
    [q,setQ]=useState(''),[tab,setTab]=useState('all'),[sort,setSort]=useState('collected'),[source,setSource]=useState('all'),
    [modal,setModal]=useState(false),[writing,setWriting]=useState<Row|null>(null),
    [linkInput,setLinkInput]=useState(''),[importingLink,setImportingLink]=useState(false);
  const [expandedLeads, setExpandedLeads] = useState<Record<string, boolean>>({});
  const [leadFilterByMaterial, setLeadFilterByMaterial] = useState<Record<string, 'all' | 'effective' | 'high'>>({});
  const [aiReviewBusyId, setAiReviewBusyId] = useState('');
  const [editingLead, setEditingLead] = useState<Row | null>(null);
  const [topicLead, setTopicLead] = useState<Row | null>(null);
  const [leadSaving, setLeadSaving] = useState(false);
  const publishMenuRef = useRef<HTMLDivElement | null>(null);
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
  const version = c.version + pulse;
  const { rows: materials, loading: materialsLoading, error: materialsError, reload: reloadMaterials } = useRowsState('/records/materials', version);
  const allRuns = useRows('/collection/runs', version);
  const authors = useRows(c.can('authors') ? '/records/authors' : '', version);
  const allLeads = useRows((c.can('materials') || c.can('drafts')) ? '/records/leads' : '', version);
  const leadsByMaterial = new Map<string, Row[]>();
  for (const lead of allLeads) {
    const mid = String(lead.material_id || '');
    if (!mid) continue;
    const list = leadsByMaterial.get(mid) || [];
    list.push(lead);
    leadsByMaterial.set(mid, list);
  }
  for (const list of leadsByMaterial.values()) {
    list.sort((a, b) => (Number(b.lead_score || 0) - Number(a.lead_score || 0))
      || (Number(b.effective_demand ? 1 : 0) - Number(a.effective_demand ? 1 : 0))
      || (Number(b.likes || 0) - Number(a.likes || 0))
      || (Number(b.published_at || 0) - Number(a.published_at || 0)));
  }
  async function runSingleAiReview(lead: Row) {
    if (!lead?.id || aiReviewBusyId) return;
    setAiReviewBusyId(lead.id);
    try {
      const res = await c.run(
        () => post('/leads/ai-review', { lead_ids: [lead.id], scope: 'selected', limit: 1 }),
        '单条评论 AI 语义复判已完成',
      );
      if (res) setPulse(v => v + 1);
    } finally {
      setAiReviewBusyId('');
    }
  }
  async function saveLeadEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editingLead) return;
    const data = Object.fromEntries(new FormData(event.currentTarget));
    for (const field of ['content_type', 'intent', 'lead_grade']) {
      if (!data[field] || data[field] === editingLead[field]) delete data[field];
    }
    setLeadSaving(true);
    try {
      await c.run(async () => {
        await patch('/records/leads/' + editingLead.id, data);
        setEditingLead(null);
      }, '评论标签已保存');
      setPulse(v => v + 1);
    } finally {
      setLeadSaving(false);
    }
  }
  async function createTopicFromLead(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!topicLead) return;
    const title = String(new FormData(event.currentTarget).get('title') ?? '').trim();
    if (!title) return;
    setLeadSaving(true);
    try {
      const draft = await c.run(
        () => post('/drafts', { need_id: topicLead.id, title, body: '', skill: 'original-video-writer' }),
        '已创建选题稿并关联来源评论',
      );
      if (draft) {
        setTopicLead(null);
        c.go('drafts', draft.id);
      }
    } finally {
      setLeadSaving(false);
    }
  }
  const rows = materials;
  const runs = allRuns;
  useEffect(() => {
    let current = true;
    api<Row>('/collection/status', { cache: 'no-store' }).then(result => {
      if (current) {
        setService(result);
        setBudgetError(false);
      }
    }).catch(() => {
      if (current) setBudgetError(true);
    });
    return () => { current = false; };
  }, [version, budgetPulse]);
  const active = runs.some(r => r.task === 'collection' && ['queued', 'running'].includes(r.status));
  const transcriptPending = (r: Row) =>
    ['queued', 'running'].includes(r.transcript_status) || r.transcript_feishu_status === 'pending';
  const processingTranscripts = rows.some(transcriptPending);
  const backgroundActive = allRuns.some(r => ['queued', 'running'].includes(r.status)) ||
    materials.some(transcriptPending);
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (backgroundActive) setPulse(value => value + 1);
      else setBudgetPulse(value => value + 1);
    }, backgroundActive ? 3000 : 15000);
    return () => window.clearInterval(timer);
  }, [backgroundActive]);
  const isAdmin = c.me.role === 'admin';
  const shown=rows.filter(r=>(tab==='all'||tab==='recommended'&&r.discovery?.recommended||tab==='candidate'&&r.discovery?.candidate||tab==='rising'&&r.discovery?.rising||tab==='low_fan'&&r.discovery?.low_fan_hit||tab==='unknown_time'&&['unknown','future'].includes(r.discovery?.freshness)||tab==='excluded'&&r.status==='excluded'||tab==='adopted'&&r.status==='adopted'||tab==='available'&&r.discovery?.available)&&(source==='all'||sourcePlatform(r)===source)&&`${r.title} ${r.body||''} ${authors.find(a=>a.id===r.author_id)?.title||r.author||''} ${isAdmin ? (r.collector_name||'') : ''} ${(r.keywords||[r.keyword]).join(' ')}`.toLowerCase().includes(q.toLowerCase()))
    .sort((a,b)=>sort==='transcript_sync'?((Number(transcriptSynced(b))-Number(transcriptSynced(a)))||(transcriptSyncTime(b)-transcriptSyncTime(a))||(collectedTime(b)-collectedTime(a))):sort==='multiplier'?compareViral(a,b):sort==='reference'?(b.discovery?.reference_score??-1)-(a.discovery?.reference_score??-1):sort==='date'?(b.published_at||0)-(a.published_at||0):sort==='comments'?(b.comments_count||0)-(a.comments_count||0):sort==='collected'?collectedTime(b)-collectedTime(a):(b.likes||0)-(a.likes||0));
  const materialPage = usePagination(shown, JSON.stringify([q, tab, source, sort]));
  const runPage = usePagination(runs);
  const searchTerms = [...new Set(keywords.split(/[,，、\n]/).map(s => s.trim()).filter(Boolean))];
  const validKeywords = searchTerms.length >= 1 && searchTerms.length <= 5 &&
    searchTerms.every(term => Array.from(term).length <= 100);
  const limits=Object.fromEntries(LIMIT_FIELDS.map(({key})=>[key,Number(limitDrafts[key])])) as Record<LimitKey,number>;
  const invalidLimits=LIMIT_FIELDS.filter(({key,min,max})=>!/^\d+$/.test(limitDrafts[key].trim())||limits[key]<min||limits[key]>max);
  const {pages,max_videos:maxVideos,comment_pages:commentPages}=limits;
  const effectivePerWord = Math.max(1, Math.min(maxVideos, Math.ceil(maxVideos / Math.max(1, searchTerms.length))));
  const maxWorksPerPlatform = Math.min(maxVideos, effectivePerWord * Math.max(1, searchTerms.length));
  const estimate = invalidLimits.length || !validKeywords || !platforms.length ? null :
    searchTerms.length * pages * platforms.length + maxWorksPerPlatform * (
      commentPages * platforms.length + Number(platforms.includes('wechat_channels')) +
      Number(platforms.includes('douyin'))
    );
  async function collect(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const options=validatedSearchOptions();
    if(!options)return;
    setBusy(true);
    try {
      await c.run(()=>post('/collection/search',options),'搜索任务已提交，视频入库后将自动排队转写');
    } finally {
      setBusy(false);
    }
  }
  function validatedSearchOptions() {
    if(invalidLimits.length) {
      setAdvanced(true);
      setShowLimitErrors(true);
      const {key}=invalidLimits[0];
      requestAnimationFrame(()=>document.getElementById('topic-limit-'+key)?.focus());
      return null;
    }
    if(!platforms.length) {
      c.notify('请至少选择一个搜索平台');
      return null;
    }
    if (!validKeywords) {
      c.notify('请填写 1 至 5 个关键词，每个最多 100 字');
      return null;
    }
    setShowLimitErrors(false);
    return {
      platforms,
      keywords,
      pages,
      per_word_limit: effectivePerWord,
      max_videos: maxVideos,
      comment_pages: commentPages,
      enrich_authors: true,
      sort_type: '0',
      publish_time: publishTime,
    };
  }
  return <>
    <Card className="topic-search-card" title="按关键词找对标内容" subtitle="多平台关键词搜索，作品与评论一次入库" action={<span className={'badge '+(service.enabled&&service.configured?'good':'')}>{service.enabled&&service.configured?'已配置服务':'等待管理员配置'}</span>}>
      <form className="topic-search" onSubmit={collect}>
        <p className="muted">关键词建议：业务词（你提供什么）、客户问题词（客户会问什么）、场景词（何时何地使用）。每次1至5词，以逗号、顿号或换行分隔；英文短语中的空格保留。</p>
        <fieldset className="topic-platforms"><legend>搜索平台（可多选）</legend>{PLATFORMS.map(([id,name])=><label className="check-row" key={id}><input type="checkbox" checked={platforms.includes(id)} onChange={e=>setPlatforms(p=>e.target.checked?[...p,id]:p.filter(x=>x!==id))}/>{name}</label>)}</fieldset>
        <div className="topic-search-row">
          <Field label="搜索关键词"><input placeholder="多个词用逗号分隔，如：职场沟通，咨询服务" value={keywords} onChange={e=>setKeywords(e.target.value)} required maxLength={300}/></Field>
          <div className="field publish-time-field" ref={publishMenuRef}>
            <label htmlFor="topic-publish-time-trigger">发布时间</label>
            <button
              id="topic-publish-time-trigger"
              type="button"
              className={'publish-time-trigger'+(publishMenuOpen?' is-open':'')}
              aria-haspopup="listbox"
              aria-expanded={publishMenuOpen}
              data-value={publishTime}
              onClick={()=>{setCustomDaysError('');setPublishMenuOpen(open=>!open);}}
            >
              <span>{publishTimeLabel(publishTime)}</span>
              <ChevronDown size={15} className="publish-time-chevron"/>
            </button>
            {publishMenuOpen&&(
              <div className="publish-time-menu" role="dialog" aria-label="发布时间选项">
                <div className="publish-time-options" role="listbox" aria-label="预设发布时间">
                  {PUBLISH_TIME_PRESETS.map(opt=>{
                    const selected=publishTime===opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        role="option"
                        aria-selected={selected}
                        className={'publish-time-option'+(selected?' is-selected':'')}
                        onClick={()=>{setPublishTime(opt.value);setCustomDaysError('');setPublishMenuOpen(false);}}
                      >
                        <span>{opt.label}</span>
                        {selected&&<Check size={14}/>}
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
                      onChange={e=>{setCustomDaysDraft(e.target.value);if(customDaysError)setCustomDaysError('');}}
                      onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();e.stopPropagation();applyCustomPublishDays();}}}
                    />
                    <span className="publish-time-custom-unit">天内</span>
                    <button type="button" className="publish-time-apply" onClick={applyCustomPublishDays}>确定</button>
                  </div>
                  {customDaysError&&<small className="error-text" role="alert">{customDaysError}</small>}
                </div>
              </div>
            )}
          </div>
        </div>
        {publishTimeHelp(publishTime)&&<p className="muted topic-help">{publishTimeHelp(publishTime)}</p>}
        <button type="button" className="text-button topic-advanced-button" onClick={()=>setAdvanced(!advanced)} aria-expanded={advanced} aria-controls="topic-options"><SlidersHorizontal size={14}/>采集范围{advanced?' · 收起':' · 展开'}</button>
        {showLimitErrors&&invalidLimits.length>0&&<p className="error-text" role="alert">请检查采集范围中的数字。</p>}
        <div id="topic-options" className={'topic-options '+(!advanced?'is-collapsed':'')}>
          {LIMIT_FIELDS.map(field=>{
            const {key,label,min,max,tip}=field;
            const id='topic-limit-'+key;
            const invalid=invalidLimits.includes(field);
            return <div key={key} className="field topic-limit-field">
              <div className="topic-field-label-row">
                <label htmlFor={id}>{label}</label>
                <span className="topic-field-tip-wrap" tabIndex={0} data-tip-for={key} aria-label="查看说明">
                  <HelpCircle size={14} className="topic-field-tip-icon"/>
                  <span className="topic-field-tip-pop" role="tooltip">{tip}</span>
                </span>
              </div>
              <input id={id} name={key} type="text" inputMode="numeric" aria-label={label} aria-describedby={id+'-range'}
                aria-invalid={showLimitErrors&&invalid||undefined}
                value={limitDrafts[key]}
                onChange={e=>{const value=e.target.value;setLimitDrafts(drafts=>({...drafts,[key]:value}));}}
                onBlur={()=>{
                  const normalized=String(limits[key]);
                  if(!invalid&&normalized!==limitDrafts[key])setLimitDrafts(drafts=>({...drafts,[key]:normalized}));
                }}
              />
              <small id={id+'-range'} className={showLimitErrors&&invalid?'error-text':'muted'}>整数 {count(min)}–{count(max)}</small>
            </div>;
          })}
        </div>
        <div className="topic-search-footer">
          <div className="topic-search-meta">
            <div className="topic-help" aria-live="polite">
              {service.today_calls != null
                ? <><strong>采集服务今日已用 {count(service.today_calls)} / {count(service.daily_budget)} 次</strong> <button type="button" className="text-button" onClick={() => openUsageLog(service.budget_date)}>查看调用明细</button></>
                : <span className="muted">{budgetError ? '调用统计暂时无法读取。' : '正在读取采集调用统计…'}</span>}
              {budgetError && service.today_calls != null && <p className="error-text">调用统计暂时无法刷新，显示上次结果。</p>}
            </div>
            <p className="muted topic-help">
              {invalidLimits.length > 0
                ? <span className="error-text">调整采集范围后估算调用次数。{invalidLimits.map(({label,min,max}) => `${label}需为 ${min}–${max} 的整数`).join('，')}。</span>
                : estimate == null
                  ? '填写 1 至 5 个有效关键词并选择平台后，可查看本次调用上界。'
                  : <>本次采集最多调用 <strong>{count(estimate)}</strong> 次，包括搜索、评论、视频号作品详情及抖音作者详情。逐字稿提取及其重试各用 1 次，计入同一日预算。</>}
            </p>
            <p className="muted topic-help">作品入库后，按系统设置中的作品推荐规则统一计算。</p>
            {(!service.configured||!service.enabled)&&<p className="muted topic-help">请管理员在系统设置中配置并启用采集服务。{c.me.role==='admin'&&<button type="button" className="text-button" onClick={()=>c.go('settings')}>打开系统设置 <ArrowUpRight size={13}/></button>}</p>}
          </div>
          <div className="topic-search-submit">
            <button className="primary" disabled={busy||!service.enabled||!service.configured||!platforms.length}><Search size={16}/>{busy?'正在提交…':'搜索并自动入库'}</button>
          </div>
        </div>
      </form>
    </Card>
    <Card title="爆款素材" subtitle={`当前范围 ${rows.length} 条内容 · 默认全部展示 · 筛选后 ${shown.length} 条`} action={<div className="button-row"><button type="button" disabled={syncingFeishu||!feishuReady} title={feishuReady?'将当前权限范围内的博主、作品、评论及已提取逐字稿同步到外部多维表':'请管理员先在系统设置配置并启用同步服务'} onClick={async()=>{setSyncingFeishu(true);try{const payload=c.me.role==='admin'?{all_scopes:true}:{writable_scopes:true};await c.run(()=>post('/integrations/feishu/sync',payload),isAdmin?'已提交数据同步任务，可在下方采集与同步记录查看进度':'已提交数据同步任务，完成后将在右上角消息通知展示结果');setPulse(value=>value+1);}finally{setSyncingFeishu(false);}}}><RefreshCw size={15}/>{syncingFeishu?'正在提交…':'同步数据'}</button><button onClick={()=>{setLinkInput('');setModal(true)}}><Plus size={15}/>手工新增素材</button></div>}>
      <div className="toolbar topic-toolbar"><div className="tabs">{[['all','全部'],['recommended','推荐'],['candidate','候选池'],['rising','起量'],['low_fan','低粉高赞'],['unknown_time','时间待核实'],['available','可用素材'],['adopted','已写稿'],['excluded','已排除']].map(([k,t])=><button key={k} className={tab===k?'active':''} onClick={()=>setTab(k)}>{t}</button>)}</div><div className="button-row"><select aria-label="素材来源" value={source} onChange={e=>setSource(e.target.value)}><option value="all">全部平台来源</option>{['抖音','小红书','视频号',...Array.from(new Set(rows.map(sourcePlatform))).filter(p=>!['抖音','小红书','视频号'].includes(p))].map(p=><option key={p} value={p}>{p}</option>)}</select><select aria-label="列表排序" value={sort} onChange={e=>setSort(e.target.value)}><option value="collected">按采集时间倒序</option><option value="transcript_sync">是否同步逐字稿按时间倒序</option><option value="likes">按点赞排序</option><option value="multiplier">按爆款指标</option><option value="reference">按综合参考分</option><option value="date">按发布时间</option><option value="comments">按评论排序</option></select><div className="search-box"><Search size={15}/><input aria-label="搜索素材" placeholder={isAdmin ? "搜标题、文案、博主或获取人" : "搜标题、文案或博主"} value={q} onChange={e=>setQ(e.target.value)}/></div></div></div>
      {(active || processingTranscripts) && <CartoonLoading compact text={active ? '搜索任务正在后台执行，内容与评论将自动刷新，请稍等…' : '逐字稿正在后台提取与同步，点击「调用写手」可看详情，请稍等…'} />}
      {materialsError && !rows.length && <div className="button-row"><p className="error-text" role="alert">素材列表读取失败：{materialsError}</p><button type="button" onClick={reloadMaterials}>重新加载</button></div>}
      {materialsLoading && !rows.length ? <CartoonLoading text="正在加载爆款素材，请稍等…" /> : shown.length?<div className="table-scroll"><table className="topics-table"><thead><tr><th>素材 / 来源博主</th>{isAdmin && <th>获取人</th>}<th>发布时间</th><th>互动数据</th><th>爆款指标</th><th>操作</th></tr></thead><tbody>{materialPage.items.map(r=>{
        const a=authors.find(a=>a.id===r.author_id),d=r.discovery||{};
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
                  ? '作品信息已同步（缺逐字稿）'
                  : '未同步';
        const syncStateError = r.transcript_feishu_status === 'failed' || r.transcript_feishu_status === 'conflict';
        const canRetryTranscriptFeishu = !r.read_only && feishuReady && r.transcript_status === 'completed'
          && r.transcript_feishu_status && !['synced', 'pending'].includes(r.transcript_feishu_status);
        const materialLeads = leadsByMaterial.get(r.id) || [];
        const effectiveLeadCount = materialLeads.filter(l => l.effective_demand).length;
        const highLeadCount = materialLeads.filter(l => ['S', 'A'].includes(String(l.lead_grade || ''))).length;
        const leadsOpen = !!expandedLeads[r.id];
        const activeLeadFilter = leadFilterByMaterial[r.id] || 'all';
        const shownMaterialLeads = materialLeads.filter(l =>
          activeLeadFilter === 'all'
            ? true
            : activeLeadFilter === 'effective'
              ? Boolean(l.effective_demand)
              : ['S', 'A'].includes(String(l.lead_grade || '')),
        );
        return <Fragment key={r.id}><tr>
        <td><div className="topic-material"><div className="topic-cover">{r.cover?<img src={r.cover} loading="lazy" referrerPolicy="no-referrer" alt="作品封面" onError={e=>{e.currentTarget.style.display='none'}}/>:<span>素材</span>}</div><div><strong className="table-title">{r.title}</strong><small><span className="badge">{sourcePlatform(r)}</span> <button className="text-button" onClick={()=>c.go('authors')}>{a?.title||r.author||'未记录作者'}</button> · 粉丝 {count(a?.followers)} · {r.duration!=null?`${r.duration}秒`:'时长未知'}</small><small>
          来源词：{sourceKeyword ? <mark className="topic-source-keyword">{sourceKeyword}</mark> : (r.legacy_source ? '保险行业历史存档' : '手工录入')}
        </small><div className="button-row">{r.source?.startsWith('https://')&&<a href={r.source} target="_blank" rel="noreferrer">看原内容 <ExternalLink size={12}/></a>}<Badge value={r.status}/></div></div></div></td>
        {isAdmin && <td className="topic-collector"><strong>{r.collector_name || '—'}</strong></td>}
        <td>{date(r.published_at)}<small>采集：{r.collected_at?fmt(r.collected_at):r.legacy_source?'历史存档（采集时间未知）':'手工记录'}</small></td>
        <td>
          <div className="topic-metrics">
            <strong>赞 {count(r.likes)} · 评 {count(r.comments_count)}</strong>
            <small>藏 {count(r.collects)} · 转 {count(r.shares)} · 播 {count(r.plays)}</small>
            <div className="topic-comment-sub">
              <small className={r.comments_status==='failed'?'error-text':'muted'} title={r.comments_error||''}>
                已入库评论 {r.collected_comments||0} 条 · {commentLabel(r)}
              </small>
              <button
                type="button"
                className={'text-button topic-leads-toggle' + (leadsOpen ? ' is-open' : '')}
                aria-expanded={leadsOpen}
                onClick={() => setExpandedLeads(prev => ({ ...prev, [r.id]: !prev[r.id] }))}
              >
                <span>{leadsOpen ? '收起客户线索' : '查看客户线索'}</span>
                {materialLeads.length > 0 && <span className="topic-leads-count">{materialLeads.length}</span>}
                <ChevronDown size={13} className="topic-leads-chevron" />
              </button>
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
              {viral.reasons.length > 0 ? viral.reasons.map(item => (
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
        <td><div className="topic-actions"><button className="text-button" onClick={()=>setWriting(r)}>调用写手</button>{r.read_only?<small>共享 · 只读</small>:<button className="text-button" onClick={()=>c.run(()=>patch(`/records/materials/${r.id}`,{status:r.status==='excluded'?'new':'excluded'}),'素材状态已更新')}>{r.status==='excluded'?'恢复':'不要'}</button>}{transcript&&<small className={r.transcript_status==='failed'?'error-text':'muted'} title={r.transcript_status==='failed'?(r.transcript_error||'逐字稿提取失败'):(r.transcript_stage||'')}>{transcript}</small>}{r.transcript_status==='failed'&&!r.read_only&&<button type="button" className="text-button" onClick={async()=>{await c.run(()=>post(`/materials/${r.id}/transcript?background=true`,{}),'已重新加入逐字稿提取队列');setPulse(v=>v+1)}}>重试提取</button>}<small className={syncStateError?'error-text':(transcriptIncomplete&&r.feishu_synced_at?'muted':undefined)} title={r.transcript_feishu_message||''}>{syncStateLabel}</small>{canRetryTranscriptFeishu&&<button type="button" className="text-button" onClick={async()=>{await c.run(()=>post(`/materials/${r.id}/transcript/feishu`,{}),'已提交逐字稿同步');setPulse(v=>v+1)}}>重新同步</button>}{r.transcript_status==='completed'&&c.can('reports')&&<button className="text-button" onClick={()=>c.go('reports',r.id)}>数据复盘</button>}</div></td>
      </tr>
      {leadsOpen && (
        <tr className="topic-leads-drawer-row">
          <td colSpan={isAdmin ? 6 : 5}>
            <div className="topic-leads-drawer" role="region" aria-label={`${r.title} 客户评论`}>
              <div className="topic-leads-drawer-head">
                <div className="topic-leads-drawer-title">
                  <strong>客户评论</strong>
                  <span className="muted">共 {materialLeads.length} 条 · 有效需求 {effectiveLeadCount} 条</span>
                </div>
                <div className="topic-leads-drawer-filters">
                  <button
                    type="button"
                    className={'topic-leads-pill' + (activeLeadFilter === 'all' ? ' active' : '')}
                    onClick={() => setLeadFilterByMaterial(prev => ({ ...prev, [r.id]: 'all' }))}
                  >全部 {materialLeads.length}</button>
                  <button
                    type="button"
                    className={'topic-leads-pill' + (activeLeadFilter === 'effective' ? ' active' : '')}
                    onClick={() => setLeadFilterByMaterial(prev => ({ ...prev, [r.id]: 'effective' }))}
                  >有效需求 {effectiveLeadCount}</button>
                  <button
                    type="button"
                    className={'topic-leads-pill' + (activeLeadFilter === 'high' ? ' active' : '')}
                    onClick={() => setLeadFilterByMaterial(prev => ({ ...prev, [r.id]: 'high' }))}
                  >S/A级 {highLeadCount}</button>
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => setExpandedLeads(prev => ({ ...prev, [r.id]: false }))}
                  >收起</button>
                </div>
              </div>
              {shownMaterialLeads.length > 0 ? (
                <div className="topic-leads-drawer-list">
                  {shownMaterialLeads.map(lead => {
                    const gVal = String(lead.lead_grade || 'C');
                    return (
                      <article className="topic-lead-item" data-lead-id={lead.id} key={lead.id}>
                        <div className="topic-lead-head">
                          <div className="topic-lead-badges">
                            <strong>{lead.title || '平台评论用户'}</strong>
                            <span className={`lead-grade-chip lead-grade-${gVal}`}>{gVal}级 · {Number(lead.lead_score || 0)}分</span>
                            <span className="badge">{lead.contactable === false ? '研究评论' : '人工登记/已标记'}</span>
                            <Badge value={lead.content_type || '待核实'} />
                            <Badge value={lead.intent || '待核实'} />
                            {lead.effective_demand && <span className="badge good">有效需求</span>}
                            {lead.ai_reviewed && <span className="lead-ai-badge">AI已复判</span>}
                            {lead.manual_labels?.length > 0 && <span className="badge">人工修正</span>}
                          </div>
                          <div className="topic-lead-actions">
                            {!lead.read_only && (
                              <button
                                type="button"
                                className="text-button"
                                disabled={Boolean(aiReviewBusyId)}
                                onClick={() => void runSingleAiReview(lead)}
                              >
                                <Sparkles size={12} /> {aiReviewBusyId === lead.id ? '复判中…' : 'AI复判'}
                              </button>
                            )}
                            <button type="button" className="text-button" onClick={() => setEditingLead(lead)}>
                              {lead.read_only ? '查看' : '编辑'}
                            </button>
                            {lead.effective_demand && c.can('drafts') && (
                              <button type="button" className="text-button" onClick={() => setTopicLead(lead)}>
                                转为选题
                              </button>
                            )}
                          </div>
                        </div>
                        <p className="topic-lead-body">{lead.body || '未记录原话'}</p>
                        <div className="topic-lead-meta">
                          <span>{lead.analysis_basis || lead.intent_basis || '标签待核实'}</span>
                          {lead.ai_suggested_action && <span className="lead-ai-tip">AI建议：{lead.ai_suggested_action}</span>}
                          <span>
                            赞 {lead.likes ?? '—'}
                            {lead.reply_count != null ? ` · 回复 ${lead.reply_count}` : ''}
                            {lead.published_at ? ` · ${new Date(Number(lead.published_at) * 1000).toLocaleString('zh-CN')}` : ''}
                          </span>
                        </div>
                      </article>
                    );
                  })}
                </div>
              ) : (
                <p className="muted topic-leads-empty">
                  {materialLeads.length === 0 ? '该素材暂无已入库的客户评论。' : '当前筛选条件下暂无匹配评论。'}
                </p>
              )}
            </div>
          </td>
        </tr>
      )}
      </Fragment>})}</tbody></table></div>:<Empty title="暂无符合条件的素材" body="在上方选择平台并搜索关键词，内容和评论会自动入库。"/>}
      <Pagination label="爆款素材" state={materialPage} />
      <details className="topic-criteria"><summary>爆款指标怎么算？</summary><DiscoveryRules version={c.version}/></details>
    </Card>
    {isAdmin && <Card title="采集与同步记录" subtitle="同一任务自动搜索并采集评论；重试会按原范围重新调用并去重，不会无限补采。" action={<button className="icon-button" aria-label="刷新采集记录" onClick={()=>setPulse(v=>v+1)}><RefreshCw size={16}/></button>}>
      {runs.length ? <div className="table-scroll"><table>
        <thead><tr><th>任务 / 范围</th><th>状态</th><th>调用 / 处理</th><th>结果说明</th><th>时间</th></tr></thead>
        <tbody>{runPage.items.map(r => {
          const isFeishu = r.task === 'feishu_sync';
          const platformNames = isFeishu ? [] : r.options?.material_id
            ? rows.filter(m => m.id === r.options.material_id).map(sourcePlatform)
            : (r.options?.platforms || ['douyin']).map((p: string) => PLATFORMS.find(([id]) => id === p)?.[1] || p);
          return <tr key={r.id}>
            <td><strong>{isFeishu ? '飞书三表同步' : r.options?.material_id ? '作品评论补采' : r.options?.keywords}</strong><small>{platformNames.join(' · ')}</small></td>
            <td><Badge value={r.status}/>{['failed', 'partial'].includes(r.status) && <button className="text-button" onClick={() => c.run(() => post('/collection/retry/' + r.id, {}), '已提交重试任务')}>手动重试</button>}</td>
            <td><span>{isFeishu ? '飞书 API' : 'TikHub'} 已调用 {count(r.calls ?? 0)} 次</span>
              {!isFeishu && r.estimated_calls > 0 && <small>采集预计上界 {count(r.estimated_calls)} 次</small>}
              <small>{isFeishu ? `已同步 ${r.processed || 0} 条` : `${r.materials || 0} 作品 / ${r.authors || 0} 博主 / ${r.comments || 0} 评论处理`}</small>
            </td>
            <td><span className={r.error ? 'error-text' : 'muted'}>{r.error || r.progress || '等待后台执行'}</span>{r.conflict && <details><summary>查看字段差异</summary><pre className="sync-conflict">{JSON.stringify(r.conflict, null, 2)}</pre></details>}{r.sync_run_id && <small>另有飞书同步任务</small>}</td>
            <td>{fmt(r.created_at)}</td>
          </tr>;
        })}</tbody>
      </table></div> : <Empty title="暂无采集记录" body="提交后显示搜索和评论入库进度、调用次数与错误。"/>}
      <Pagination label="采集与同步记录" state={runPage} />
    </Card>}
    <Notice>评论自动按平台ID去重入库，可在每条素材的「查看客户线索」中直接下拉展开查看与复判；意向需人工核实。作品描述不等于语音逐字稿。</Notice>
    {writing&&<MaterialWriterDialog c={c} material={writing} preferredWriter={c.preferredWriter} onClose={()=>{setWriting(null);setPulse(value=>value+1)}}/>}
    {editingLead && (
      <Modal title={editingLead.read_only ? '查看评论线索' : '编辑评论线索'} onClose={() => { if (!leadSaving) setEditingLead(null); }}>
        <form onSubmit={saveLeadEdit}>
          <Field label="评论用户"><input name="title" defaultValue={editingLead.title || ''} disabled={editingLead.read_only || leadSaving} required /></Field>
          <Field label="评论原话"><textarea name="body" rows={3} defaultValue={editingLead.body || ''} disabled={editingLead.read_only || leadSaving} /></Field>
          <div className="two-columns">
            <Field label="评论类型">
              <select name="content_type" defaultValue={editingLead.content_type || '待核实'} disabled={editingLead.read_only || leadSaving}>
                {LEAD_TYPES.map(v => <option key={v} value={v}>{v}</option>)}
              </select>
            </Field>
            <Field label="咨询意向">
              <select name="intent" defaultValue={editingLead.intent || '待核实'} disabled={editingLead.read_only || leadSaving}>
                {LEAD_INTENTS.map(v => <option key={v} value={v}>{v}</option>)}
              </select>
            </Field>
            <Field label="线索等级">
              <select name="lead_grade" defaultValue={editingLead.lead_grade || 'C'} disabled={editingLead.read_only || leadSaving}>
                {LEAD_GRADES.map(v => <option key={v} value={v}>{v}级</option>)}
              </select>
            </Field>
            <Field label="跟进阶段">
              <select name="status" defaultValue={editingLead.status || 'new'} disabled={editingLead.read_only || leadSaving}>
                {LEAD_FOLLOWUP.map(v => <option key={v} value={v}>{STATE[v] || v}</option>)}
              </select>
            </Field>
          </div>
          {!editingLead.read_only && (
            <div className="modal-actions">
              <button type="button" disabled={leadSaving} onClick={() => setEditingLead(null)}>取消</button>
              <button className="primary" type="submit" disabled={leadSaving}>{leadSaving ? '保存中…' : '保存'}</button>
            </div>
          )}
        </form>
      </Modal>
    )}
    {topicLead && (
      <Modal title="由评论转为选题" onClose={() => { if (!leadSaving) setTopicLead(null); }}>
        <form onSubmit={createTopicFromLead}>
          <p className="muted">来源评论：{topicLead.body}</p>
          <Field label="选题稿标题">
            <input name="title" required maxLength={80} defaultValue={String(topicLead.body || '').slice(0, 16)} disabled={leadSaving} />
          </Field>
          <div className="modal-actions">
            <button type="button" disabled={leadSaving} onClick={() => setTopicLead(null)}>取消</button>
            <button className="primary" type="submit" disabled={leadSaving}>{leadSaving ? '创建中…' : '创建选题稿'}</button>
          </div>
        </form>
      </Modal>
    )}
    {usageOpen&&<Modal title={isAdmin ? "采集服务调用明细（全员）" : "采集服务调用明细（当前账号）"} onClose={()=>setUsageOpen(false)}>
      <div className="button-row" style={{marginBottom: 12, justifyContent: 'space-between', flexWrap: 'wrap'}}>
        <label style={{display: 'flex', alignItems: 'center', gap: 8, fontSize: 13}}>
          <span>统计日期（北京时间）：</span>
          <input type="date" value={usageDate} onChange={e => { setUsageDate(e.target.value); void loadUsageLog(e.target.value); }} />
        </label>
        <button type="button" onClick={() => void loadUsageLog(usageDate)} disabled={usageLoading}><RefreshCw size={14}/>刷新明细</button>
      </div>
      <Notice>关键词搜索、评论/博主采集，以及视频逐字稿提取（含点击「调用写手」触发提取、后台队列自动重试）调用上游平台均计入所属账号当日配额。</Notice>
      {usageError && <p className="error-text" role="alert">{usageError}</p>}
      {usageLoading && !usageData ? <CartoonLoading compact text="正在查询调用明细，请稍等…" /> : usageData ? <>
        {usageData.summary?.length ? <div className="table-scroll" style={{marginTop: 12, marginBottom: 12}}><table>
          <thead><tr><th>调用用户</th><th>当日已用</th><th>首次调用时间</th><th>最近调用时间</th></tr></thead>
          <tbody>{usageData.summary.map((s: Row, idx: number) => <tr key={s.user_id || idx}>
            <td><strong>{s.user_name}</strong>{s.role && s.role !== 'system' && <small> · {s.role === 'admin' ? '管理员' : s.role === 'leader' ? '团队长' : '成员'}</small>}</td>
            <td><strong>{count(s.calls)}</strong> / {count(s.daily_budget)} 次</td>
            <td>{s.first_call_at ? fmt(s.first_call_at) : '—'}</td>
            <td>{s.last_call_at ? fmt(s.last_call_at) : '—'}</td>
          </tr>)}</tbody>
        </table></div> : <Empty title="该日期暂无调用记录" body="切换上方日期可查看历史调用明细。"/>}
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
    {modal&&<Modal title="新增素材" onClose={()=>{if(!importingLink)setModal(false)}}>
      <form onSubmit={async e=>{
        e.preventDefault();
        if(!linkInput.trim()||importingLink)return;
        setImportingLink(true);
        try{
          const res=await c.run(()=>post('/materials/import-link',{source:linkInput.trim()}));
          if(res){
            c.notify(res.notice||'素材已通过来源链接匹配加入');
            setLinkInput('');
            setModal(false);
            setBudgetPulse(v=>v+1);
          }
        }finally{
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
            onChange={e=>setLinkInput(e.target.value)}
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
          <button type="button" disabled={importingLink} onClick={()=>setModal(false)}>取消</button>
          <button className="primary" type="submit" disabled={importingLink||!linkInput.trim()}>{importingLink?'正在匹配加入…':'加入'}</button>
        </div>
      </form>
      <details className="manual-fallback-details">
        <summary>没有来源链接？展开手工填写</summary>
        <form onSubmit={e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.currentTarget));c.run(async()=>{await post('/records/materials',data);setModal(false)},'素材已保存')}}>
          <Field label="标题"><input name="title" required disabled={importingLink}/></Field>
          <Field label="正文 / 原话"><textarea name="body" rows={4} disabled={importingLink}/></Field>
          <Field label="作者"><input name="author" disabled={importingLink}/></Field>
          <Field label="来源平台"><select name="platform" disabled={importingLink}><option>抖音</option><option>小红书</option><option>视频号</option><option>公众号</option><option>其他</option></select></Field>
          <Field label="来源链接（可选）"><input name="source" disabled={importingLink}/></Field>
          <div className="modal-actions"><button type="submit" disabled={importingLink}>手工保存素材</button></div>
        </form>
      </details>
    </Modal>}
  </>;
}
