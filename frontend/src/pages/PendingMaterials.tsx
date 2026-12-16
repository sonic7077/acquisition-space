import { useEffect, useState } from 'react';
import { ExternalLink, Loader2, MessageSquareText, RefreshCw, Search } from 'lucide-react';
import { patch, post, type Row } from '../api';
import { Badge, Card, Empty, fmt } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import { Pagination, usePagination } from '../components/Pagination';
import { type Ctx, useRows, useRowsState } from '../context';
import MaterialLeadsModal from './MaterialLeadsModal';
import MaterialWriterDialog, { type WriterPreference } from './MaterialWriterDialog';
import {
  authorMissingFollowers,
  canRefreshAuthorProfile,
  collectedTime,
  commentLabel,
  compareViral,
  count,
  describePublishedAge,
  describeViral,
  formatDuration,
  isManualMaterial,
  manualAuthorDisplay,
  sourcePlatform,
  transcriptLabel,
  transcriptSynced,
  transcriptSyncTime,
} from './materialHelpers';

export default function PendingMaterials(
  c: Ctx & {
    preferredWriter?: WriterPreference | null;
    onSearchFromTopic?: (keywords: string, autoRun: boolean) => void;
  },
) {
  const [pulse, setPulse] = useState(0);
  const [q, setQ] = useState('');
  const [source, setSource] = useState('all');
  const [sort, setSort] = useState('collected');
  const [writing, setWriting] = useState<{ material: Row; topicLead?: Row | null; topicTitle?: string } | null>(null);
  const [leadsMaterial, setLeadsMaterial] = useState<Row | null>(null);
  const [rowActionBusy, setRowActionBusy] = useState<{ id: string; action: string; label: string } | null>(null);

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

  const pendingRows = materials.filter((r) => r.status === 'pending_rewrite');
  const transcriptPending = (r: Row) =>
    ['queued', 'running'].includes(r.transcript_status) || r.transcript_feishu_status === 'pending';
  const processingTranscripts = pendingRows.some(transcriptPending);

  useEffect(() => {
    if (!processingTranscripts) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') setPulse((v) => v + 1);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [processingTranscripts]);

  const isAdmin = c.me.role === 'admin';
  const shown = pendingRows
    .filter(
      (r) =>
        (source === 'all' || sourcePlatform(r) === source)
        && `${r.title} ${r.body || ''} ${authors.find((a) => a.id === r.author_id)?.title || r.author || ''} ${isAdmin ? (r.collector_name || '') : ''} ${(r.keywords || [r.keyword]).join(' ')}`
          .toLowerCase()
          .includes(q.toLowerCase()),
    )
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
    );
  const pageState = usePagination(shown, JSON.stringify([q, source, sort]));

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
          <CartoonLoading compact text="部分待处理素材的逐字稿正在后台提取与同步，点击「调用写手」可看详情，请稍等…" />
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
                {pageState.items.map((r) => {
                  const a = authors.find((item) => item.id === r.author_id);
                  const d = r.discovery || {};
                  const viral = describeViral(r, d);
                  const pubAge = describePublishedAge(r.published_at);
                  const sourceKeyword = r.keywords?.join('、') || r.keyword;
                  const transcript = transcriptLabel(r);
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
                          ? '历史采集未拉取小红书博主详情，点击右侧「刷新」或前往「对标博主」页一键补全'
                          : platName === '视频号'
                            ? '微信视频号默认搜索不返回粉丝数，可点击右侧「刷新」尝试获取（部分账号未公开）'
                            : '历史采集或当日配额耗尽时未补齐抖音作者详情，点击右侧「刷新」或前往「对标博主」页一键补全'))
                      : '';
                  return (
                    <tr key={r.id} className={isRowBusy ? 'is-row-busy' : undefined}>
                      <td>
                        <div className="topic-material">
                          <div className="topic-cover">
                            {r.cover ? (
                              <img
                                src={r.cover}
                                loading="lazy"
                                referrerPolicy="no-referrer"
                                alt="作品封面"
                                onError={(e) => {
                                  e.currentTarget.style.display = 'none';
                                }}
                              />
                            ) : (
                              <span>素材</span>
                            )}
                          </div>
                          <div>
                            <strong className="table-title">{r.title}</strong>
                            <small>
                              <span className="badge">{platName}</span>{' '}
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
                                  · <span title={r.duration != null && Number(r.duration) > 0 ? `原视频时长约 ${Math.round(Number(r.duration))} 秒` : '暂无视频时长信息'}>{formatDuration(r.duration)}</span>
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
                            </div>
                          </div>
                        </div>
                      </td>
                      {isAdmin && (
                        <td className="topic-collector">
                          <strong>{r.collector_name || '—'}</strong>
                        </td>
                      )}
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
                          {pubAge.dateText && <small className="topic-publish-date">{pubAge.dateText}</small>}
                        </div>
                      </td>
                      <td>
                        <div className="topic-metrics">
                          <strong>
                            赞 {count(r.likes)} · 评 {count(r.comments_count)}
                          </strong>
                          <small>
                            藏 {count(r.collects)} · 转 {count(r.shares)} · 播 {count(r.plays)}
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
                            {d.excluded_reason && <span className="badge">{d.excluded_reason}</span>}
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
                          <div className="viral-metrics-inline">
                            <span>
                              倍数 <strong>{d.multiplier != null ? `${d.multiplier.toFixed(1)}倍` : '待补样本'}</strong>
                            </span>
                            <span>
                              评赞比 <strong>{d.comment_ratio != null ? `${(d.comment_ratio * 100).toFixed(1)}%` : '—'}</strong>
                            </span>
                            <span>
                              爆款分 <strong>{d.reference_score != null ? Number(d.reference_score).toFixed(2) : '—'}</strong>
                            </span>
                          </div>
                        </div>
                      </td>
                      <td>
                        <div className="topic-actions">
                          <button className="text-button" onClick={() => setWriting({ material: r })}>
                            调用写手
                          </button>
                          {!r.read_only && (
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
                          {r.transcript_status === 'completed' && c.can('reports') && (
                            <button className="text-button" onClick={() => c.go('reports', r.id)}>
                              数据复盘
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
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
    </>
  );
}
