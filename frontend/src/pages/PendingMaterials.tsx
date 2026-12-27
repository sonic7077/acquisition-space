import { useEffect, useMemo, useState } from 'react';
import { ExternalLink, FileText, Loader2, MessageSquareText, RefreshCw, Search } from 'lucide-react';
import { patch, post, type Row } from '../api';
import { Badge, Card, Empty, fmt } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import ImageLightbox, { type LightboxImage } from '../components/ImageLightbox';
import { Pagination, usePagination } from '../components/Pagination';
import { type Ctx, useRows, useRowsState } from '../context';
import MaterialLeadsModal from './MaterialLeadsModal';
import MaterialWriterDialog, { type WriterPreference } from './MaterialWriterDialog';
import {
  authorMissingFollowers,
  canOpenMaterialReport,
  canRefreshAuthorProfile,
  collectedTime,
  commentLabel,
  compareViral,
  count,
  describePublishedAge,
  describeViral,
  draftTimestamp,
  formatDuration,
  isManualMaterial,
  manualAuthorDisplay,
  platformBadgeClass,
  resolveDraftMaterialId,
  resolveMaterialCoverSrc,
  scrollMaterialRowIntoView,
  sourcePlatform,
  transcriptLabel,
  transcriptSynced,
  transcriptSyncTime,
} from './materialHelpers';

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
  const [writing, setWriting] = useState<{ material: Row; topicLead?: Row | null; topicTitle?: string } | null>(null);
  const [leadsMaterial, setLeadsMaterial] = useState<Row | null>(null);
  const [rowActionBusy, setRowActionBusy] = useState<{ id: string; action: string; label: string } | null>(null);
  const [pendingJumpId, setPendingJumpId] = useState<string | null>(c.initialMaterialId || null);
  const [highlightedRow, setHighlightedRow] = useState<{ id: string; section: 'pending' | 'generated' } | null>(null);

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
    () => materials.filter((r) => r.status === 'pending_rewrite'),
    [materials],
  );
  const generatedRows = useMemo(
    () =>
      materials.filter(
        (r) => r.status !== 'excluded' && (r.status === 'adopted' || (draftsByMaterial.get(r.id)?.length || 0) > 0),
      ),
    [materials, draftsByMaterial],
  );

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
            <div
              className="topic-cover is-zoomable"
              role="button"
              tabIndex={0}
              title="点击放大查看作品封面"
              aria-label={`放大查看 ${r.title || '作品'} 封面`}
              onClick={() => coverSrc && setZoomCover({ src: coverSrc, alt: r.title || '作品封面', subtitle: `${platName} · ${a?.title || r.author || ''}` })}
              onKeyDown={(e) => {
                if ((e.key === 'Enter' || e.key === ' ') && coverSrc) {
                  e.preventDefault();
                  setZoomCover({ src: coverSrc, alt: r.title || '作品封面', subtitle: `${platName} · ${a?.title || r.author || ''}` });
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
            </div>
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
                {r.source?.startsWith('https://') && (
                  <a href={r.source} target="_blank" rel="noreferrer">
                    看原内容 <ExternalLink size={12} />
                  </a>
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
                <small className={r.comments_status === 'failed' ? 'error-text' : 'muted'} title={r.comments_error || ''}>
                  已入库评论 {r.collected_comments || 0} 条 · {commentLabel(r)}
                </small>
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
          <div className="topic-actions">
            <button
              type="button"
              className="text-button"
              onClick={() => setWriting({ material: r })}
            >
              调用写手
            </button>
            {section === 'generated' && matDrafts[0] && c.can('drafts') && (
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
                disabled={Boolean(rowActionBusy)}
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
            {section === 'generated' && !r.read_only && r.status !== 'pending_rewrite' && (
              <button
                type="button"
                className="text-button"
                disabled={Boolean(rowActionBusy)}
                onClick={() =>
                  void runRowAction(
                    r.id,
                    'requeue',
                    '正在将素材移回「待处理素材」，请稍等…',
                    () => patch(`/records/materials/${r.id}`, { status: 'pending_rewrite' }),
                    '已移回「待处理素材」',
                  )
                }
              >
                {isRowBusy && rowActionBusy?.action === 'requeue' ? <><Loader2 size={12} className="inline-spin" /> 处理中…</> : '移回待处理'}
              </button>
            )}
            {r.read_only && <small>共享 · 只读</small>}
            {transcript && (
              <small
                className={
                  r.transcript_status === 'failed'
                    ? 'error-text'
                    : ['queued', 'running'].includes(r.transcript_status)
                      ? 'transcript-inline-busy'
                      : 'muted'
                }
                title={r.transcript_status === 'failed' ? r.transcript_error || '逐字稿提取失败' : r.transcript_stage || ''}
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
                {isRowBusy && rowActionBusy?.action === 'retry_transcript'
                  ? <><Loader2 size={12} className="inline-spin" /> 提交中…</>
                  : '重试提取'}
              </button>
            )}
            {canOpenMaterialReport(r, a) && c.can('reports') && (
              <button type="button" className="text-button" onClick={() => c.go('reports', r.id)}>
                数据复盘
              </button>
            )}
          </div>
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
            <button type="button" className="icon-button" aria-label="刷新待处理素材" onClick={() => setPulse((v) => v + 1)}>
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
          <CartoonLoading compact text="部分素材的逐字稿正在后台提取与同步，点击「调用写手」可看详情，请稍等…" />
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
          }}
        />
      )}

      <ImageLightbox image={zoomCover} onClose={() => setZoomCover(null)} />
    </>
  );
}
