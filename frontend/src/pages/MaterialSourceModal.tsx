import { useEffect, useState } from 'react';
import { Copy, ExternalLink, RefreshCw, ScanText, Search } from 'lucide-react';
import { api, post, type Row } from '../api';
import { Modal, Notice, getError } from '../components/ui';
import CartoonLoading from '../components/CartoonLoading';
import ImageLightbox, { type LightboxImage } from '../components/ImageLightbox';
import { count, platformBadgeClass, resolveMaterialCoverSrc, sourcePlatform } from './materialHelpers';

type OcrPageItem = {
  index: number;
  status: 'ok' | 'empty' | 'failed' | string;
  text: string;
  error?: string;
};

type PreviewData = {
  id: string;
  platform: string;
  platform_id: string;
  content_type: string;
  is_image_note?: boolean;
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
  vision_ready?: boolean;
  ocr_status?: string;
  ocr_text?: string;
  ocr_pages?: OcrPageItem[];
  ocr_image_count?: number;
  ocr_success_count?: number;
  ocr_model?: string;
  ocr_at?: string | null;
  ocr_error?: string | null;
  combined_text?: string;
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
      is_image_note: String(material.content_type || 'normal').toLowerCase() !== 'video',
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
      ocr_status: String(material.ocr_status || 'idle'),
      ocr_text: String(material.ocr_text || ''),
      ocr_pages: Array.isArray(material.ocr_pages) ? material.ocr_pages : [],
      ocr_image_count: Number(material.ocr_image_count || 0),
      ocr_success_count: Number(material.ocr_success_count || 0),
      ocr_model: String(material.ocr_model || ''),
      ocr_at: material.ocr_at || null,
      ocr_error: material.ocr_error || null,
    };
  });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [ocrBusy, setOcrBusy] = useState(false);
  const [ocrViewMode, setOcrViewMode] = useState<'merged' | 'pages'>('merged');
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
          notify(
            res.refresh_note ||
              (res.refreshed
                ? `已同步最新图文详情（共 ${res.images.length} 张配图）`
                : '已刷新当前已保存的原文内容'),
          );
        }
      }
    } catch (e) {
      setErr(getError(e));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }

  async function runImageOcr(force: boolean) {
    const matId = String(material.id || '');
    if (!matId || ocrBusy) return;
    setOcrBusy(true);
    setErr('');
    try {
      const res = await post(`/materials/${encodeURIComponent(matId)}/ocr-images`, { force });
      if (res) {
        setData(res as PreviewData);
        if (res.ocr_status === 'completed') {
          notify(
            res.cached
              ? `已加载缓存的多图 OCR 文案（${res.ocr_success_count || 0}/${res.ocr_image_count || 0} 张含文字）`
              : `已完成多图 OCR 识别：共 ${res.ocr_image_count || 0} 张配图，提取 ${res.ocr_success_count || 0} 张含文字内容`,
          );
        } else if (res.ocr_status === 'empty') {
          notify(`已扫描全部 ${res.ocr_image_count || 0} 张配图，均未检测到正文文字`);
        } else if (res.ocr_error) {
          setErr(String(res.ocr_error));
        }
      }
    } catch (e) {
      setErr(getError(e));
    } finally {
      setOcrBusy(false);
    }
  }

  useEffect(() => {
    void loadPreview(false);
  }, [material.id]);

  async function copyFullText() {
    const parts = [data.title, data.body];
    if (data.ocr_text?.trim()) {
      parts.push(`【多图 OCR 识别文案】\n${data.ocr_text.trim()}`);
    }
    const text = parts.filter((s) => s && s.trim()).join('\n\n');
    try {
      await navigator.clipboard.writeText(text);
      notify(data.ocr_text?.trim() ? '已复制原笔记标题、正文与多图 OCR 文案' : '已复制原笔记标题与全文');
    } catch {
      notify('复制失败，请手动选中正文复制');
    }
  }

  async function copyOcrOnly() {
    if (!data.ocr_text?.trim()) return;
    try {
      await navigator.clipboard.writeText(data.ocr_text.trim());
      notify('已复制多图 OCR 识别文案');
    } catch {
      notify('复制失败，请手动选中复制');
    }
  }

  const isXhs = data.platform.includes('小红书') || data.source.toLowerCase().includes('xiaohongshu');
  const noteTypeLabel = data.content_type === 'video' ? '视频笔记' : '图文笔记';
  const canOcrImages = Boolean((data.is_image_note ?? data.content_type !== 'video') && (data.images.length > 0 || isXhs));
  const hasOcrText = Boolean(data.ocr_text && data.ocr_text.trim());
  const ocrPages = Array.isArray(data.ocr_pages) ? data.ocr_pages : [];
  const hasOcrResult = hasOcrText || data.ocr_status === 'empty' || ocrPages.length > 0;
  const openGalleryAt = (idx: number) => {
    if (!data.images.length) return;
    const safeIdx = Math.max(0, Math.min(data.images.length - 1, idx));
    const subtitle = [data.platform || '小红书', data.author].filter(Boolean).join(' · ');
    setZoom({
      src: data.images[safeIdx],
      alt: data.title,
      subtitle,
      images: data.images.map((imgSrc, i) => ({
        src: imgSrc,
        alt: `${data.title}（${i === 0 ? '图 1 封面' : `图 ${i + 1}`} / 共 ${data.images.length} 张）`,
        subtitle,
      })),
      initialIndex: safeIdx,
      galleryKey: `source-modal:${data.id}:${safeIdx}:${data.images.length}`,
    });
  };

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
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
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
                      position: 'relative',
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
                    title={data.images.length > 1 ? '点击放大查看原图（支持左右切换）' : '点击放大查看原图'}
                    onClick={() => openGalleryAt(idx)}
                  >
                    <img
                      src={src}
                      alt={`${data.title} - 图 ${idx + 1}`}
                      loading="lazy"
                      style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                    />
                    <span
                      style={{
                        position: 'absolute',
                        left: 6,
                        bottom: 6,
                        padding: '1px 6px',
                        borderRadius: 999,
                        fontSize: 11,
                        fontWeight: 600,
                        color: '#fff',
                        background: 'rgba(15, 23, 42, 0.68)',
                        lineHeight: 1.4,
                      }}
                    >
                      {idx === 0 ? '图 1 封面' : `图 ${idx + 1}`}
                    </span>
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
              maxHeight: 220,
              overflowY: 'auto',
              whiteSpace: 'pre-wrap',
              lineHeight: 1.7,
              fontSize: 13.5,
              color: '#1e293b',
            }}
          >
            {data.body?.trim() ? data.body : '（该笔记无额外正文文字，核心信息位于上方配图中）'}
          </div>

          {canOcrImages && (
            <div
              style={{
                border: '1px solid #dbeafe',
                background: '#f8fbff',
                borderRadius: 10,
                padding: '12px 14px',
                display: 'grid',
                gap: 10,
              }}
            >
              <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
                  <strong style={{ fontSize: 13.5, color: '#0f172a', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                    <ScanText size={15} /> 多图 OCR 图片文案识别
                  </strong>
                  {data.ocr_status === 'completed' && (
                    <span className="badge good">
                      已识别 {data.ocr_success_count || 0}/{data.ocr_image_count || data.images.length} 张含字配图
                    </span>
                  )}
                  {data.ocr_status === 'empty' && (
                    <span className="badge">已扫描 {data.ocr_image_count || data.images.length} 张（均为无字配图）</span>
                  )}
                  {data.ocr_status === 'failed' && <span className="badge danger">识别未成功</span>}
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
                  {hasOcrResult && ocrPages.length > 0 && (
                    <div style={{ display: 'inline-flex', border: '1px solid #cbd5e1', borderRadius: 7, overflow: 'hidden' }}>
                      <button
                        type="button"
                        onClick={() => setOcrViewMode('merged')}
                        style={{
                          padding: '3px 9px',
                          fontSize: 12,
                          border: 'none',
                          borderRadius: 0,
                          background: ocrViewMode === 'merged' ? '#2563eb' : '#fff',
                          color: ocrViewMode === 'merged' ? '#fff' : '#334155',
                        }}
                      >
                        合并全文
                      </button>
                      <button
                        type="button"
                        onClick={() => setOcrViewMode('pages')}
                        style={{
                          padding: '3px 9px',
                          fontSize: 12,
                          border: 'none',
                          borderLeft: '1px solid #cbd5e1',
                          borderRadius: 0,
                          background: ocrViewMode === 'pages' ? '#2563eb' : '#fff',
                          color: ocrViewMode === 'pages' ? '#fff' : '#334155',
                        }}
                      >
                        按图分节（{ocrPages.length} 张）
                      </button>
                    </div>
                  )}
                  {hasOcrText && (
                    <button type="button" onClick={() => void copyOcrOnly()}>
                      <Copy size={12} /> 复制 OCR 文案
                    </button>
                  )}
                  <button
                    type="button"
                    className={hasOcrText ? '' : 'primary'}
                    disabled={ocrBusy || loading || refreshing || data.vision_ready === false}
                    onClick={() => void runImageOcr(hasOcrResult)}
                  >
                    <ScanText size={13} />{' '}
                    {ocrBusy ? '识别中…' : hasOcrResult ? '重新识别多图' : 'OCR 识别全部图片文案'}
                  </button>
                </div>
              </div>

              {ocrBusy && (
                <CartoonLoading
                  compact
                  text={`正在逐页识别全部配图文案（共 ${Math.max(1, data.images.length)} 张，按页序合并，请稍候）…`}
                />
              )}

              {!ocrBusy && data.vision_ready === false && (
                <p className="muted" style={{ margin: 0, fontSize: 12 }}>
                  管理员尚未在系统设置中配置并启用视觉识别（OCR）模型，暂时无法识别图片文字。
                </p>
              )}

              {!ocrBusy && data.ocr_error && (
                <p className={hasOcrText ? 'muted' : 'error-text'} style={{ margin: 0, fontSize: 12 }}>
                  {data.ocr_error}
                </p>
              )}

              {!ocrBusy && !hasOcrResult && data.vision_ready !== false && (
                <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.55 }}>
                  小红书图文笔记的核心观点、清单与表格常写在多张配图中。点击右上角按钮可自动补拉全部轮播图并按图 1～图 N 顺序识别提取文案；调用写手时也会自动完成识别并缓存复用。
                </p>
              )}

              {!ocrBusy && hasOcrResult && ocrViewMode === 'merged' && (
                <div
                  style={{
                    background: '#fff',
                    border: '1px solid #e2e8f0',
                    borderRadius: 8,
                    padding: '10px 12px',
                    maxHeight: 280,
                    overflowY: 'auto',
                    whiteSpace: 'pre-wrap',
                    lineHeight: 1.7,
                    fontSize: 13,
                    color: '#0f172a',
                  }}
                >
                  {hasOcrText ? data.ocr_text : '（已扫描全部配图，未检测到可提取的正文文案）'}
                </div>
              )}

              {!ocrBusy && hasOcrResult && ocrViewMode === 'pages' && (
                <div style={{ display: 'grid', gap: 8, maxHeight: 300, overflowY: 'auto', paddingRight: 2 }}>
                  {ocrPages.map((pg) => {
                    const thumbSrc = data.images[pg.index - 1];
                    const statusLabel =
                      pg.status === 'ok' ? '已识别' : pg.status === 'empty' ? '纯配图/无字' : '识别失败';
                    const badgeCls =
                      pg.status === 'ok' ? 'badge good' : pg.status === 'failed' ? 'badge danger' : 'badge';
                    return (
                      <div
                        key={pg.index}
                        style={{
                          background: '#fff',
                          border: '1px solid #e2e8f0',
                          borderRadius: 8,
                          padding: '9px 11px',
                          display: 'grid',
                          gap: 6,
                        }}
                      >
                        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                            <strong style={{ fontSize: 12.5, color: '#0f172a' }}>
                              {pg.index === 1 ? '图 1（封面）' : `图 ${pg.index}`}
                            </strong>
                            <span className={badgeCls}>{statusLabel}</span>
                          </div>
                          {thumbSrc && (
                            <button
                              type="button"
                              style={{ padding: '2px 8px', fontSize: 11.5 }}
                              onClick={() => openGalleryAt(pg.index - 1)}
                            >
                              查看原图
                            </button>
                          )}
                        </div>
                        <div
                          style={{
                            whiteSpace: 'pre-wrap',
                            fontSize: 12.5,
                            lineHeight: 1.65,
                            color: pg.status === 'ok' ? '#1e293b' : '#64748b',
                          }}
                        >
                          {pg.status === 'ok'
                            ? pg.text
                            : pg.status === 'empty'
                              ? '（该图无正文文字）'
                              : pg.error || '该图下载或识别失败，已跳过'}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}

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
                <Copy size={13} /> {hasOcrText ? '复制原文+OCR' : '复制原文'}
              </button>
              {isXhs && (
                <button type="button" disabled={refreshing || loading || ocrBusy} onClick={() => void loadPreview(true)}>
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
