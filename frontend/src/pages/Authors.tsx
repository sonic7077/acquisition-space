import { Pagination, usePagination } from "../components/Pagination";
import { useState, type FormEvent } from 'react';
import { Plus, Search, ExternalLink, Link2, Loader2, RefreshCw } from 'lucide-react';
import { post, patch, type Row } from '../api';
import { Card, Empty, Field, Modal, Notice, fmt } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import { useRowsState, type Ctx } from '../context';
import { authorMissingFollowers, canRefreshAuthorProfile } from './materialHelpers';
const tiers=['未分层','头部同行','低粉黑马','跨界结构'];
const count=(v:any)=>v==null?'未知':Number(v).toLocaleString('zh-CN');
const hasMissingFollowers=(r: Row)=>authorMissingFollowers(r);
const canRefreshAuthor=(r: Row)=>canRefreshAuthorProfile(r);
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
export default function Authors(c:Ctx) {
  const { rows, loading, error, reload } = useRowsState('/records/authors', c.version);
  const [q,setQ]=useState(''),[disabledQ,setDisabledQ]=useState(''),[platform,setPlatform]=useState('all'),[state,setState]=useState('all'),[modal,setModal]=useState<Row|null>(null),[busy,setBusy]=useState(false),[linkInput,setLinkInput]=useState(''),[togglingAuthor,setTogglingAuthor]=useState<{id:string;nextEnabled:boolean;label:string}|null>(null),[refreshingAuthor,setRefreshingAuthor]=useState<{id:string;label:string}|null>(null),[backfilling,setBackfilling]=useState(false);
  const actionLocked = Boolean(togglingAuthor || refreshingAuthor || backfilling);
  async function toggleAuthorEnabled(author: Row) {
    if (actionLocked || author.read_only) return;
    const nextEnabled = author.enabled === false;
    setTogglingAuthor({
      id: author.id,
      nextEnabled,
      label: nextEnabled
        ? `正在恢复博主「${author.title}」，请稍等…`
        : `正在停用博主「${author.title}」，已移至下方停用列表…`,
    });
    try {
      await c.run(
        () => patch('/records/authors/' + author.id, { enabled: nextEnabled }),
        nextEnabled
          ? `已恢复博主「${author.title}」，已移回上方对标列表并重新纳入搜索`
          : `已停用博主「${author.title}」，已移至下方停用卡片，后续搜索将不再采集其内容`,
      );
    } finally {
      setTogglingAuthor(null);
    }
  }
  async function refreshSingleAuthor(author: Row) {
    if (actionLocked || !canRefreshAuthor(author)) return;
    setRefreshingAuthor({
      id: author.id,
      label: `正在获取博主「${author.title}」最新粉丝数与资料，请稍等…`,
    });
    try {
      const res = await c.run(() => post('/authors/' + author.id + '/refresh-profile', {}));
      if (res?.notice) c.notify(res.notice);
    } finally {
      setRefreshingAuthor(null);
    }
  }
  const activeRows = rows.filter((r) => r.enabled !== false);
  const disabledRows = rows.filter((r) => r.enabled === false);
  const refillableRows = activeRows.filter((r) =>
    hasMissingFollowers(r)
    && canRefreshAuthor(r)
    && (platform === '视频号' ? r.platform === '视频号' : (platform === 'all' ? (r.platform === '抖音' || r.platform === '小红书') : r.platform === platform)),
  );
  async function backfillMissing() {
    if (actionLocked || !refillableRows.length) return;
    setBackfilling(true);
    try {
      const res = await c.run(() => post('/authors/backfill-followers', {
        limit: Math.min(20, refillableRows.length),
        platform: platform === 'all' ? null : platform,
        include_channels: platform === '视频号',
      }));
      if (res?.notice) c.notify(res.notice);
    } finally {
      setBackfilling(false);
    }
  }
  const sortAuthors = (a: Row, b: Row) =>
    Number(!!b.is_own) - Number(!!a.is_own)
    || String(b.last_discovered_at || b.created_at).localeCompare(String(a.last_discovered_at || a.created_at));
  const qNorm = q.trim().toLowerCase();
  const shown = activeRows
    .filter(
      (r) =>
        (platform === 'all' || r.platform === platform)
        && (state === 'all' || (state === 'own' && r.is_own) || (state === 'enabled' && !r.is_own))
        && (!qNorm || String(r.title || '').toLowerCase().includes(qNorm)),
    )
    .sort(sortAuthors);
  const disabledQNorm = disabledQ.trim().toLowerCase();
  const shownDisabled = disabledRows
    .filter((r) => !disabledQNorm || String(r.title || '').toLowerCase().includes(disabledQNorm))
    .sort(sortAuthors);
  const authorPage = usePagination(shown, JSON.stringify([qNorm, platform, state]));
  const disabledPage = usePagination(shownDisabled, disabledQNorm);
  const detectedPlatform = detectLinkPlatform(linkInput);
  function openCreateModal() {
    setLinkInput('');
    setModal({});
  }
  async function submitEdit(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();const f=new FormData(e.currentTarget),data={...Object.fromEntries(f),enabled:f.has('enabled'),is_own:f.has('is_own')};
    setBusy(true);
    try {
      await c.run(async()=>{if(modal?.id)await patch('/records/authors/'+modal.id,data);else await post('/records/authors',data);setModal(null)},'博主管理信息已保存');
    } finally {
      setBusy(false);
    }
  }
  async function submitImportLink(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!linkInput.trim() || busy) return;
    const f = new FormData(e.currentTarget);
    setBusy(true);
    try {
      const res = await c.run(
        () => post('/authors/import-link', {
          source: linkInput.trim(),
          tier: String(f.get('tier') || '未分层'),
          note: String(f.get('note') || ''),
          enabled: f.has('enabled'),
          is_own: f.has('is_own'),
        }),
      );
      if (res) {
        c.notify(res.notice || '博主已通过来源链接匹配加入');
        setLinkInput('');
        setModal(null);
      }
    } finally {
      setBusy(false);
    }
  }
  const renderAuthorRow = (r: Row, isDisabledCard: boolean) => {
    const isToggleBusy = togglingAuthor?.id === r.id;
    const isRefreshBusy = refreshingAuthor?.id === r.id;
    const isRowBusy = isToggleBusy || isRefreshBusy;
    const missingFollowers = hasMissingFollowers(r);
    const followersText = missingFollowers ? '—' : count(r.followers);
    const followersTip = missingFollowers
      ? (r.followers_unavailable_reason
        || (r.platform === '小红书'
          ? '历史采集未拉取小红书博主详情，点击右侧「刷新粉丝」或上方「补全缺失粉丝数」可立即补全'
          : r.platform === '视频号'
            ? '微信视频号搜索不返回粉丝数，可点击右侧「刷新粉丝」尝试获取（部分账号未公开）'
            : '历史采集或当日配额耗尽时未补齐抖音作者详情，点击右侧「刷新粉丝」或上方「补全缺失粉丝数」可立即补全'))
      : '';
    const needsMoreSamples = r.sample_median_likes == null && Number(r.sample_count || 0) < 3;
    const medianText = r.sample_median_likes != null ? count(r.sample_median_likes) : (needsMoreSamples ? '需≥3条作品' : '未知');
    const medianTip = needsMoreSamples ? '单个博主需累计入库至少 3 条有效点赞作品后才计算样本中位赞，避免单条偶然数据拉偏基线' : '';
    const refreshable = !isDisabledCard && canRefreshAuthor(r);
    return (
      <tr key={r.id} className={isRowBusy ? 'is-row-busy' : undefined}>
        <td>
          <strong className="table-title">{r.title}</strong>
          <small>
            {r.platform || '平台未记录'}
            {r.is_own && <span className="badge" style={{ marginLeft: 6 }}>我的账号</span>}
          </small>
          {r.source?.startsWith('https://') && <a href={r.source} target="_blank" rel="noreferrer">来源链接 <ExternalLink size={12} /></a>}
          {r.note && <small>{r.note}</small>}
        </td>
        <td>
          <strong title={followersTip}>粉丝 {followersText}</strong>
          {missingFollowers && r.followers_unavailable_reason && <small className="muted">{r.followers_unavailable_reason}</small>}
          <small>已采作品 {r.work_count || 0} · 有效样本 {r.sample_count || 0}</small>
          <small title={medianTip}>样本中位赞 {medianText}</small>
          {r.legacy_baseline && <small>旧库中位赞 {count(r.legacy_baseline.median_likes)}（窗口未知，仅供核对）</small>}
        </td>
        <td>
          <small>命中词：{r.keywords?.join('、') || '未记录'}</small>
          <small>首次发现：{r.first_discovered_at ? fmt(r.first_discovered_at) : '未记录'}</small>
          <small>最近发现：{r.last_discovered_at ? fmt(r.last_discovered_at) : '未记录'}</small>
          <small>最近采集：{r.collected_at ? fmt(r.collected_at) : r.legacy_source ? '历史存档，非实时数据' : '手工登记'}</small>
        </td>
        <td>
          <div className="topic-actions">
            {isDisabledCard ? (
              <>
                {!r.read_only && (
                  <button type="button" className="text-button" disabled={actionLocked} onClick={() => void toggleAuthorEnabled(r)}>
                    {isToggleBusy ? <><Loader2 size={12} className="inline-spin" /> 恢复中…</> : '恢复'}
                  </button>
                )}
                <button type="button" className="text-button" onClick={() => setModal(r)}>{r.read_only ? '查看' : '查看 / 编辑'}</button>
              </>
            ) : (
              <>
                <button type="button" className="text-button" onClick={() => setModal(r)}>{r.read_only ? '查看' : '查看 / 编辑'}</button>
                {refreshable && (
                  <button type="button" className="text-button" disabled={actionLocked} onClick={() => void refreshSingleAuthor(r)}>
                    {isRefreshBusy ? <><Loader2 size={12} className="inline-spin" /> 刷新中…</> : '刷新粉丝'}
                  </button>
                )}
                {!r.read_only && (
                  <button type="button" className="text-button topic-action-pending" disabled={actionLocked} onClick={() => void toggleAuthorEnabled(r)}>
                    {isToggleBusy ? <><Loader2 size={12} className="inline-spin" /> 停用中…</> : '停用'}
                  </button>
                )}
              </>
            )}
          </div>
        </td>
      </tr>
    );
  };
  return <>
    <Notice>支持关键词搜索发现作品作者，也可点击「新增对标博主」粘贴博主主页或作品来源链接，系统自动检索匹配资料加载入库。</Notice>
    <Card
      title="对标博主列表"
      subtitle={`当前启用 ${activeRows.length} 位 · 筛选后 ${shown.length} 位${disabledRows.length > 0 ? ` · 另有 ${disabledRows.length} 位已停用（见下方卡片）` : ''}`}
      action={
        <div className="button-row">
          {refillableRows.length > 0 && (
            <button type="button" disabled={actionLocked} onClick={() => void backfillMissing()}>
              <RefreshCw size={15} className={backfilling ? 'inline-spin' : undefined} />
              {backfilling ? '正在补全粉丝数…' : `补全缺失粉丝数（${refillableRows.length}）`}
            </button>
          )}
          <button onClick={() => c.go('materials')}><Search size={15} />关键词发现博主</button>
          <button className="primary" onClick={openCreateModal}><Plus size={15} />新增对标博主</button>
        </div>
      }
    >
      <div className="toolbar authors-toolbar">
        <div className="authors-filter-group">
          <select aria-label="博主平台" value={platform} onChange={(e) => setPlatform(e.target.value)}>
            <option value="all">全部平台</option>
            {Array.from(new Set(['抖音', '小红书', '视频号', ...activeRows.map((r) => r.platform).filter(Boolean)])).map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
          <select aria-label="博主状态" value={state} onChange={(e) => setState(e.target.value)}>
            <option value="all">全部账号</option>
            <option value="enabled">启用的对标</option>
            <option value="own">我的账号</option>
          </select>
        </div>
        <div className="search-box authors-search-box">
          <Search size={15} />
          <input
            aria-label="搜索博主"
            value={q}
            placeholder="按博主名称模糊搜索"
            onChange={(e) => setQ(e.target.value)}
          />
        </div>
      </div>
      {togglingAuthor && <CartoonLoading compact floating text={togglingAuthor.label} />}
      {refreshingAuthor && <CartoonLoading compact floating text={refreshingAuthor.label} />}
      {backfilling && <CartoonLoading compact floating text={`正在批量补全缺失的博主粉丝数（本批最多 ${Math.min(20, refillableRows.length)} 位），请稍等…`} />}
      {loading && !rows.length ? (
        <CartoonLoading text="正在加载对标博主，请稍等…" />
      ) : error && !rows.length ? (
        <div className="empty">
          <p className="error-text" role="alert">{error}</p>
          <button type="button" onClick={reload}>重新加载</button>
        </div>
      ) : shown.length ? (
        <div className="table-scroll">
          <table className="authors-table">
            <thead>
              <tr>
                <th>博主 / 平台账号</th>
                <th>粉丝 / 作品样本</th>
                <th>发现记录</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>{authorPage.items.map((r) => renderAuthorRow(r, false))}</tbody>
          </table>
        </div>
      ) : (
        <Empty title="暂无匹配博主" body="通过关键词搜索作品发现作者，或点击「新增对标博主」粘贴来源链接直接加入。" />
      )}
      <Pagination label="对标博主" state={authorPage} />
    </Card>

    <Card
      title={`已停用的对标博主（${disabledRows.length}）`}
      subtitle="在上方点击「停用」的博主会集中存放在此处，搜索素材时自动跳过其内容；点击「恢复」可重新移回上方对标列表。"
      action={
        disabledRows.length > 0 ? (
          <div className="search-box authors-search-box">
            <Search size={15} />
            <input
              aria-label="搜索已停用博主"
              value={disabledQ}
              placeholder="按博主名称模糊搜索"
              onChange={(e) => setDisabledQ(e.target.value)}
            />
          </div>
        ) : undefined
      }
    >
      {shownDisabled.length ? (
        <>
          <div className="table-scroll">
            <table className="authors-table">
              <thead>
                <tr>
                  <th>博主 / 平台账号</th>
                  <th>粉丝 / 作品样本</th>
                  <th>发现记录</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>{disabledPage.items.map((r) => renderAuthorRow(r, true))}</tbody>
            </table>
          </div>
          <Pagination label="已停用的对标博主" state={disabledPage} />
        </>
      ) : (
        <p className="muted excluded-empty-hint">
          {disabledRows.length === 0
            ? '暂无已停用的对标博主。在上方列表点击「停用」后，博主会自动移至此处存放。'
            : '当前名称搜索条件下无匹配的已停用博主。'}
        </p>
      )}
    </Card>

    <Notice>已停用的博主在关键词搜索素材时将自动跳过，不再入库其新作品、不再采评与转写，也不占用采集名额；点击「恢复」可重新参与搜索与对标。历史已入库作品与评论仍保留查看。</Notice>
    {modal&&modal.id&&<Modal title={modal.read_only?'查看共享博主':'编辑博主'} onClose={()=>setModal(null)}><form onSubmit={submitEdit}><fieldset className="record-fields" disabled={modal.read_only}>
      <Field label="作者名称"><input name="title" required defaultValue={modal.title}/></Field>
      <Field label="简介"><textarea name="body" defaultValue={modal.body} rows={3}/></Field><Field label="来源链接或说明"><input name="source" defaultValue={modal.source}/></Field>
      <Field label="博主分层"><select name="tier" defaultValue={modal.tier||'未分层'}>{tiers.map(t=><option key={t}>{t}</option>)}</select></Field><Field label="博主备注"><textarea name="note" maxLength={2000} defaultValue={modal.note}/></Field>
      <label className="check-row"><input name="enabled" type="checkbox" defaultChecked={modal.enabled!==false}/>启用对标推荐</label><label className="check-row"><input name="is_own" type="checkbox" defaultChecked={modal.is_own}/>这是我的账号</label>{!modal.read_only && <div className="modal-actions"><button className="primary" disabled={busy}>保存博主</button></div>}</fieldset>
    </form></Modal>}
    {modal&&!modal.id&&<Modal title="新增博主" onClose={()=>{if(!busy)setModal(null)}}>
      <form onSubmit={submitImportLink}>
        <p className="muted link-import-hint">粘贴抖音、小红书、视频号或公众号的博主主页链接、作品链接或分享口令，点击「加入」后系统自动搜索并加载博主资料进入系统。</p>
        <Field label="来源链接">
          <textarea
            name="source"
            required
            rows={3}
            disabled={busy}
            value={linkInput}
            onChange={(e) => setLinkInput(e.target.value)}
            placeholder="粘贴博主主页链接、作品链接或完整分享口令，例如：https://www.douyin.com/user/... 或 https://xhslink.com/..."
          />
        </Field>
        {detectedPlatform && (
          <div className="link-detect-row">
            <span className="link-detect-badge"><Link2 size={12} /> 已识别来源：{detectedPlatform}</span>
          </div>
        )}
        <div className="link-import-meta">
          <Field label="博主分层">
            <select name="tier" disabled={busy} defaultValue="未分层">{tiers.map(t=><option key={t}>{t}</option>)}</select>
          </Field>
          <Field label="博主备注（可选）">
            <input name="note" disabled={busy} maxLength={2000} placeholder="可选：记录关注方向或对标原因"/>
          </Field>
        </div>
        <label className="check-row"><input name="enabled" type="checkbox" disabled={busy} defaultChecked/>启用对标推荐</label>
        <label className="check-row"><input name="is_own" type="checkbox" disabled={busy}/>这是我的账号</label>
        {busy && <CartoonLoading compact text="正在识别来源链接并搜索匹配博主资料，请稍等…" />}
        <div className="modal-actions">
          <button type="button" disabled={busy} onClick={()=>setModal(null)}>取消</button>
          <button className="primary" type="submit" disabled={busy || !linkInput.trim()}>{busy ? '正在匹配加入…' : '加入'}</button>
        </div>
      </form>
      <details className="manual-fallback-details">
        <summary>没有来源链接？展开手工登记</summary>
        <form onSubmit={submitEdit}>
          <Field label="作者名称"><input name="title" required disabled={busy}/></Field>
          <Field label="来源平台"><select name="platform" disabled={busy}><option>抖音</option><option>小红书</option><option>视频号</option><option>其他</option></select></Field>
          <Field label="平台账号ID（可选）"><input name="platform_id" disabled={busy}/></Field>
          <Field label="简介"><textarea name="body" rows={2} disabled={busy}/></Field>
          <Field label="来源说明（可选）"><input name="source" disabled={busy}/></Field>
          <Field label="博主分层"><select name="tier" defaultValue="未分层" disabled={busy}>{tiers.map(t=><option key={t}>{t}</option>)}</select></Field>
          <Field label="博主备注"><textarea name="note" maxLength={2000} rows={2} disabled={busy}/></Field>
          <label className="check-row"><input name="enabled" type="checkbox" defaultChecked disabled={busy}/>启用对标推荐</label>
          <label className="check-row"><input name="is_own" type="checkbox" disabled={busy}/>这是我的账号</label>
          <div className="modal-actions"><button type="submit" disabled={busy}>手工保存博主</button></div>
        </form>
      </details>
    </Modal>}
  </>;
}
