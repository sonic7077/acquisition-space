import { useEffect, useState } from 'react';
import { ArrowLeft, ExternalLink, FileEdit, Plus, RefreshCw, Search, Sparkles, X } from 'lucide-react';
import { api, post, type Row } from '../api';
import { Badge, Field, Modal } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import type { Ctx } from '../context';
import MaterialSourceModal from './MaterialSourceModal';
import { shouldPreviewSourceInModal, sourcePlatform } from './materialHelpers';

export default function MaterialLeadsModal({
  c,
  material,
  initialLeads = [],
  budgetExhausted,
  budgetNotice,
  onClose,
  onSearchKeywords,
  onRewriteWithTopic,
}: {
  c: Ctx;
  material: Row;
  initialLeads?: Row[];
  budgetExhausted?: boolean;
  budgetNotice?: string;
  onClose: () => void;
  onSearchKeywords: (keywords: string, autoRun: boolean) => void;
  onRewriteWithTopic: (material: Row, lead: Row, topicTitle: string) => void;
}) {
  const [leads, setLeads] = useState<Row[]>(() => initialLeads);
  const [loading, setLoading] = useState(() => initialLeads.length === 0);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [reloadTick, setReloadTick] = useState(0);
  const [recollecting, setRecollecting] = useState(false);
  const [recollectHint, setRecollectHint] = useState('');
  const [filter, setFilter] = useState<'all' | 'effective' | 'high'>('all');
  const [showSourcePreview, setShowSourcePreview] = useState(false);
  const [localBudgetState, setLocalBudgetState] = useState<{ exhausted: boolean; notice: string } | null>(null);
  const [quotaPopup, setQuotaPopup] = useState<string | null>(null);

  // Topic conversion flow (step 2 inside modal)
  const [topicLead, setTopicLead] = useState<Row | null>(null);
  const [topicTitle, setTopicTitle] = useState('');
  const [kwLoading, setKwLoading] = useState(false);
  const [kwError, setKwError] = useState('');
  const [kwSource, setKwSource] = useState<'ai' | 'rule' | ''>('');
  const [keywords, setKeywords] = useState<string[]>([]);
  const [selectedKeywords, setSelectedKeywords] = useState<string[]>([]);
  const [customKwInput, setCustomKwInput] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    const hasSeed = leads.length > 0;
    if (!hasSeed) setLoading(true);
    else setRefreshing(true);
    setError('');
    api<Row[]>(`/materials/${material.id}/leads`, { signal: controller.signal, cache: 'no-store' })
      .then((rows) => {
        if (controller.signal.aborted) return;
        const list = Array.isArray(rows) ? rows : [];
        if (list.length > 0 || initialLeads.length === 0) {
          setLeads(list);
        }
        if (list.length > 0) {
          setRecollecting(false);
          setRecollectHint('');
        }
        setLoading(false);
        setRefreshing(false);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        // Keep initialLeads if already available; only show error when empty
        if (leads.length === 0 && initialLeads.length === 0) {
          setError(err instanceof Error ? err.message : '加载客户评论失败，请重试');
        }
        setLoading(false);
        setRefreshing(false);
      });
    return () => controller.abort();
  }, [material.id, reloadTick]);

  const effectiveBudgetExhausted = budgetExhausted ?? localBudgetState?.exhausted ?? false;
  const effectiveBudgetNotice =
    budgetNotice
    || localBudgetState?.notice
    || '当日请求额度已经用完，请明日再试。「补采评论」与「关键词采集」共用同一套每日采集次数限制，明日 00:00（北京时间）自动重置。';

  // Auto-poll while comments are being collected in background
  const commentsPending = material.comments_status === 'pending' || recollecting;
  useEffect(() => {
    if (!commentsPending || leads.length > 0) return;
    const timer = window.setInterval(() => {
      setReloadTick((v) => v + 1);
    }, 3500);
    return () => window.clearInterval(timer);
  }, [commentsPending, leads.length]);

  const canRecollect = !material.read_only && Boolean(material.platform_id) && ['抖音', '小红书', '视频号'].includes(sourcePlatform(material));

  // If caller didn't pass budgetExhausted and empty state offers recollect, check quota once to prevent 429 clicks
  useEffect(() => {
    if (budgetExhausted !== undefined || !canRecollect || loading || leads.length > 0 || localBudgetState !== null) return;
    let active = true;
    const controller = new AbortController();
    api<Row>('/collection/status', { cache: 'no-store', signal: controller.signal })
      .then((res) => {
        if (!active || !res) return;
        const used = Number(res.today_calls ?? 0);
        const limit = Number(res.daily_budget ?? 100);
        const exhausted = res.today_calls != null && res.daily_budget != null && used >= limit;
        setLocalBudgetState({
          exhausted,
          notice: exhausted
            ? `当日请求额度已经用完，请明日再试（今日已用 ${used}/${limit} 次）。「补采评论」与「关键词采集」共用同一套每日采集次数限制，明日 00:00（北京时间）自动重置。`
            : '',
        });
      })
      .catch(() => {});
    return () => {
      active = false;
      controller.abort();
    };
  }, [budgetExhausted, canRecollect, loading, leads.length, localBudgetState]);

  async function triggerRecollectComments() {
    if (recollecting || material.read_only) return;
    if (effectiveBudgetExhausted) {
      setQuotaPopup(effectiveBudgetNotice);
      return;
    }
    setRecollecting(true);
    setRecollectHint('已提交补采评论任务，正在后台拉取该素材评论，请稍等…');
    setError('');
    try {
      await post(`/collection/materials/${material.id}/comments`, { pages: 1 });
      c.notify('已提交评论补采任务，入库后将自动刷新');
      window.setTimeout(() => setReloadTick((v) => v + 1), 2500);
    } catch (err) {
      setRecollecting(false);
      setRecollectHint('');
      const msg = err instanceof Error ? err.message : '提交补采评论失败，请稍后重试';
      if (msg.includes('已用满') || msg.includes('额度')) {
        const notice = '当日请求额度已经用完，请明日再试。「补采评论」与「关键词采集」共用同一套每日采集次数限制，明日 00:00（北京时间）自动重置。';
        setLocalBudgetState({ exhausted: true, notice });
        setQuotaPopup(notice);
      } else {
        setError(msg);
      }
    }
  }

  async function fetchTopicKeywords(lead: Row, customTopicText: string) {
    setKwLoading(true);
    setKwError('');
    try {
      const res = await post(`/leads/${lead.id}/topic-keywords`, {
        material_id: material.id,
        custom_topic: customTopicText.trim(),
      });
      const list: string[] = Array.isArray(res?.keywords)
        ? res.keywords.map((x: any) => String(x || '').trim()).filter(Boolean).slice(0, 5)
        : [];
      setKeywords(list);
      setSelectedKeywords(list);
      setKwSource(res?.source === 'ai' ? 'ai' : 'rule');
    } catch (err) {
      setKwError(err instanceof Error ? err.message : '生成关键词失败，可手动输入关键词');
    } finally {
      setKwLoading(false);
    }
  }

  function enterTopicMode(lead: Row) {
    const fullText = String(lead.body || lead.title || '').replace(/\s+/g, ' ').trim();
    const initialTopic = fullText.slice(0, 180);
    setTopicLead(lead);
    setTopicTitle(initialTopic);
    setKeywords([]);
    setSelectedKeywords([]);
    setCustomKwInput('');
    setKwError('');
    setKwSource('');
    void fetchTopicKeywords(lead, initialTopic);
  }

  function toggleKeyword(kw: string) {
    setSelectedKeywords((prev) => {
      if (prev.includes(kw)) return prev.filter((item) => item !== kw);
      if (prev.length >= 5) {
        c.notify('每次最多选择 5 个搜索关键词');
        return prev;
      }
      return [...prev, kw];
    });
  }

  function addCustomKeyword() {
    const clean = customKwInput.trim().replace(/[，,、\n]+/g, ' ').trim();
    if (!clean) return;
    if (selectedKeywords.length >= 5 && !selectedKeywords.includes(clean)) {
      c.notify('每次最多选择 5 个搜索关键词');
      return;
    }
    if (!keywords.includes(clean)) setKeywords((prev) => [...prev, clean]);
    if (!selectedKeywords.includes(clean)) setSelectedKeywords((prev) => [...prev, clean]);
    setCustomKwInput('');
  }

  function removeKeyword(kw: string) {
    setKeywords((prev) => prev.filter((item) => item !== kw));
    setSelectedKeywords((prev) => prev.filter((item) => item !== kw));
  }

  const effectiveCount = leads.filter((l) => l.effective_demand).length;
  const highCount = leads.filter((l) => ['S', 'A'].includes(String(l.lead_grade || ''))).length;
  const shownLeads = leads.filter((l) =>
    filter === 'all'
      ? true
      : filter === 'effective'
        ? Boolean(l.effective_demand)
        : ['S', 'A'].includes(String(l.lead_grade || '')),
  );

  const modalTitle = topicLead ? '评论转为选题' : '客户线索与回复评论';

  return (
    <Modal title={modalTitle} onClose={onClose} closeOnBackdrop={false} className="modal-wide">
      <div className="leads-modal-source">
        <div className="leads-modal-source-title">
          <span className="badge">{sourcePlatform(material)}</span>
          <strong>{material.title}</strong>
        </div>
        {shouldPreviewSourceInModal(material) ? (
          <button
            type="button"
            className="text-button leads-modal-source-link"
            onClick={() => setShowSourcePreview(true)}
          >
            看原内容 <ExternalLink size={12} />
          </button>
        ) : (
          material.source?.startsWith('https://') && (
            <a href={material.source} target="_blank" rel="noreferrer" className="leads-modal-source-link">
              看原内容 <ExternalLink size={12} />
            </a>
          )
        )}
      </div>

      {!topicLead ? (
        <div className="leads-modal-list-view">
          <div className="topic-leads-drawer-head">
            <div className="topic-leads-drawer-title">
              <strong>全部回复评论</strong>
              <span className="muted">共 {leads.length} 条 · 有效需求 {effectiveCount} 条</span>
            </div>
            <div className="topic-leads-drawer-filters">
              <button
                type="button"
                className={'topic-leads-pill' + (filter === 'all' ? ' active' : '')}
                onClick={() => setFilter('all')}
              >
                全部 {leads.length}
              </button>
              <button
                type="button"
                className={'topic-leads-pill' + (filter === 'effective' ? ' active' : '')}
                onClick={() => setFilter('effective')}
              >
                有效需求 {effectiveCount}
              </button>
              <button
                type="button"
                className={'topic-leads-pill' + (filter === 'high' ? ' active' : '')}
                onClick={() => setFilter('high')}
              >
                S/A级 {highCount}
              </button>
              <button
                type="button"
                className="icon-button"
                aria-label="刷新评论线索"
                title="刷新评论线索"
                disabled={loading || refreshing}
                onClick={() => setReloadTick((v) => v + 1)}
              >
                <RefreshCw size={14} className={refreshing ? 'inline-spin' : undefined} />
              </button>
            </div>
          </div>

          {loading ? (
            <CartoonLoading compact text="正在加载该素材的客户评论，请稍等…" />
          ) : error ? (
            <div className="leads-modal-error" role="alert">
              <p className="error-text">{error}</p>
              <button type="button" onClick={() => setReloadTick((v) => v + 1)}>重新加载</button>
            </div>
          ) : shownLeads.length > 0 ? (
            <div className="leads-modal-items">
              {shownLeads.map((lead) => {
                const gVal = String(lead.lead_grade || 'C');
                return (
                  <article className="topic-lead-item" data-lead-id={lead.id} key={lead.id}>
                    <div className="topic-lead-head">
                      <div className="topic-lead-badges">
                        <strong>{lead.title || '平台评论用户'}</strong>
                        <span className={`lead-grade-chip lead-grade-${gVal}`}>
                          {gVal}级 · {Number(lead.lead_score || 0)}分
                        </span>
                        <Badge value={lead.content_type || '待核实'} />
                        <Badge value={lead.intent || '待核实'} />
                        {lead.effective_demand && <span className="badge good">有效需求</span>}
                      </div>
                      <div className="topic-lead-actions">
                        <button
                          type="button"
                          className="primary leads-convert-btn"
                          onClick={() => enterTopicMode(lead)}
                        >
                          转为选题
                        </button>
                      </div>
                    </div>
                    <p className="topic-lead-body">{lead.body || '未记录原话'}</p>
                    <div className="topic-lead-meta">
                      <span>{lead.analysis_basis || lead.intent_basis || '平台回复评论'}</span>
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
          ) : leads.length === 0 ? (
            <div className="leads-empty-box">
              {commentsPending ? (
                <CartoonLoading compact text={recollectHint || '该素材的评论正在后台自动入库中，将自动刷新，请稍等…'} />
              ) : (
                <>
                  <p className={material.comments_status === 'failed' ? 'error-text' : 'muted'}>
                    {material.comments_status === 'failed'
                      ? `该素材评论入库失败：${material.comments_error || '上游平台评论接口临时异常，未扣费'}`
                      : Number(material.comments_count || 0) > 0
                        ? `原作品在平台有 ${material.comments_count} 条评论，当前尚未入库，可点击下方按钮立即补采。`
                        : '该素材原作品暂无公开评论，因此暂无可展示的客户线索。'}
                  </p>
                  {canRecollect && (
                    <>
                      {effectiveBudgetExhausted && (
                        <p className="error-text" role="alert">当日请求额度已经用完，请明日再试（与关键词采集共用每日次数限制）。</p>
                      )}
                      <div className="button-row">
                        <button
                          type="button"
                          className="primary"
                          disabled={recollecting}
                          title={effectiveBudgetExhausted ? '当日请求额度已经用完，请明日再试' : '消耗 1 次采集配额补采该作品评论'}
                          onClick={() => void triggerRecollectComments()}
                        >
                          <RefreshCw size={14} /> 立即补采评论
                        </button>
                      </div>
                    </>
                  )}
                </>
              )}
            </div>
          ) : (
            <p className="muted topic-leads-empty">当前筛选条件下暂无匹配评论。</p>
          )}
        </div>
      ) : (
        <div className="topic-convert-panel">
          <div className="topic-convert-top">
            <button type="button" className="text-button" onClick={() => setTopicLead(null)}>
              <ArrowLeft size={14} /> 返回评论列表
            </button>
            <span className="muted">选择下方任一方向推进该选题</span>
          </div>

          <div className="topic-convert-quote">
            <div className="topic-convert-quote-head">
              <strong>{topicLead.title || '平台评论用户'}</strong>
              <Badge value={topicLead.content_type || '待核实'} />
              <Badge value={topicLead.intent || '待核实'} />
            </div>
            <p className="topic-lead-body">{topicLead.body || '未记录原话'}</p>
          </div>

          <Field label="选题表述 / 核心问题（可补充或微调，将用于关键词生成与二次改稿）">
            <textarea
              rows={2}
              maxLength={200}
              value={topicTitle}
              onChange={(e) => setTopicTitle(e.target.value)}
              placeholder="概括这条评论背后的核心选题方向…"
            />
          </Field>

          <div className="topic-directions-grid">
            <section className="topic-direction-card">
              <div className="topic-direction-head">
                <span className="topic-direction-step">方向一</span>
                <h3>生成搜索关键词 · 素材再搜索</h3>
              </div>
              <p className="muted">根据该评论选题提炼平台搜索关键词，直接去选题库挖掘更多同主题爆款素材。</p>

              <div className="topic-kw-toolbar">
                <span className="muted">
                  {kwSource === 'ai'
                    ? 'AI 已根据评论与原素材提炼关键词（点击可勾选/取消，最多 5 个）'
                    : kwSource === 'rule'
                      ? '已自动提炼推荐搜索关键词（可勾选或手动增删，最多 5 个）'
                      : '推荐搜索关键词'}
                </span>
                <button
                  type="button"
                  className="text-button"
                  disabled={kwLoading}
                  onClick={() => void fetchTopicKeywords(topicLead, topicTitle)}
                >
                  <Sparkles size={13} /> {kwLoading ? '生成中…' : '重新生成关键词'}
                </button>
              </div>

              {kwLoading ? (
                <CartoonLoading compact text="正在根据评论选题生成搜索关键词，请稍等…" />
              ) : (
                <>
                  {kwError && <p className="error-text">{kwError}</p>}
                  <div className="topic-kw-chips">
                    {keywords.map((kw) => {
                      const active = selectedKeywords.includes(kw);
                      return (
                        <span key={kw} className={'topic-kw-chip' + (active ? ' active' : '')}>
                          <button type="button" className="topic-kw-chip-label" onClick={() => toggleKeyword(kw)}>
                            {kw}
                          </button>
                          <button
                            type="button"
                            className="topic-kw-chip-remove"
                            aria-label={`移除关键词 ${kw}`}
                            onClick={() => removeKeyword(kw)}
                          >
                            <X size={12} />
                          </button>
                        </span>
                      );
                    })}
                  </div>
                  <div className="topic-kw-add">
                    <input
                      value={customKwInput}
                      maxLength={40}
                      placeholder="补充自定义关键词，回车添加"
                      onChange={(e) => setCustomKwInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.preventDefault();
                          addCustomKeyword();
                        }
                      }}
                    />
                    <button type="button" onClick={addCustomKeyword} disabled={!customKwInput.trim()}>
                      <Plus size={14} /> 添加
                    </button>
                  </div>
                </>
              )}

              <div className="topic-direction-actions">
                <button
                  type="button"
                  className="primary"
                  disabled={kwLoading || selectedKeywords.length === 0}
                  onClick={() => onSearchKeywords(selectedKeywords.join('，'), true)}
                >
                  <Search size={14} /> 带入关键词并立即搜索
                </button>
                <button
                  type="button"
                  disabled={kwLoading || selectedKeywords.length === 0}
                  onClick={() => onSearchKeywords(selectedKeywords.join('，'), false)}
                >
                  仅填入搜索框调整
                </button>
              </div>
            </section>

            <section className="topic-direction-card">
              <div className="topic-direction-head">
                <span className="topic-direction-step alt">方向二</span>
                <h3>选题 + 原文章 · 二次改稿</h3>
              </div>
              <p className="muted">
                将该评论选题直接与当前原素材（逐字稿/文案）结合，打开写手针对这位客户的核心疑问进行定向二次改稿。
              </p>
              <div className="topic-direction-preview">
                <div><strong>原素材：</strong>{material.title}</div>
                <div><strong>结合选题：</strong>{topicTitle.trim() || topicLead.body}</div>
              </div>
              <div className="topic-direction-actions">
                <button
                  type="button"
                  className="primary"
                  onClick={() => onRewriteWithTopic(material, topicLead, topicTitle.trim() || String(topicLead.body || ''))}
                >
                  <FileEdit size={14} /> 结合原文章二次改稿
                </button>
              </div>
            </section>
          </div>
        </div>
      )}
      {quotaPopup && (
        <Modal title="当日请求额度已经用完" onClose={() => setQuotaPopup(null)}>
          <p style={{ margin: '4px 0 12px', fontSize: 15, fontWeight: 600, color: '#b91c1c' }}>
            当日请求额度已经用完，请明日再试。
          </p>
          <p className="muted" style={{ margin: '0 0 16px', lineHeight: 1.6 }}>
            {quotaPopup}
          </p>
          <div className="modal-actions">
            <button type="button" className="primary" onClick={() => setQuotaPopup(null)}>
              我知道了
            </button>
          </div>
          {showSourcePreview && (
        <MaterialSourceModal
          material={material}
          onClose={() => setShowSourcePreview(false)}
          notify={c.notify}
        />
      )}
    </Modal>
      )}
      {showSourcePreview && (
        <MaterialSourceModal
          material={material}
          onClose={() => setShowSourcePreview(false)}
          notify={c.notify}
        />
      )}
    </Modal>
  );
}
