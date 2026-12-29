import { useEffect, useState } from 'react';
import { Copy, ExternalLink, RefreshCw, Search } from 'lucide-react';
import { api, type Row } from '../api';
import { Modal, Notice, getError } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import ImageLightbox, { type LightboxImage } from '../components/ImageLightbox';
import { count, platformBadgeClass, resolveMaterialCoverSrc, sourcePlatform } from './materialHelpers';

type PreviewData = {
  id: string;
  platform: string;
  platform_id: string;
  content_type: string;
  title: string;
  body: string;
  author: string;
  likes?: number | null;
  comments_count?: number | null;
  collects?: number | null;
  shares?: number | null;
  published_at?: number | null;
  source: string;
  has_xsec_token: boolean;
  xhs_search_url: string;
  images: string[];
  refreshed?: boolean;
  refresh_note?: string;
};

export default function MaterialSourceModal({
  material,
  onClose,
  notify,
}: {
  material: Row;
  onClose: () => void;
  notify: (message: string) => void;
}) {
  const [data, setData] = useState<PreviewData>(() => {
    const plat = sourcePlatform(material);
    const title = String(material.title || '无标题笔记');
    const body = String(material.body || '');
    const src = String(material.source || '');
    const cov = resolveMaterialCoverSrc(material);
    const kw = (title || body.slice(0, 30)).trim().slice(0, 40);
    return {
      id: String(material.id || ''),
      platform: plat,
      platform_id: String(material.platform_id || ''),
      content_type: String(material.content_type || 'normal'),
      title,
      body,
      author: String(material.author || ''),
      likes: material.likes,
      comments_count: material.comments_count,
      collects: material.collects,
      shares: material.shares,
      published_at: material.published_at,
      source: src,
      has_xsec_token: src.includes('xsec_token=') || Boolean(material.xsec_token),
      xhs_search_url:
        plat === '小红书' && kw
          ? `https://www.xiaohongshu.com/search_result?keyword=${encodeURIComponent(kw)}&source=web_search_result_notes`
          : '',
      images: cov ? [cov] : [],
      refresh_note: '',
    };
  });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [err, setErr] = useState('');
  const [zoom, setZoom] = useState<LightboxImage | null>(null);

  async function loadPreview(forceRefresh: boolean) {
    const matId = String(material.id || '');
    if (!matId) {
      setLoading(false);
      return;
    }
    if (forceRefresh) setRefreshing(true);
    else setLoading(true);
    setErr('');
    try {
      const res = await api<PreviewData>(
        `/materials/${encodeURIComponent(matId)}/source-preview${forceRefresh ? '?refresh=true' : ''}`,
        { cache: 'no-store' },
      );
      if (res) {
        setData(res);
        if (forceRefresh) {
          notify(res.refreshed ? '已同步最新图文详情与配图' : (res.refresh_note || '已刷新当前已保存的原文内容'));
        }
      }
    } catch (e) {
      setErr(getError(e));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }

  useEffect(() => {
    void loadPreview(false);
  }, [material.id]);

  async function copyFullText() {
    const text = [data.title, data.body].filter((s) => s && s.trim()).join('\n\n');
    try {
      await navigator.clipboard.writeText(text);
      notify('已复制原笔记标题与全文');
    } catch {
      notify('复制失败，请手动选中正文复制');
    }
  }

  const isXhs = data.platform.includes('小红书') || data.source.toLowerCase().includes('xiaohongshu');
  const noteTypeLabel = data.content_type === 'video' ? '视频笔记' : '图文笔记';

  return (
    <>
      <Modal
        title={`${data.platform || '小红书'}${noteTypeLabel} · 原文查看`}
        className="media-studio-modal"
        onClose={onClose}
      >
        <div style={{ display: 'grid', gap: 12 }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
            <span className={platformBadgeClass(data.platform || '小红书')}>{data.platform || '小红书'}</span>
            <span className="badge">{noteTypeLabel}</span>
            {data.author && <span style={{ fontWeight: 600, fontSize: 13 }}>{data.author}</span>}
            <span className="muted" style={{ fontSize: 12 }}>
              赞 {count(data.likes)} · 评 {count(data.comments_count)} · 藏 {count(data.collects)} · 转 {count(data.shares)}
            </span>
          </div>

          <h3 style={{ margin: 0, fontSize: 16, lineHeight: 1.45, color: '#0f172a' }}>{data.title}</h3>

          {loading && !data.images.length && <CartoonLoading compact text="正在加载原笔记图文内容…" />}

          {data.images.length > 0 && (
            <div style={{ display: 'grid', gap: 6 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <small className="muted">原笔记配图（共 {data.images.length} 张，点击任意图片可放大）</small>
                {refreshing && <small className="muted">正在补拉全量原图…</small>}
              </div>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(128px, 1fr))',
                  gap: 8,
                }}
              >
                {data.images.map((src, idx) => (
                  <button
                    key={`${src}-${idx}`}
                    type="button"
                    style={{
                      padding: 0,
                      border: '1px solid #e2e8f0',
                      borderRadius: 8,
                      overflow: 'hidden',
                      background: '#f8fafc',
                      aspectRatio: '3 / 4',
                      cursor: 'zoom-in',
                      display: 'block',
                      minHeight: 0,
                    }}
                    title="点击放大查看原图"
                    onClick={() => setZoom({ src, alt: `${data.title}（图 ${idx + 1}/${data.images.length}）` })}
                  >
                    <img
                      src={src}
                      alt={`${data.title} - 图 ${idx + 1}`}
                      loading="lazy"
                      style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                    />
                  </button>
                ))}
              </div>
            </div>
          )}

          <div
            style={{
              background: '#f8fafc',
              border: '1px solid #e2e8f0',
              borderRadius: 10,
              padding: '12px 14px',
              maxHeight: 280,
              overflowY: 'auto',
              whiteSpace: 'pre-wrap',
              lineHeight: 1.7,
              fontSize: 13.5,
              color: '#1e293b',
            }}
          >
            {data.body?.trim() ? data.body : '（该笔记无额外正文文字，核心信息位于上方配图中）'}
          </div>

          {err && <Notice>{err}</Notice>}
          {!err && data.refresh_note && <p className="muted" style={{ margin: 0, fontSize: 12 }}>{data.refresh_note}</p>}

          {isXhs && (
            <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.55 }}>
              说明：小红书网页端会强制校验动态访问令牌（xsec_token）与登录态，直接打开裸链接容易跳转 404；系统已在上方完整保留原文与配图，也可点下方按钮去小红书搜索查看。
            </p>
          )}

          <div className="modal-actions" style={{ flexWrap: 'wrap', justifyContent: 'space-between' }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              <button type="button" onClick={() => void copyFullText()}>
                <Copy size={13} /> 复制原文
              </button>
              {isXhs && (
                <button type="button" disabled={refreshing || loading} onClick={() => void loadPreview(true)}>
                  <RefreshCw size={13} className={refreshing ? 'inline-spin' : ''} /> {refreshing ? '拉取中…' : '补拉完整多图'}
                </button>
              )}
              {data.xhs_search_url && (
                <a className="button-link" href={data.xhs_search_url} target="_blank" rel="noreferrer">
                  <Search size={13} /> 去小红书搜索查看 <ExternalLink size={12} />
                </a>
              )}
              {data.source?.startsWith('https://') && data.has_xsec_token && (
                <a className="button-link" href={data.source} target="_blank" rel="noreferrer">
                  打开小红书原链 <ExternalLink size={12} />
                </a>
              )}
            </div>
            <button type="button" className="primary" onClick={onClose}>
              关闭
            </button>
          </div>
        </div>
      </Modal>
      <ImageLightbox image={zoom} onClose={() => setZoom(null)} />
    </>
  );
}
