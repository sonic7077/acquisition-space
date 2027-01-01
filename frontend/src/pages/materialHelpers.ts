import type { Dispatch, SetStateAction } from 'react';
import { api, type Row } from '../api';
import type { LightboxImage, LightboxSlide } from '../components/ImageLightbox';

export const PLATFORMS = [['douyin', '抖音'], ['xiaohongshu', '小红书'], ['wechat_channels', '视频号']] as const;

export const count = (n: any) => (n == null ? '—' : Number(n).toLocaleString('zh-CN'));

export function isManualMaterial(r: Row | undefined | null): boolean {
  if (!r) return false;
  if (r.is_manual === true || r.source_type === 'manual') return true;
  return (
    !r.collected_at
    && !r.legacy_source
    && !r.platform_id
    && !r.author_id
    && !r.source_type
  );
}

export function canOpenMaterialReport(r: Row | undefined | null, author?: Row | null): boolean {
  if (!r) return false;
  return (
    isManualMaterial(r)
    || Boolean(author?.is_own || r.author_is_own || r.is_own || r.discovery?.excluded_reason === '本人账号')
  );
}

export function manualAuthorDisplay(r: Row, currentUserName?: string): string {
  const fromServer = String(r.manual_author_label || '').trim();
  if (fromServer) return fromServer;
  const fallbackName = String(currentUserName || '').trim();
  if (fallbackName) return `本人-${fallbackName}`;
  const rawAuthor = String(r.author || '').trim();
  if (rawAuthor) return rawAuthor.startsWith('本人-') ? rawAuthor : `本人-${rawAuthor}`;
  return '本人-当前账号';
}

const XHS_UID_RE = /^[a-fA-F0-9]{24}$/;

export function isImageNoteMaterial(r?: Row | null): boolean {
  if (!r) return false;
  const ct = String(r.content_type || '').trim().toLowerCase();
  if (['normal', 'note', 'image', 'album', 'article', '图文'].includes(ct)) return true;
  if (ct === 'video') return false;
  const plat = String(r.platform || '').trim();
  const hasVideoUrls = Array.isArray(r.media_urls) && r.media_urls.length > 0;
  if ((plat === '小红书' || plat === '公众号') && !hasVideoUrls && (!r.duration || Number(r.duration) <= 0)) {
    return true;
  }
  return false;
}

export function formatDuration(seconds: any, material?: Row | null): string {
  const raw = seconds == null || seconds === '' ? NaN : Number(seconds);
  if (!Number.isFinite(raw) || raw <= 0) {
    return isImageNoteMaterial(material) ? '图文笔记' : '时长未知';
  }
  const total = Math.round(raw);
  if (total < 60) return `时长 ${total}秒`;
  const hours = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) {
    return `时长 ${hours}小时${mins > 0 ? `${mins}分` : ''}${secs > 0 ? `${secs}秒` : ''}`;
  }
  return secs > 0 ? `时长 ${mins}分${secs}秒` : `时长 ${mins}分`;
}

export function platformBadgeClass(platName: string): string {
  const p = String(platName || '').trim();
  if (p.includes('抖音')) return 'platform-badge is-douyin';
  if (p.includes('小红书')) return 'platform-badge is-xhs';
  if (p.includes('视频号')) return 'platform-badge is-channels';
  if (p.includes('公众号')) return 'platform-badge is-wechat';
  return 'platform-badge is-default';
}

export function resolveMaterialCoverSrc(r: Row): string {
  const proxyUrl = `/api/materials/${encodeURIComponent(String(r.id || ''))}/cover`;
  const raw = String(r.cover || '').trim();
  if (!raw) return r.id ? proxyUrl : '';
  const lower = raw.toLowerCase();
  if (lower.includes('format/heif') || lower.endsWith('.heic') || lower.endsWith('.heif') || lower.startsWith('http://')) {
    return r.id ? proxyUrl : raw;
  }
  return raw;
}

export function getMaterialImageCount(r?: Row | null): number {
  if (!r) return 0;
  if (Array.isArray(r.images) && r.images.length > 0) return r.images.length;
  return r.cover ? 1 : 0;
}

export function buildMaterialLightbox(r: Row, subtitle?: string, initialIndex = 0): LightboxImage | null {
  const title = String(r.title || '作品封面');
  const matId = String(r.id || '');
  const proxyBase = matId ? `/api/materials/${encodeURIComponent(matId)}/cover` : '';
  const rawImages = Array.isArray(r.images) ? r.images.filter((u: any) => typeof u === 'string' && u.trim()) : [];
  if (rawImages.length > 1 && proxyBase) {
    const slides: LightboxSlide[] = rawImages.map((_: string, idx: number) => ({
      src: `${proxyBase}?idx=${idx}`,
      alt: `${title}（${idx === 0 ? '图 1 封面' : `图 ${idx + 1}`} / 共 ${rawImages.length} 张）`,
      subtitle,
    }));
    const safeIdx = Math.max(0, Math.min(slides.length - 1, initialIndex));
    return {
      src: slides[safeIdx].src,
      alt: title,
      subtitle,
      images: slides,
      initialIndex: safeIdx,
      galleryKey: `mat:${matId}`,
    };
  }
  const coverSrc = resolveMaterialCoverSrc(r);
  if (!coverSrc) return null;
  return {
    src: coverSrc,
    fallbackSrc: proxyBase || undefined,
    alt: title,
    subtitle,
    images: [{ src: coverSrc, fallbackSrc: proxyBase || undefined, alt: title, subtitle }],
    initialIndex: 0,
    galleryKey: matId ? `mat:${matId}` : coverSrc,
  };
}

/**
 * Open a material cover/gallery in ImageLightbox immediately, and for image notes that currently
 * have <=1 stored image, lazily hydrate the full multi-image list via `/materials/{id}/source-preview`
 * so left/right arrows appear automatically as soon as carousel images arrive.
 */
export function openMaterialImageLightbox(
  r: Row,
  subtitle: string | undefined,
  setLightbox: Dispatch<SetStateAction<LightboxImage | null>>,
): void {
  const initial = buildMaterialLightbox(r, subtitle, 0);
  if (!initial) return;
  const matId = String(r.id || '');
  const shouldHydrate = Boolean(matId && isImageNoteMaterial(r) && (!initial.images || initial.images.length <= 1));
  setLightbox(shouldHydrate ? { ...initial, loadingMore: true } : initial);
  if (!shouldHydrate) return;

  const targetKey = initial.galleryKey;
  const title = String(r.title || '作品封面');
  void api<{ images?: string[] }>(`/materials/${encodeURIComponent(matId)}/source-preview`, { cache: 'no-store' })
    .then((res) => {
      const fetched = Array.isArray(res?.images) ? res.images.filter((u) => typeof u === 'string' && u.trim()) : [];
      setLightbox((prev) => {
        if (!prev || prev.galleryKey !== targetKey) return prev;
        if (fetched.length > 1) {
          const slides: LightboxSlide[] = fetched.map((src, idx) => ({
            src,
            alt: `${title}（${idx === 0 ? '图 1 封面' : `图 ${idx + 1}`} / 共 ${fetched.length} 张）`,
            subtitle,
          }));
          return {
            ...prev,
            src: slides[0].src,
            images: slides,
            loadingMore: false,
          };
        }
        return { ...prev, loadingMore: false };
      });
    })
    .catch(() => {
      setLightbox((prev) => (prev && prev.galleryKey === targetKey ? { ...prev, loadingMore: false } : prev));
    });
}

/**
 * Xiaohongshu web `/explore/{id}` redirects to `rednote.com/404` whenever `xsec_token` is missing/expired
 * or viewed unauthenticated. Open an in-app full-text + proxied-images preview modal instead for all XHS
 * image notes and any XHS note without `xsec_token`.
 */
export function shouldPreviewSourceInModal(r: Row): boolean {
  if (!r || !r.id) return false;
  const plat = sourcePlatform(r);
  const src = String(r.source || '');
  const isXhs = plat === '小红书' || src.toLowerCase().includes('xiaohongshu.com');
  if (!isXhs) return false;
  const isImageNote = String(r.content_type || '').toLowerCase() !== 'video';
  return isImageNote || !src.includes('xsec_token=');
}

export function authorMissingFollowers(a: Row | undefined, fallbackPlatform?: string): boolean {
  if (!a || a.followers == null) return true;
  const plat = String(a.platform || fallbackPlatform || '');
  const fans = Number(a.followers);
  if ((plat === '抖音' || plat === '小红书' || plat === '视频号') && fans === 0) return true;
  if (plat === '小红书' && a.source_type === 'tikhub' && fans === 10 && !a.manual_followers) return true;
  return false;
}

export function canRefreshAuthorProfile(a: Row | undefined): boolean {
  if (!a || a.read_only) return false;
  const plat = String(a.platform || '');
  const pid = String(a.platform_id || '').trim();
  const src = String(a.source || '').trim();
  if (plat === '抖音') return Boolean(pid || a.sec_uid || /\/user\/[A-Za-z0-9_\-]+/.test(src));
  if (plat === '小红书') return XHS_UID_RE.test(pid) || /\/user\/profile\/[a-fA-F0-9]{24}/.test(src);
  if (plat === '视频号') return pid.endsWith('@finder');
  return false;
}

export function collectedTime(row: Row) {
  if (typeof row.collected_at === 'number') return row.collected_at * 1000;
  return Date.parse(row.collected_at || (row.legacy_source ? '' : row.created_at)) || 0;
}

export const date = (n: any) => (n ? new Date(Number(n) * 1000).toLocaleDateString('zh-CN') : '未知');

export type PublishedAgeInfo = {
  label: string;
  dateText: string;
  days: number | null;
  tone: 'fresh' | 'recent' | 'warm' | 'aged' | 'unknown';
};

export function describePublishedAge(publishedAt: any, nowMs: number = Date.now()): PublishedAgeInfo {
  if (publishedAt == null || publishedAt === '') {
    return { label: '发布时间未知', dateText: '', days: null, tone: 'unknown' };
  }
  let ms = NaN;
  if (typeof publishedAt === 'number' || /^[0-9]+(?:\.[0-9]+)?$/.test(String(publishedAt).trim())) {
    const num = Number(publishedAt);
    if (Number.isFinite(num) && num > 0) {
      ms = num > 1e12 ? num : num * 1000;
    }
  } else {
    ms = Date.parse(String(publishedAt));
  }
  if (!Number.isFinite(ms) || ms <= 0) {
    return { label: '发布时间未知', dateText: '', days: null, tone: 'unknown' };
  }
  const pubDate = new Date(ms);
  const dateText = pubDate.toLocaleDateString('zh-CN');
  const nowDate = new Date(nowMs);
  const todayStart = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate()).getTime();
  const pubDayStart = new Date(pubDate.getFullYear(), pubDate.getMonth(), pubDate.getDate()).getTime();
  const days = Math.round((todayStart - pubDayStart) / 86_400_000);
  if (days < 0) {
    return { label: '发布时间待核实', dateText, days: null, tone: 'unknown' };
  }
  if (days === 0) {
    return { label: '发布于今天', dateText, days: 0, tone: 'fresh' };
  }
  const tone: PublishedAgeInfo['tone'] =
    days <= 7 ? 'fresh' : days <= 30 ? 'recent' : days <= 90 ? 'warm' : 'aged';
  return { label: `发布于 ${days} 天前`, dateText, days, tone };
}

export function sourcePlatform(r: Row) {
  if (r.platform) return r.platform;
  const url = r.source || '';
  if (/douyin\.com/.test(url)) return '抖音';
  if (/xiaohongshu\.com|xhslink\./.test(url)) return '小红书';
  if (/weixin\.qq\.com\/sph|channels\.weixin/.test(url)) return '视频号';
  if (/mp\.weixin\.qq\.com/.test(url)) return '公众号';
  return '其他';
}

export const commentLabel = (r: Row) =>
  r.comments_status === 'legacy_partial'
    ? '历史存档评论，非全量'
    : r.comments_status === 'failed'
      ? '评论入库失败'
      : r.comments_status === 'skipped'
        ? '未自动采评，可按需补采'
        : r.comments_status === 'pending'
          ? '评论自动入库中'
          : r.comments_has_more
            ? '已采本次条数，仍有更多评论'
            : r.comments_fetched_at
              ? '本次评论已入库'
              : '尚未采集';

export function transcriptLabel(row: Row) {
  switch (row.transcript_status) {
    case 'queued':
      if (row.transcript_retries && row.transcript_retries > 0) {
        return row.transcript_stage || `等待自动重试提取（${row.transcript_retries}/${row.transcript_max_retries ?? 3}）`;
      }
      return row.transcript_stage && row.transcript_stage !== '已排队' ? row.transcript_stage : '逐字稿已排队';
    case 'running':
      return `逐字稿提取中 ${row.transcript_progress ?? 0}%`;
    case 'completed':
      return '';
    case 'failed':
      return '逐字稿提取失败';
    default:
      return row.transcript_supported ? '逐字稿待提取' : '';
  }
}

export function transcriptSynced(row: Row) {
  return row.transcript_status === 'completed' && row.transcript_feishu_status === 'synced';
}

export function transcriptSyncTime(row: Row) {
  return Date.parse(row.transcript_synced_at || row.transcript_updated_at || row.feishu_synced_at || '') || collectedTime(row);
}

export function viralTier(d: Row) {
  if (d.excluded_reason) return 0;
  if (d.recommended) {
    if ((d.reasons?.length || 0) >= 2 || (d.multiplier != null && d.multiplier >= 5) || d.low_fan_hit) return 3;
    return 2;
  }
  return 1;
}

export function compareViral(a: Row, b: Row) {
  const da = a.discovery || {}, db = b.discovery || {};
  return (viralTier(db) - viralTier(da))
    || ((db.reference_score ?? -1) - (da.reference_score ?? -1))
    || ((db.multiplier ?? -1) - (da.multiplier ?? -1))
    || ((b.likes || 0) - (a.likes || 0));
}

export function describeViral(r: Row, d: Row) {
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
  } else if (
    (d.multiplier != null && d.multiplier >= 1.5)
    || (r.likes || 0) >= 300
    || (d.comment_ratio != null && d.comment_ratio >= 0.02 && (r.comments_count || 0) >= 10)
  ) {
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

export function resolveDraftMaterialId(draft: Row | undefined | null, draftById: Map<string, Row>): string {
  if (!draft) return '';
  if (draft.origin_material?.id) return String(draft.origin_material.id);
  const visited = new Set<string>();
  let cur: Row | undefined = draft;
  while (cur && !visited.has(cur.id) && visited.size < 8) {
    visited.add(cur.id);
    if (cur.material_id) return String(cur.material_id);
    const nextId: unknown = cur.parent_draft_id || cur.root_draft_id;
    cur = nextId ? draftById.get(String(nextId)) : undefined;
  }
  return '';
}

export function draftTimestamp(draft: Row | undefined | null): number {
  if (!draft) return 0;
  return Date.parse(draft.updated_at || draft.created_at || '') || 0;
}

export function materialJumpTarget(
  material: Row | undefined | null,
  hasGeneratedDrafts = false,
): { page: 'pending-materials' | 'materials'; sectionLabel: string } {
  const status = String(material?.status || '');
  if (status === 'pending_rewrite') {
    return { page: 'pending-materials', sectionLabel: '待处理素材' };
  }
  if (status === 'adopted' || (hasGeneratedDrafts && status !== 'excluded')) {
    return { page: 'pending-materials', sectionLabel: '已生成文案素材' };
  }
  if (status === 'excluded') {
    return { page: 'materials', sectionLabel: '选题库 · 已标记不要的素材' };
  }
  return { page: 'materials', sectionLabel: '选题库' };
}

export function scrollMaterialRowIntoView(section: string, materialId: string) {
  const selector = `tr[data-material-section="${section}"][data-material-id="${CSS.escape(materialId)}"]`;
  let userScrolled = false;
  const cancel = () => {
    userScrolled = true;
  };
  window.addEventListener('wheel', cancel, { passive: true, once: true });
  window.addEventListener('touchstart', cancel, { passive: true, once: true });
  const centerIfNeeded = (behavior: ScrollBehavior) => {
    if (userScrolled) return;
    const el = document.querySelector<HTMLElement>(selector);
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const comfortablyVisible = rect.top >= 90 && rect.bottom <= window.innerHeight - 40;
    if (!comfortablyVisible || behavior === 'auto') {
      el.scrollIntoView({ behavior, block: 'center' });
    }
  };
  window.requestAnimationFrame(() => centerIfNeeded('auto'));
  window.setTimeout(() => centerIfNeeded('smooth'), 220);
  window.setTimeout(() => {
    centerIfNeeded('smooth');
    window.removeEventListener('wheel', cancel);
    window.removeEventListener('touchstart', cancel);
  }, 600);
}
