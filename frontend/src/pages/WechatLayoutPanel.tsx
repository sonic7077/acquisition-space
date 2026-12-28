import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Check,
  CheckCircle2,
  Copy,
  FileText,
  HelpCircle,
  Image as ImageIcon,
  Images,
  Link2,
  ListChecks,
  Palette,
  RefreshCw,
  Scale,
  ShieldCheck,
  Smartphone,
  Sparkles,
  Trash2,
  Video,
} from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import ImageLightbox, { type LightboxImage } from "../components/ImageLightbox";
import type { Ctx } from "../context";

type MofangTheme = {
  id: string;
  name: string;
  short_name?: string;
  scene_label?: string;
  category: string;
  group?: string;
  featured?: boolean;
  curated?: boolean;
  industries: string[];
  description: string;
  palette: Record<string, string>;
};

export type WechatArticleType = "news" | "newspic";

export type OrchestrationBlockType =
  | "image"
  | "video"
  | "mplink"
  | "miniprogram"
  | "myth_fact"
  | "verdict"
  | "checklist"
  | "faq"
  | "swipe_gallery";

export type OrchestrationBlock = {
  id: string;
  type: OrchestrationBlockType;
  position: string;
  asset_id?: string;
  asset_ids?: string[];
  url?: string;
  urls?: string[];
  filename?: string;
  caption?: string;
  source?: "tencent" | "asset";
  vid?: string;
  video_media_id?: string;
  title?: string;
  summary?: string;
  app_id?: string;
  nickname?: string;
  path?: string;
  mode?: "card" | "text";
  image_url?: string;
  myth?: string;
  fact?: string;
  badge?: string;
  conclusion?: string;
  detail?: string;
  items?: string[];
  qa_items?: Array<{ q: string; a: string }>;
};

type InsertOptions = {
  images: Array<{ id: string; filename: string; preview_url: string; bytes?: number }>;
  videos: Array<{ id: string; filename: string; draft_title?: string; bytes?: number }>;
  published_articles: Array<{ title: string; url: string; published_at?: string }>;
  miniprograms: Array<{ app_id: string; nickname: string; default_path?: string; wechat_name?: string; oa_nickname?: string }>;
};

type InspectItem = {
  id: string;
  label: string;
  status: "pass" | "warning" | "blocker";
  detail: string;
  action?: string;
};

type InspectReport = {
  ready: boolean;
  article_type: string;
  summary: string;
  blockers: InspectItem[];
  warnings: InspectItem[];
  checks: InspectItem[];
};

type TitleCandidate = {
  title: string;
  angle: string;
  chars: number;
};

const FALLBACK_CURATED_IDS = [
  "elegant-gold",
  "elegant-navy",
  "yuelu-zaowu",
  "sspai-red",
  "mint-fresh",
  "monochrome",
];

const CURATED_FALLBACK_META: Record<string, { short: string; scene: string }> = {
  "elegant-gold": { short: "金融古铜金", scene: "保险规划 · 深度测评" },
  "elegant-navy": { short: "商务深海蓝", scene: "方案对比 · 专业报告" },
  "yuelu-zaowu": { short: "杂志暖调", scene: "专栏叙事 · 案例拆解" },
  "sspai-red": { short: "测评避坑红", scene: "理赔避坑 · 条款红线" },
  "mint-fresh": { short: "健康翡翠绿", scene: "医疗科普 · 家庭保障" },
  "monochrome": { short: "极简黑白", scene: "纯净长文 · 观点随笔" },
};

const BLOCK_POSITIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "after_intro", label: "导语后" },
  { value: "after_section:1", label: "第 1 节后" },
  { value: "after_section:2", label: "第 2 节后" },
  { value: "middle", label: "正文中部" },
  { value: "end", label: "文末" },
];

const BLOCK_TYPE_META: Record<OrchestrationBlockType, { label: string; tone: string }> = {
  image: { label: "配图", tone: "is-img" },
  video: { label: "视频", tone: "is-vid" },
  mplink: { label: "内链", tone: "is-link" },
  miniprogram: { label: "小程序", tone: "is-mp" },
  myth_fact: { label: "误区对比", tone: "is-card" },
  verdict: { label: "结论卡", tone: "is-card" },
  checklist: { label: "核对清单", tone: "is-card" },
  faq: { label: "常见问答", tone: "is-card" },
  swipe_gallery: { label: "横滑图集", tone: "is-img" },
};

const BRAND_PRIMARY_OPTIONS: ReadonlyArray<{ hex: string; label: string }> = [
  { hex: "", label: "跟随当前主题主色（默认）" },
  { hex: "#B68944", label: "古铜金（#B68944 · 金融 / 保险）" },
  { hex: "#1F4F8A", label: "深海蓝（#1F4F8A · 商务专业）" },
  { hex: "#B8623A", label: "月鹿橘棕（#B8623A · 专栏暖调）" },
  { hex: "#8B1E22", label: "国风朱砂（#8B1E22 · 文化品牌）" },
  { hex: "#07C160", label: "微信生态绿（#07C160 · 清爽通用）" },
  { hex: "#0071E3", label: "苹果科技蓝（#0071E3 · 科技极简）" },
  { hex: "#D71A1B", label: "少数派红（#D71A1B · 测评避坑）" },
  { hex: "#1A7A5A", label: "薄荷健康绿（#1A7A5A · 医疗健康）" },
  { hex: "#6F4E37", label: "暖棕咖啡（#6F4E37 · 案例叙事）" },
  { hex: "#002FA7", label: "克莱因蓝（#002FA7 · 醒目数据）" },
  { hex: "#D97724", label: "活力暖阳橙（#D97724 · 干货清单）" },
  { hex: "#6B4C9A", label: "薰衣草紫（#6B4C9A · 温柔美学）" },
  { hex: "#2C2C2C", label: "炭灰极简（#2C2C2C · 极简黑白）" },
];

type SkeletonItem = {
  index: number;
  type: string;
  label: string;
  preview: string;
};

function stripPlainNewspicText(raw: string): string {
  return String(raw || "")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^\s*#{1,6}\s+/gm, "")
    .replace(/(\*\*|__|\*|_|`)/g, "")
    .replace(/^\s*>\s?/gm, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function extractTencentVidClient(raw: string): string {
  const s = raw.trim();
  if (!s) return "";
  if (/^[a-zA-Z0-9]{10,16}$/.test(s)) return s;
  const m = s.match(/(?:[?&]vid=|\/page\/|\/cover\/[^/]+\/)([a-zA-Z0-9]{10,16})/);
  return m ? m[1] : "";
}

function describeBlock(blk: OrchestrationBlock): string {
  if (blk.type === "image") {
    return blk.caption ? `${blk.filename || "插图"} · ${blk.caption}` : (blk.filename || "服务端配图");
  }
  if (blk.type === "video") {
    const tag = blk.source === "asset" ? "服务端视频" : `腾讯视频 ${blk.vid || ""}`;
    return blk.title ? `${blk.title}（${tag}）` : tag;
  }
  if (blk.type === "mplink") {
    return blk.title || blk.url || "公众号往期文章";
  }
  if (blk.type === "miniprogram") {
    const modeTxt = blk.mode === "card" ? "卡片" : "文字链";
    return `${blk.title || blk.nickname || blk.app_id || "关联小程序"}（${modeTxt}）`;
  }
  if (blk.type === "myth_fact") {
    return `${blk.title || "误区 vs 真相"}：${(blk.myth || "").slice(0, 18)}…`;
  }
  if (blk.type === "verdict") {
    return `[${blk.badge || "结论"}] ${(blk.conclusion || "").slice(0, 24)}`;
  }
  if (blk.type === "checklist") {
    return `${blk.title || "核对清单"}（${(blk.items || []).length} 条）`;
  }
  if (blk.type === "faq") {
    return `${blk.title || "常见问答"}（${(blk.qa_items || []).length} 组）`;
  }
  if (blk.type === "swipe_gallery") {
    const count = (blk.asset_ids || blk.urls || []).length;
    return `${blk.title || "横滑图集"}（${count} 张图）`;
  }
  return "内容模块";
}

function buildPreviewDoc(title: string, innerHtml: string): string {
  const safeTitle = title
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
  const baseOrigin = typeof window !== "undefined" && window.location?.origin ? `${window.location.origin}/` : "/";
  const safeBase = baseOrigin.replace(/"/g, "&quot;");
  return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<base href="${safeBase}" />
<style>
  body { margin: 0; padding: 14px 12px 24px; background: #f3f4f6; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif; }
  .wx-header { max-width: 780px; margin: 0 auto 12px; padding: 0 4px; }
  .wx-title { font-size: 20px; font-weight: 700; color: #111827; line-height: 1.4; margin: 0 0 6px; }
  .wx-meta { font-size: 12px; color: #6b7280; }
</style>
</head>
<body>
  <div class="wx-header">
    <h1 class="wx-title">${safeTitle || "公众号文章预览"}</h1>
    <div class="wx-meta">微信公众号移动端排版预览</div>
  </div>
  ${innerHtml}
</body>
</html>`;
}

export default function WechatLayoutPanel({
  draft,
  imageSig,
  run,
  onSaved,
  onOpenMediaTab,
}: {
  draft: Row;
  imageSig?: string;
  run: Ctx["run"];
  onSaved?: () => void;
  onOpenMediaTab?: () => void;
}) {
  const savedCfg = (draft.wechat_layout && typeof draft.wechat_layout === "object" ? draft.wechat_layout : {}) as Row;
  const savedSkeleton: SkeletonItem[] = Array.isArray(savedCfg.skeleton) ? savedCfg.skeleton : [];
  const savedRefUrl = String(savedCfg.reference_url || "");
  const savedRefTitle = String(savedCfg.reference_title || "");
  const initialArticleType: WechatArticleType =
    savedCfg.article_type === "newspic"
      ? "newspic"
      : savedCfg.article_type === "news"
        ? "news"
        : draft.skill === "tietu-writer"
          ? "newspic"
          : "news";

  const [themes, setThemes] = useState<MofangTheme[]>([]);
  const [curatedIds, setCuratedIds] = useState<string[]>(FALLBACK_CURATED_IDS);
  const [articleType, setArticleType] = useState<WechatArticleType>(initialArticleType);
  const [displayTitle, setDisplayTitle] = useState<string>(String(draft.title || ""));
  const [blocks, setBlocks] = useState<OrchestrationBlock[]>(
    Array.isArray(savedCfg.blocks) ? (savedCfg.blocks as OrchestrationBlock[]) : [],
  );
  const [insertOptions, setInsertOptions] = useState<InsertOptions>({
    images: [],
    videos: [],
    published_articles: [],
    miniprograms: [],
  });
  const [inspectReport, setInspectReport] = useState<InspectReport | null>(null);
  const [inspectExpanded, setInspectExpanded] = useState(false);

  const [themeId, setThemeId] = useState<string>(String(savedCfg.theme_id || "elegant-gold"));
  const [customPrimary, setCustomPrimary] = useState<string>(String(savedCfg.custom_primary || ""));
  const [customPalette, setCustomPalette] = useState<Record<string, string> | null>(
    savedCfg.custom_palette && typeof savedCfg.custom_palette === "object" ? savedCfg.custom_palette : null,
  );

  // Auto-inherit personal default brand color when draft has no saved custom_primary
  useEffect(() => {
    if (savedCfg.custom_primary) return;
    let active = true;
    api<Row>("/me/brand-visual")
      .then((bv) => {
        if (!active || !bv?.enabled || !bv?.primary_color) return;
        const hex = String(bv.primary_color);
        setCustomPrimary((prev) => prev || hex);
        post("/wechat/layout/derive-palette", { primary: hex })
          .then((pRes) => {
            if (active && pRes?.palette) setCustomPalette((prev) => prev || pRes.palette);
          })
          .catch(() => {});
      })
      .catch(() => {});
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft.id]);

  // Title suggestion state (inspired by md2wechat title suggest --hook-level)
  const [titleOpen, setTitleOpen] = useState(false);
  const [hookLevel, setHookLevel] = useState<1 | 2 | 3>(2);
  const [titleLoading, setTitleLoading] = useState(false);
  const [titleCandidates, setTitleCandidates] = useState<TitleCandidate[]>([]);
  const [applyingTitle, setApplyingTitle] = useState(false);

  // Inline block creator state
  const [blocksOpen, setBlocksOpen] = useState<boolean>(Array.isArray(savedCfg.blocks) && savedCfg.blocks.length > 0);
  const [addingType, setAddingType] = useState<OrchestrationBlockType | null>(null);
  const [newPos, setNewPos] = useState<string>("middle");
  // Media/link inputs
  const [imgAssetId, setImgAssetId] = useState<string>("");
  const [imgCaption, setImgCaption] = useState<string>("");
  const [vidSource, setVidSource] = useState<"tencent" | "asset">("tencent");
  const [vidInput, setVidInput] = useState<string>("");
  const [vidAssetId, setVidAssetId] = useState<string>("");
  const [vidTitle, setVidTitle] = useState<string>("");
  const [linkUrl, setLinkUrl] = useState<string>("");
  const [linkTitle, setLinkTitle] = useState<string>("");
  const [linkSummary, setLinkSummary] = useState<string>("");
  const [mpAppId, setMpAppId] = useState<string>("");
  const [mpNickname, setMpNickname] = useState<string>("");
  const [mpPath, setMpPath] = useState<string>("pages/index/index");
  const [mpTitle, setMpTitle] = useState<string>("");
  const [mpMode, setMpMode] = useState<"text" | "card">("text");
  const [mpAssetId, setMpAssetId] = useState<string>("");
  // Structural card inputs (inspired by md2wechat layout modules)
  const [cardTitle, setCardTitle] = useState<string>("");
  const [mythText, setMythText] = useState<string>("");
  const [factText, setFactText] = useState<string>("");
  const [verdictBadge, setVerdictBadge] = useState<string>("一句话结论");
  const [verdictConclusion, setVerdictConclusion] = useState<string>("");
  const [verdictDetail, setVerdictDetail] = useState<string>("");
  const [checklistText, setChecklistText] = useState<string>("");
  const [faqQ1, setFaqQ1] = useState<string>("");
  const [faqA1, setFaqA1] = useState<string>("");
  const [faqQ2, setFaqQ2] = useState<string>("");
  const [faqA2, setFaqA2] = useState<string>("");
  const [galleryIds, setGalleryIds] = useState<string[]>([]);
  const [galleryCaption, setGalleryCaption] = useState<string>("");

  const [previewHtml, setPreviewHtml] = useState<string>("");
  const [activePalette, setActivePalette] = useState<Record<string, string>>({});
  const [loadingInit, setLoadingInit] = useState<boolean>(true);
  const [rendering, setRendering] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [error, setError] = useState<string>("");
  const [notice, setNotice] = useState<string>("");
  const [zoomImg, setZoomImg] = useState<LightboxImage | null>(null);

  useEffect(() => {
    setDisplayTitle(String(draft.title || ""));
  }, [draft.title]);

  const loadInsertOptions = async () => {
    try {
      const opts = await api<InsertOptions>(`/wechat/layout/insert-options?draft_id=${encodeURIComponent(draft.id)}`);
      setInsertOptions({
        images: Array.isArray(opts?.images) ? opts.images : [],
        videos: Array.isArray(opts?.videos) ? opts.videos : [],
        published_articles: Array.isArray(opts?.published_articles) ? opts.published_articles : [],
        miniprograms: Array.isArray(opts?.miniprograms) ? opts.miniprograms : [],
      });
    } catch {
      // Non-fatal
    }
  };

  const renderPreview = async (overrides?: {
    theme_id?: string;
    custom_primary?: string | null;
    custom_palette?: Record<string, string> | null;
    article_type?: WechatArticleType;
    blocks?: OrchestrationBlock[];
    save_to_draft?: boolean;
  }) => {
    const nextTheme = overrides?.theme_id ?? themeId;
    const nextPrimary = overrides?.custom_primary !== undefined ? overrides.custom_primary : customPrimary;
    const nextPalette = overrides?.custom_palette !== undefined ? overrides.custom_palette : customPalette;
    const nextArticleType = overrides?.article_type ?? articleType;
    const nextBlocks = overrides?.blocks ?? blocks;
    const isSave = Boolean(overrides?.save_to_draft);
    if (isSave) setSaving(true);
    else setRendering(true);
    setError("");
    try {
      const res = await post("/wechat/layout/preview", {
        draft_id: draft.id,
        theme_id: nextTheme,
        custom_primary: nextPrimary || null,
        custom_palette: nextPalette || null,
        article_type: nextArticleType,
        blocks: nextBlocks,
        skeleton: savedSkeleton,
        baoyu_cjk_format: true,
        reference_title: savedRefTitle,
        reference_url: savedRefUrl,
        save_to_draft: isSave,
      });
      setPreviewHtml(String(res.html || ""));
      if (Array.isArray(res.blocks)) setBlocks(res.blocks);
      if (res.palette && typeof res.palette === "object") setActivePalette(res.palette);
      if (res.inspect && typeof res.inspect === "object") setInspectReport(res.inspect as InspectReport);
      if (isSave) {
        setNotice(
          nextArticleType === "newspic"
            ? "已保存「小绿书多图」方案，点击底部「发送到发布任务」即可推送草稿箱。"
            : `已保存「${res.theme_name || nextTheme}」排版方案，点击底部「发送到发布任务」即可推送草稿箱。`,
        );
        onSaved?.();
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setRendering(false);
      setSaving(false);
    }
  };

  useEffect(() => {
    let active = true;
    setLoadingInit(true);
    setError("");
    Promise.all([
      api<{ themes: MofangTheme[]; curated_ids?: string[]; default_theme_id?: string }>("/wechat/layout/themes"),
      api<InsertOptions>(`/wechat/layout/insert-options?draft_id=${encodeURIComponent(draft.id)}`).catch(() => ({
        images: [],
        videos: [],
        published_articles: [],
        miniprograms: [],
      })),
      post("/wechat/layout/preview", {
        draft_id: draft.id,
        theme_id: String(savedCfg.theme_id || "elegant-gold"),
        custom_primary: savedCfg.custom_primary || null,
        custom_palette: savedCfg.custom_palette || null,
        article_type: initialArticleType,
        blocks: Array.isArray(savedCfg.blocks) ? savedCfg.blocks : [],
        skeleton: Array.isArray(savedCfg.skeleton) ? savedCfg.skeleton : [],
        baoyu_cjk_format: true,
      }),
    ])
      .then(([themeRes, optsRes, prevRes]) => {
        if (!active) return;
        const loadedThemes = themeRes.themes || [];
        setThemes(loadedThemes);
        if (Array.isArray(themeRes.curated_ids) && themeRes.curated_ids.length) {
          setCuratedIds(themeRes.curated_ids);
        }
        setInsertOptions({
          images: Array.isArray(optsRes?.images) ? optsRes.images : [],
          videos: Array.isArray(optsRes?.videos) ? optsRes.videos : [],
          published_articles: Array.isArray(optsRes?.published_articles) ? optsRes.published_articles : [],
          miniprograms: Array.isArray(optsRes?.miniprograms) ? optsRes.miniprograms : [],
        });
        setPreviewHtml(String(prevRes.html || ""));
        if (Array.isArray(prevRes.blocks)) {
          setBlocks(prevRes.blocks);
          if (prevRes.blocks.length > 0) setBlocksOpen(true);
        }
        if (prevRes.article_type === "newspic" || prevRes.article_type === "news") {
          setArticleType(prevRes.article_type);
        }
        if (prevRes.palette && typeof prevRes.palette === "object") setActivePalette(prevRes.palette);
        if (prevRes.inspect && typeof prevRes.inspect === "object") setInspectReport(prevRes.inspect as InspectReport);
        if (prevRes.theme_id) setThemeId(String(prevRes.theme_id));
      })
      .catch((err) => {
        if (active) setError(getError(err));
      })
      .finally(() => {
        if (active) setLoadingInit(false);
      });
    return () => {
      active = false;
    };
  }, [draft.id, draft.version]);

  const prevImageSig = useRef<string | undefined>(imageSig);
  useEffect(() => {
    if (prevImageSig.current === imageSig) return;
    prevImageSig.current = imageSig;
    if (!loadingInit) {
      void loadInsertOptions();
      void renderPreview();
    }
  }, [imageSig, loadingInit]);

  async function generateTitleSuggestions(level: 1 | 2 | 3 = hookLevel) {
    setHookLevel(level);
    setTitleLoading(true);
    setError("");
    try {
      const res = await post("/wechat/layout/title-suggest", {
        draft_id: draft.id,
        hook_level: level,
      });
      setTitleCandidates(Array.isArray(res?.candidates) ? res.candidates : []);
    } catch (err) {
      setError(getError(err));
    } finally {
      setTitleLoading(false);
    }
  }

  async function applySuggestedTitle(candidate: string) {
    if (!candidate.trim() || applyingTitle) return;
    setApplyingTitle(true);
    setError("");
    try {
      await run(async () => {
        const res = await post("/wechat/layout/apply-title", {
          draft_id: draft.id,
          title: candidate.trim(),
        });
        if (res?.title) {
          setDisplayTitle(String(res.title));
          setNotice(`已采用新标题「${res.title}」`);
          await renderPreview();
        }
      });
    } catch (err) {
      setError(getError(err));
    } finally {
      setApplyingTitle(false);
    }
  }

  function openBlockCreator(type: OrchestrationBlockType) {
    setError("");
    setNotice("");
    setBlocksOpen(true);
    setAddingType(type);
    setNewPos(
      type === "miniprogram" || type === "mplink" || type === "verdict" || type === "checklist"
        ? "end"
        : type === "myth_fact"
          ? "after_intro"
          : "middle",
    );
    if (type === "image") {
      setImgAssetId(insertOptions.images[0]?.id || "");
      setImgCaption("");
    } else if (type === "video") {
      setVidSource(insertOptions.videos.length > 0 ? "asset" : "tencent");
      setVidAssetId(insertOptions.videos[0]?.id || "");
      setVidInput("");
      setVidTitle(insertOptions.videos[0]?.draft_title || "");
    } else if (type === "mplink") {
      const first = insertOptions.published_articles[0];
      setLinkUrl(first?.url || "");
      setLinkTitle(first?.title || "");
      setLinkSummary("");
    } else if (type === "miniprogram") {
      const first = insertOptions.miniprograms[0];
      setMpAppId(first?.app_id || "");
      setMpNickname(first?.nickname || "");
      setMpPath(first?.default_path || "pages/index/index");
      setMpTitle(first ? `点击进入「${first.nickname}」` : "");
      setMpMode("text");
      setMpAssetId(insertOptions.images[0]?.id || "");
    } else if (type === "myth_fact") {
      setCardTitle("常见误区 vs 条款真相");
      setMythText("");
      setFactText("");
    } else if (type === "verdict") {
      setVerdictBadge("一句话结论");
      setVerdictConclusion("");
      setVerdictDetail("");
    } else if (type === "checklist") {
      setCardTitle("投保/核对行动清单");
      setChecklistText("");
    } else if (type === "faq") {
      setCardTitle("高频疑问快答");
      setFaqQ1("");
      setFaqA1("");
      setFaqQ2("");
      setFaqA2("");
    } else if (type === "swipe_gallery") {
      setCardTitle("左右滑动查看对比图");
      setGalleryIds(insertOptions.images.slice(0, 4).map((x) => x.id));
      setGalleryCaption("");
    }
  }

  async function confirmAddBlock() {
    if (!addingType) return;
    setError("");
    const id = `blk-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    let created: OrchestrationBlock | null = null;

    if (addingType === "image") {
      const picked = insertOptions.images.find((x) => x.id === imgAssetId);
      if (!picked) {
        setError("暂无已关联服务端配图，请先切换到「封面与配图」上传或生成图片");
        return;
      }
      created = {
        id,
        type: "image",
        asset_id: picked.id,
        url: picked.preview_url,
        filename: picked.filename,
        caption: imgCaption.trim(),
        position: newPos,
      };
    } else if (addingType === "video") {
      if (vidSource === "asset") {
        const picked = insertOptions.videos.find((x) => x.id === vidAssetId);
        if (!picked) {
          setError("请选择一条服务端视频资产，或切换为「腾讯视频链接 / VID」");
          return;
        }
        created = {
          id,
          type: "video",
          source: "asset",
          asset_id: picked.id,
          title: vidTitle.trim() || picked.draft_title || picked.filename,
          position: newPos,
        };
      } else {
        const vid = extractTencentVidClient(vidInput);
        if (!vid) {
          setError("请输入有效的腾讯视频链接（v.qq.com）或 11 位视频 VID");
          return;
        }
        created = {
          id,
          type: "video",
          source: "tencent",
          vid,
          title: vidTitle.trim() || "精选讲解视频",
          position: newPos,
        };
      }
    } else if (addingType === "mplink") {
      const u = linkUrl.trim();
      if (!u.startsWith("https://mp.weixin.qq.com/s/") && !u.startsWith("http://mp.weixin.qq.com/s/")) {
        setError("公众号文章内链须为真实的 https://mp.weixin.qq.com/s/... 链接");
        return;
      }
      created = {
        id,
        type: "mplink",
        url: u,
        title: linkTitle.trim() || "往期精选文章",
        summary: linkSummary.trim(),
        position: newPos,
      };
    } else if (addingType === "miniprogram") {
      const appId = mpAppId.trim();
      if (!appId.startsWith("wx") || appId.length < 8) {
        setError("请输入有效的已关联小程序 AppID（wx 开头）");
        return;
      }
      const cardImg = mpMode === "card" ? insertOptions.images.find((x) => x.id === mpAssetId) : undefined;
      created = {
        id,
        type: "miniprogram",
        app_id: appId,
        nickname: mpNickname.trim() || appId,
        path: mpPath.trim() || "pages/index/index",
        title: mpTitle.trim() || `点击进入${mpNickname.trim() || "小程序"}`,
        mode: mpMode,
        asset_id: cardImg?.id || "",
        image_url: cardImg?.preview_url || "",
        position: newPos,
      };
    } else if (addingType === "myth_fact") {
      if (!mythText.trim() || !factText.trim()) {
        setError("请填写「常见误区」和「真实口径」两栏内容");
        return;
      }
      created = {
        id,
        type: "myth_fact",
        title: cardTitle.trim() || "常见误区 vs 条款真相",
        myth: mythText.trim(),
        fact: factText.trim(),
        position: newPos,
      };
    } else if (addingType === "verdict") {
      if (!verdictConclusion.trim()) {
        setError("请填写核心判断结论");
        return;
      }
      created = {
        id,
        type: "verdict",
        badge: verdictBadge.trim() || "一句话结论",
        conclusion: verdictConclusion.trim(),
        detail: verdictDetail.trim(),
        position: newPos,
      };
    } else if (addingType === "checklist") {
      const lines = checklistText
        .split(/\r?\n/)
        .map((s) => s.replace(/^[-•·\d.\s]+/, "").trim())
        .filter(Boolean)
        .slice(0, 10);
      if (!lines.length) {
        setError("请至少填写 1 条核对清单条目（每行一条）");
        return;
      }
      created = {
        id,
        type: "checklist",
        title: cardTitle.trim() || "行动核对清单",
        items: lines,
        position: newPos,
      };
    } else if (addingType === "faq") {
      const pairs: Array<{ q: string; a: string }> = [];
      if (faqQ1.trim() || faqA1.trim()) pairs.push({ q: faqQ1.trim() || "常见问题", a: faqA1.trim() });
      if (faqQ2.trim() || faqA2.trim()) pairs.push({ q: faqQ2.trim() || "常见问题", a: faqA2.trim() });
      if (!pairs.length) {
        setError("请至少填写 1 组问与答");
        return;
      }
      created = {
        id,
        type: "faq",
        title: cardTitle.trim() || "高频疑问快答",
        qa_items: pairs,
        position: newPos,
      };
    } else if (addingType === "swipe_gallery") {
      const picked = insertOptions.images.filter((x) => galleryIds.includes(x.id));
      if (picked.length < 2) {
        setError("微信横滑图集至少勾选 2 张已关联的服务端配图（请先在「封面与配图」上传或生成图片）");
        return;
      }
      created = {
        id,
        type: "swipe_gallery",
        title: cardTitle.trim() || "左右滑动查看对比图",
        asset_ids: picked.map((x) => x.id),
        urls: picked.map((x) => x.preview_url),
        caption: galleryCaption.trim(),
        position: newPos,
      };
    }

    if (!created) return;
    const nextBlocks = [...blocks, created];
    setBlocks(nextBlocks);
    setAddingType(null);
    await renderPreview({ blocks: nextBlocks });
  }

  async function updateBlockPosition(idx: number, nextPosition: string) {
    const nextBlocks = blocks.map((b, i) => (i === idx ? { ...b, position: nextPosition } : b));
    setBlocks(nextBlocks);
    await renderPreview({ blocks: nextBlocks });
  }

  async function moveBlock(idx: number, delta: -1 | 1) {
    const target = idx + delta;
    if (target < 0 || target >= blocks.length) return;
    const nextBlocks = [...blocks];
    [nextBlocks[idx], nextBlocks[target]] = [nextBlocks[target], nextBlocks[idx]];
    setBlocks(nextBlocks);
    await renderPreview({ blocks: nextBlocks });
  }

  async function removeBlock(idx: number) {
    const nextBlocks = blocks.filter((_, i) => i !== idx);
    setBlocks(nextBlocks);
    await renderPreview({ blocks: nextBlocks });
  }

  async function selectTheme(id: string) {
    setThemeId(id);
    setCustomPrimary("");
    setCustomPalette(null);
    setNotice("");
    await renderPreview({ theme_id: id, custom_primary: null, custom_palette: null });
  }

  async function selectBrandColor(hex: string) {
    const clean = hex.trim().toUpperCase();
    if (!clean) {
      await selectTheme(themeId);
      return;
    }
    setCustomPrimary(clean);
    setError("");
    try {
      const res = await post("/wechat/layout/derive-palette", { primary: clean });
      setCustomPalette(res.palette);
      setNotice(`已按品牌主色 ${clean} 自动推导微信安全色板`);
      await renderPreview({ custom_primary: clean, custom_palette: res.palette });
    } catch (err) {
      setError(getError(err));
    }
  }

  async function copyRichWechatHtml() {
    if (!previewHtml) return;
    try {
      if (typeof ClipboardItem !== "undefined" && navigator.clipboard?.write) {
        await navigator.clipboard.write([
          new ClipboardItem({
            "text/html": new Blob([previewHtml], { type: "text/html" }),
            "text/plain": new Blob([previewHtml], { type: "text/plain" }),
          }),
        ]);
      } else {
        await navigator.clipboard.writeText(previewHtml);
      }
      setNotice("已复制微信兼容富文本，可直接粘贴到公众号后台编辑器");
    } catch {
      setError("浏览器拒绝访问剪贴板，请改用「复制 HTML」");
    }
  }

  async function copyRawHtml() {
    if (!previewHtml) return;
    try {
      await navigator.clipboard.writeText(previewHtml);
      setNotice("已复制微信纯内联 HTML 源码");
    } catch {
      setError("复制失败，请检查浏览器剪贴板权限");
    }
  }

  const curatedThemes = useMemo(() => {
    const byId = new Map(themes.map((t) => [t.id, t]));
    const picked = curatedIds.map((id) => byId.get(id)).filter((x): x is MofangTheme => Boolean(x));
    return picked.length ? picked : themes.slice(0, 6);
  }, [themes, curatedIds]);

  const groupedAllThemes = useMemo(() => {
    const order = ["雅致系列", "简约系列", "聚焦系列", "醒目系列", "科技极简", "品牌与创意"];
    const buckets = new Map<string, MofangTheme[]>();
    for (const grp of order) buckets.set(grp, []);
    for (const t of themes) {
      const grp = t.group && buckets.has(t.group) ? t.group : "品牌与创意";
      buckets.get(grp)!.push(t);
    }
    return Array.from(buckets.entries()).filter(([, list]) => list.length > 0);
  }, [themes]);

  const selectedThemeObj = useMemo(
    () => themes.find((t) => t.id === themeId) || themes[0] || null,
    [themes, themeId],
  );
  const usingExtendedTheme = Boolean(
    customPrimary || (curatedThemes.length > 0 && !curatedThemes.some((t) => t.id === themeId)),
  );

  const newspicText = useMemo(() => stripPlainNewspicText(String(draft.body || "")), [draft.body]);

  if (loadingInit) {
    return <CartoonLoading compact text="正在加载文章排版预览…" />;
  }

  const blockerCount = inspectReport?.blockers?.length || 0;
  const warningCount = inspectReport?.warnings?.length || 0;

  return (
    <div className="mofang-panel">
      {/* 1. Compact dual-mode switcher */}
      <div className="wx-mode-tabs" role="tablist" aria-label="公众号文章形态">
        <button
          type="button"
          role="tab"
          aria-selected={articleType === "news"}
          className={`wx-mode-tab ${articleType === "news" ? "is-active" : ""}`}
          onClick={() => {
            setArticleType("news");
            setNotice("");
            void renderPreview({ article_type: "news" });
          }}
        >
          <FileText size={14} />
          <span>长图文编排（news）</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={articleType === "newspic"}
          className={`wx-mode-tab ${articleType === "newspic" ? "is-active" : ""}`}
          onClick={() => {
            setArticleType("newspic");
            setAddingType(null);
            setNotice("");
            void renderPreview({ article_type: "newspic" });
          }}
        >
          <Images size={14} />
          <span>小绿书多图（newspic）</span>
        </button>
      </div>

      {/* 2. Pre-publish WeChat compliance readiness bar (inspired by md2wechat inspect) */}
      {inspectReport && (
        <div
          className={`wx-inspect-bar ${blockerCount > 0 ? "is-blocker" : warningCount > 0 ? "is-warn" : "is-ready"}`}
          aria-label="微信发布前合规体检"
        >
          <div className="wx-inspect-head">
            <span className="wx-inspect-title">
              {blockerCount > 0 ? (
                <AlertCircle size={14} />
              ) : warningCount > 0 ? (
                <AlertTriangle size={14} />
              ) : (
                <ShieldCheck size={14} />
              )}
              <span>{inspectReport.summary}</span>
            </span>
            <div className="button-row" style={{ gap: 6 }}>
              {onOpenMediaTab &&
                inspectReport.checks.some((c) => c.action === "open_media" && c.status !== "pass") && (
                  <button type="button" className="text-button small" onClick={onOpenMediaTab}>
                    去配封面/配图 →
                  </button>
                )}
              <button
                type="button"
                className="text-button small"
                onClick={() => setInspectExpanded((v) => !v)}
              >
                {inspectExpanded ? "收起明细" : "体检明细"}
              </button>
            </div>
          </div>
          {inspectExpanded && (
            <ul className="wx-inspect-list">
              {inspectReport.checks.map((item) => (
                <li key={item.id} className={`is-${item.status}`}>
                  <strong>{item.label}：</strong>
                  <span>{item.detail}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {error && <div className="mofang-alert is-error">{error}</div>}
      {notice && <div className="mofang-alert is-ok">{notice}</div>}

      {/* 3. Streamlined News mode OR Newspic mode */}
      {articleType === "newspic" ? (
        <div className="wx-newspic-panel">
          <div className="wx-newspic-hint">
            小绿书多图支持 <strong>1～20 张</strong>服务端配图横向滑动（第 1 张自动作封面），正文自动转为纯文本配文（≤ 1000 字），未认证订阅号也可直推草稿箱。
          </div>

          <div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <strong style={{ fontSize: 13 }}>当前横滑图集（{Math.min(insertOptions.images.length, 20)} / 20 张）</strong>
              {onOpenMediaTab && (
                <button type="button" className="text-button small" onClick={onOpenMediaTab}>
                  去「封面与配图」添加图片 →
                </button>
              )}
            </div>
            {insertOptions.images.length === 0 ? (
              <div className="wx-newspic-empty">
                当前稿件尚未关联服务端配图。
                {onOpenMediaTab ? (
                  <>
                    {" "}
                    <button type="button" className="text-button" onClick={onOpenMediaTab}>
                      点击前往「封面与配图」上传或生成图片
                    </button>
                  </>
                ) : (
                  " 请在下方上传或生成配图。"
                )}
              </div>
            ) : (
              <div className="wx-newspic-grid">
                {insertOptions.images.slice(0, 20).map((img, i) => (
                  <div key={img.id} className="wx-newspic-card">
                    <img
                      src={img.preview_url}
                      alt={img.filename}
                      loading="lazy"
                      title="点击放大查看图片"
                      style={{ cursor: "zoom-in" }}
                      onClick={() => setZoomImg({ src: img.preview_url, alt: img.filename })}
                    />
                    <span className={`wx-newspic-badge ${i === 0 ? "is-cover" : ""}`}>
                      {i === 0 ? "首图 · 封面" : `#${i + 1}`}
                    </span>
                    <small className="wx-newspic-name" title={img.filename}>{img.filename}</small>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="wx-newspic-copy-box">
            <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
              <strong style={{ fontSize: 12.5 }}>纯文本配文预览</strong>
              <small className={newspicText.length > 1000 ? "error-text" : "muted"}>
                {Math.min(newspicText.length, 1000)} / 1000 字{newspicText.length > 1000 ? "（推送时自动截断）" : ""}
              </small>
            </div>
            <div className="wx-newspic-copy-text">{newspicText.slice(0, 1000) || "（当前稿件暂无正文）"}</div>
          </div>

          <div className="button-row" style={{ marginTop: 4 }}>
            <button
              type="button"
              className="primary"
              disabled={saving || rendering}
              onClick={() => void run(async () => { await renderPreview({ article_type: "newspic", save_to_draft: true }); })}
            >
              <Check size={15} />
              {saving ? "保存中…" : "保存小绿书方案到稿件"}
            </button>
            <button type="button" className="text-button" onClick={() => void loadInsertOptions()}>
              <RefreshCw size={14} />
              刷新图集
            </button>
          </div>
        </div>
      ) : (
        <>
          {/* 3A. Streamlined 6 curated 1-click theme cards */}
          <div className="wx-style-section">
            <div className="wx-style-head">
              <strong>选择排版风格</strong>
              <small className="muted">6 套高频精选 · 一键切换（已默认开启中文精排）</small>
            </div>
            <div className="wx-curated-grid" role="radiogroup" aria-label="精选公众号排版风格">
              {curatedThemes.map((t) => {
                const active = t.id === themeId && !customPrimary;
                const fallbackMeta = CURATED_FALLBACK_META[t.id];
                const label = t.short_name || fallbackMeta?.short || t.name;
                const scene = t.scene_label || fallbackMeta?.scene || t.category;
                return (
                  <button
                    key={t.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    disabled={rendering}
                    className={`wx-theme-card ${active ? "is-active" : ""}`}
                    onClick={() => void selectTheme(t.id)}
                  >
                    <span className="wx-theme-dots" aria-hidden="true">
                      <span style={{ background: t.palette.primary }} />
                      <span style={{ background: t.palette.card_bg, border: "1px solid #cbd5e1" }} />
                    </span>
                    <span className="wx-theme-card-text">
                      <strong>{label}</strong>
                      <small>{scene}</small>
                    </span>
                  </button>
                );
              })}
            </div>

            {/* Secondary fold: full 50 themes + custom brand color (out of the way unless needed) */}
            <details className="wx-more-themes" open={usingExtendedTheme}>
              <summary>
                更多主题（全部 {themes.length || 50} 套）与品牌主色
                {usingExtendedTheme && selectedThemeObj ? (
                  <span className="wx-more-tag">
                    当前：{selectedThemeObj.name}
                    {customPrimary ? ` · ${customPrimary}` : ""}
                  </span>
                ) : null}
              </summary>
              <div className="wx-more-themes-body">
                <Field label="全部主题">
                  <select
                    aria-label="选择文章排版主题"
                    disabled={rendering}
                    value={themeId}
                    onChange={(e) => void selectTheme(e.target.value)}
                  >
                    {groupedAllThemes.length > 1
                      ? groupedAllThemes.map(([grp, list]) => (
                          <optgroup key={grp} label={`${grp}（${list.length}）`}>
                            {list.map((t) => (
                              <option key={t.id} value={t.id}>
                                {t.name} · {t.category}
                              </option>
                            ))}
                          </optgroup>
                        ))
                      : themes.map((t) => (
                          <option key={t.id} value={t.id}>
                            {t.name} · {t.category}
                          </option>
                        ))}
                  </select>
                </Field>
                <div className="mofang-brand-row">
                  <label className="mofang-brand-label" htmlFor="mofang-brand-select">
                    <Palette size={14} />
                    <span>品牌主色</span>
                  </label>
                  <span
                    className="mofang-brand-swatch"
                    style={{ background: customPrimary || activePalette.primary || "#B68944" }}
                    aria-hidden="true"
                  />
                  <select
                    id="mofang-brand-select"
                    aria-label="选择品牌主色"
                    className="mofang-brand-select"
                    disabled={rendering}
                    value={customPrimary ? customPrimary.toUpperCase() : ""}
                    onChange={(e) => void selectBrandColor(e.target.value)}
                  >
                    {BRAND_PRIMARY_OPTIONS.map((opt) => (
                      <option key={opt.hex || "default"} value={opt.hex}>
                        {opt.label}
                      </option>
                    ))}
                    {customPrimary && !BRAND_PRIMARY_OPTIONS.some((o) => o.hex === customPrimary.toUpperCase()) && (
                      <option value={customPrimary.toUpperCase()}>已套用色值（{customPrimary.toUpperCase()}）</option>
                    )}
                  </select>
                  {customPalette && (
                    <button type="button" className="text-button" onClick={() => void selectTheme(themeId)}>
                      恢复预设
                    </button>
                  )}
                </div>
              </div>
            </details>
          </div>

          {/* 3B. On-demand WeChat Title Optimizer (inspired by md2wechat title suggest --hook-level) */}
          <details
            className="wx-tool-fold"
            open={titleOpen}
            onToggle={(e) => setTitleOpen((e.currentTarget as HTMLDetailsElement).open)}
          >
            <summary>
              <Sparkles size={13} />
              <span>公众号标题优化助手（3 档钩子建议）</span>
              <small className="muted" style={{ marginLeft: "auto" }}>当前 {displayTitle.length} 字</small>
            </summary>
            <div className="wx-title-opt-body">
              <div className="wx-hook-row">
                {([
                  { level: 1 as const, label: "1 档 · 克制专业" },
                  { level: 2 as const, label: "2 档 · 痛点反差" },
                  { level: 3 as const, label: "3 档 · 数字清单" },
                ]).map((opt) => (
                  <button
                    key={opt.level}
                    type="button"
                    className={`small ${hookLevel === opt.level ? "primary" : ""}`}
                    disabled={titleLoading}
                    onClick={() => void generateTitleSuggestions(opt.level)}
                  >
                    {opt.label}
                  </button>
                ))}
                <button
                  type="button"
                  className="small"
                  disabled={titleLoading}
                  onClick={() => void generateTitleSuggestions(hookLevel)}
                >
                  {titleLoading ? "生成中…" : "生成备选标题"}
                </button>
              </div>
              {titleCandidates.length > 0 && (
                <div className="wx-title-cands">
                  {titleCandidates.map((cand, idx) => (
                    <div key={idx} className="wx-title-cand-row">
                      <div className="wx-title-cand-main">
                        <span className="wx-block-pill is-card">{cand.angle}</span>
                        <span>{cand.title}</span>
                        <small className="muted">{cand.chars} 字</small>
                      </div>
                      <button
                        type="button"
                        className="text-button small"
                        disabled={applyingTitle}
                        onClick={() => void applySuggestedTitle(cand.title)}
                      >
                        <CheckCircle2 size={13} />
                        选用
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </details>

          {/* 3C. Streamlined Content Module Orchestration (5 native WeChat cards + 4 media/link blocks) */}
          <details
            className="wx-blocks-panel"
            open={blocksOpen}
            onToggle={(e) => setBlocksOpen((e.currentTarget as HTMLDetailsElement).open)}
          >
            <summary className="wx-blocks-summary">
              <strong>正文内容积木（已插入 {blocks.length} 个）</strong>
              <small className="muted">误区对比 / 结论卡 / 核对清单 / 问答 / 横滑图 / 视频 / 内链 / 小程序</small>
            </summary>

            <div className="wx-blocks-groups">
              <div className="wx-blocks-group-row">
                <span className="wx-blocks-group-label">结构卡片</span>
                <div className="wx-blocks-add-row">
                  <button type="button" className="small" onClick={() => openBlockCreator("myth_fact")}>
                    <Scale size={12} />+ 误区/真相卡
                  </button>
                  <button type="button" className="small" onClick={() => openBlockCreator("verdict")}>
                    <CheckCircle2 size={12} />+ 结论判断卡
                  </button>
                  <button type="button" className="small" onClick={() => openBlockCreator("checklist")}>
                    <ListChecks size={12} />+ 核对清单
                  </button>
                  <button type="button" className="small" onClick={() => openBlockCreator("faq")}>
                    <HelpCircle size={12} />+ 常见问答
                  </button>
                  <button type="button" className="small" onClick={() => openBlockCreator("swipe_gallery")}>
                    <Images size={12} />+ 横滑图集
                  </button>
                </div>
              </div>
              <div className="wx-blocks-group-row">
                <span className="wx-blocks-group-label">媒体跳转</span>
                <div className="wx-blocks-add-row">
                  <button type="button" className="small" onClick={() => openBlockCreator("image")}>
                    <ImageIcon size={12} />+ 配图
                  </button>
                  <button type="button" className="small" onClick={() => openBlockCreator("video")}>
                    <Video size={12} />+ 视频
                  </button>
                  <button type="button" className="small" onClick={() => openBlockCreator("mplink")}>
                    <Link2 size={12} />+ 往期文章内链
                  </button>
                  <button type="button" className="small" onClick={() => openBlockCreator("miniprogram")}>
                    <Smartphone size={12} />+ 关联小程序
                  </button>
                </div>
              </div>
            </div>

            {addingType && (
              <div className="wx-block-creator">
                <div className="wx-block-creator-grid">
                  <Field label="插入位置">
                    <select aria-label="选择积木插入位置" value={newPos} onChange={(e) => setNewPos(e.target.value)}>
                      {BLOCK_POSITIONS.map((p) => (
                        <option key={p.value} value={p.value}>{p.label}</option>
                      ))}
                    </select>
                  </Field>

                  {addingType === "myth_fact" && (
                    <>
                      <Field label="卡片标题">
                        <input value={cardTitle} maxLength={60} onChange={(e) => setCardTitle(e.target.value)} />
                      </Field>
                      <Field label="常见误区（红底警示）">
                        <textarea
                          rows={2}
                          maxLength={240}
                          placeholder="例如：很多人以为买了特药金就能全额报销所有靶向药"
                          value={mythText}
                          onChange={(e) => setMythText(e.target.value)}
                        />
                      </Field>
                      <Field label="真实口径（绿底纠偏）">
                        <textarea
                          rows={2}
                          maxLength={360}
                          placeholder="例如：需看清比例限制（30%/50%）以及药品是否在合同特药目录内"
                          value={factText}
                          onChange={(e) => setFactText(e.target.value)}
                        />
                      </Field>
                    </>
                  )}

                  {addingType === "verdict" && (
                    <>
                      <Field label="判断标签">
                        <input value={verdictBadge} maxLength={24} placeholder="一句话结论 / 避坑红线" onChange={(e) => setVerdictBadge(e.target.value)} />
                      </Field>
                      <Field label="核心结论">
                        <textarea
                          rows={2}
                          maxLength={260}
                          placeholder="例如：更担心进口靶向药选康乐，看重现金赔付灵活度选超级玛丽18号"
                          value={verdictConclusion}
                          onChange={(e) => setVerdictConclusion(e.target.value)}
                        />
                      </Field>
                      <Field label="补充说明（选填）">
                        <input
                          value={verdictDetail}
                          maxLength={280}
                          placeholder="适用人群或核对提醒"
                          onChange={(e) => setVerdictDetail(e.target.value)}
                        />
                      </Field>
                    </>
                  )}

                  {addingType === "checklist" && (
                    <>
                      <Field label="清单标题">
                        <input value={cardTitle} maxLength={60} onChange={(e) => setCardTitle(e.target.value)} />
                      </Field>
                      <div style={{ gridColumn: "1 / -1" }}>
                        <Field label="清单条目（每行 1 条，最多 10 条）">
                          <textarea
                            rows={3}
                            placeholder={"先查是否在癌症特药目录内\n确认是否与主险共享保额\n核对两款产品的同一投保年龄口径"}
                            value={checklistText}
                            onChange={(e) => setChecklistText(e.target.value)}
                          />
                        </Field>
                      </div>
                    </>
                  )}

                  {addingType === "faq" && (
                    <>
                      <Field label="问答卡标题">
                        <input value={cardTitle} maxLength={60} onChange={(e) => setCardTitle(e.target.value)} />
                      </Field>
                      <Field label="问题 1">
                        <input value={faqQ1} maxLength={140} placeholder="例如：其他重疾的用药能用特药金吗？" onChange={(e) => setFaqQ1(e.target.value)} />
                      </Field>
                      <Field label="回答 1">
                        <input value={faqA1} maxLength={300} placeholder="不能，该责任仅针对条款约定的癌症特药。" onChange={(e) => setFaqA1(e.target.value)} />
                      </Field>
                      <Field label="问题 2（选填）">
                        <input value={faqQ2} maxLength={140} placeholder="例如：价格差 123 元怎么比？" onChange={(e) => setFaqQ2(e.target.value)} />
                      </Field>
                      <Field label="回答 2（选填）">
                        <input value={faqA2} maxLength={300} placeholder="先确认缴费期、保额与投保年龄口径一致再对比。" onChange={(e) => setFaqA2(e.target.value)} />
                      </Field>
                    </>
                  )}

                  {addingType === "swipe_gallery" && (
                    <>
                      <Field label="图集标题">
                        <input value={cardTitle} maxLength={60} onChange={(e) => setCardTitle(e.target.value)} />
                      </Field>
                      <div style={{ gridColumn: "1 / -1" }}>
                        <Field label={`勾选横滑图片（需 ≥ 2 张，已选 ${galleryIds.length} 张）`}>
                          {insertOptions.images.length < 2 ? (
                            <small className="muted">
                              当前仅有 {insertOptions.images.length} 张服务端配图，请先在「封面与配图」中上传或生成至少 2 张图片。
                            </small>
                          ) : (
                            <div className="wx-gallery-picks">
                              {insertOptions.images.map((img) => {
                                const checked = galleryIds.includes(img.id);
                                return (
                                  <label key={img.id} className="check-row" style={{ margin: 0, fontSize: 12.5 }}>
                                    <input
                                      type="checkbox"
                                      checked={checked}
                                      onChange={(e) =>
                                        setGalleryIds((prev) =>
                                          e.target.checked
                                            ? [...prev, img.id].slice(0, 8)
                                            : prev.filter((x) => x !== img.id),
                                        )
                                      }
                                    />
                                    <span>{img.filename}</span>
                                  </label>
                                );
                              })}
                            </div>
                          )}
                        </Field>
                      </div>
                      <Field label="底部图注（选填）">
                        <input value={galleryCaption} maxLength={120} placeholder="例如：左右滑动查看完整对比表" onChange={(e) => setGalleryCaption(e.target.value)} />
                      </Field>
                    </>
                  )}

                  {addingType === "image" && (
                    <>
                      <Field label="选择服务端配图">
                        <select
                          aria-label="选择配图资产"
                          value={imgAssetId}
                          onChange={(e) => setImgAssetId(e.target.value)}
                          disabled={!insertOptions.images.length}
                        >
                          {insertOptions.images.length === 0 ? (
                            <option value="">暂无已关联配图（请先去「封面与配图」添加）</option>
                          ) : (
                            insertOptions.images.map((img) => (
                              <option key={img.id} value={img.id}>{img.filename}</option>
                            ))
                          )}
                        </select>
                      </Field>
                      <Field label="图片说明 / 图注（选填）">
                        <input
                          value={imgCaption}
                          maxLength={120}
                          placeholder="例如：图 1 · 保障对比一览"
                          onChange={(e) => setImgCaption(e.target.value)}
                        />
                      </Field>
                    </>
                  )}

                  {addingType === "video" && (
                    <>
                      <Field label="视频来源">
                        <select
                          aria-label="选择视频来源"
                          value={vidSource}
                          onChange={(e) => setVidSource(e.target.value as "tencent" | "asset")}
                        >
                          <option value="tencent">腾讯视频链接 / VID（直嵌播放）</option>
                          <option value="asset" disabled={insertOptions.videos.length === 0}>
                            本稿/同选题视频资产（{insertOptions.videos.length} 条可用）
                          </option>
                        </select>
                      </Field>
                      {vidSource === "tencent" ? (
                        <Field label="腾讯视频 URL 或 VID">
                          <input
                            value={vidInput}
                            placeholder="https://v.qq.com/x/page/xxxx.html 或 11 位 VID"
                            onChange={(e) => setVidInput(e.target.value)}
                          />
                        </Field>
                      ) : (
                        <Field label="选择服务端视频资产">
                          <select aria-label="选择视频资产" value={vidAssetId} onChange={(e) => setVidAssetId(e.target.value)}>
                            {insertOptions.videos.map((v) => (
                              <option key={v.id} value={v.id}>
                                {v.filename}{v.draft_title ? `（${v.draft_title}）` : ""}
                              </option>
                            ))}
                          </select>
                        </Field>
                      )}
                      <Field label="视频展示标题（选填）">
                        <input value={vidTitle} maxLength={80} placeholder="例如：3 分钟看懂条款限制" onChange={(e) => setVidTitle(e.target.value)} />
                      </Field>
                    </>
                  )}

                  {addingType === "mplink" && (
                    <>
                      {insertOptions.published_articles.length > 0 && (
                        <Field label="快速选用本账号已发表文章">
                          <select
                            aria-label="选择往期已发表公众号文章"
                            value={linkUrl}
                            onChange={(e) => {
                              const picked = insertOptions.published_articles.find((x) => x.url === e.target.value);
                              setLinkUrl(e.target.value);
                              if (picked) setLinkTitle(picked.title);
                            }}
                          >
                            <option value="">手动粘贴公众号文章链接…</option>
                            {insertOptions.published_articles.map((art) => (
                              <option key={art.url} value={art.url}>{art.title}</option>
                            ))}
                          </select>
                        </Field>
                      )}
                      <Field label="公众号文章链接（mp.weixin.qq.com/s/...）">
                        <input value={linkUrl} placeholder="https://mp.weixin.qq.com/s/..." onChange={(e) => setLinkUrl(e.target.value)} />
                      </Field>
                      <Field label="卡片标题">
                        <input value={linkTitle} maxLength={100} placeholder="例如：往期深度测评" onChange={(e) => setLinkTitle(e.target.value)} />
                      </Field>
                      <Field label="导读说明（选填）">
                        <input value={linkSummary} maxLength={140} placeholder="点击延伸阅读完整对比表" onChange={(e) => setLinkSummary(e.target.value)} />
                      </Field>
                    </>
                  )}

                  {addingType === "miniprogram" && (
                    <>
                      {insertOptions.miniprograms.length > 0 && (
                        <Field label="选用个人配置中已关联小程序">
                          <select
                            aria-label="选择已关联小程序"
                            value={mpAppId}
                            onChange={(e) => {
                              const picked = insertOptions.miniprograms.find((m) => m.app_id === e.target.value);
                              setMpAppId(e.target.value);
                              if (picked) {
                                setMpNickname(picked.nickname);
                                setMpPath(picked.default_path || "pages/index/index");
                                setMpTitle(`点击进入「${picked.nickname}」`);
                              }
                            }}
                          >
                            <option value="">手动输入小程序 AppID…</option>
                            {insertOptions.miniprograms.map((m) => (
                              <option key={m.app_id} value={m.app_id}>
                                {m.nickname}（{m.app_id}）
                              </option>
                            ))}
                          </select>
                        </Field>
                      )}
                      <Field label="小程序 AppID（wx 开头）">
                        <input value={mpAppId} maxLength={64} placeholder="wx1234567890abcdef" onChange={(e) => setMpAppId(e.target.value)} />
                      </Field>
                      <Field label="小程序名称">
                        <input value={mpNickname} maxLength={60} placeholder="例如：保险方案测算助手" onChange={(e) => setMpNickname(e.target.value)} />
                      </Field>
                      <Field label="跳转路径">
                        <input value={mpPath} maxLength={200} placeholder="pages/index/index" onChange={(e) => setMpPath(e.target.value)} />
                      </Field>
                      <Field label="展示形态">
                        <select aria-label="选择小程序展示形态" value={mpMode} onChange={(e) => setMpMode(e.target.value as "text" | "card")}>
                          <option value="text">文字链（推荐）</option>
                          <option value="card">小程序卡片</option>
                        </select>
                      </Field>
                      <Field label="引导文案">
                        <input value={mpTitle} maxLength={80} placeholder="例如：一键测算家庭保费预算" onChange={(e) => setMpTitle(e.target.value)} />
                      </Field>
                      {mpMode === "card" && insertOptions.images.length > 0 && (
                        <Field label="卡片封面图（可选）">
                          <select value={mpAssetId} onChange={(e) => setMpAssetId(e.target.value)}>
                            <option value="">不单独指定封面</option>
                            {insertOptions.images.map((img) => (
                              <option key={img.id} value={img.id}>{img.filename}</option>
                            ))}
                          </select>
                        </Field>
                      )}
                    </>
                  )}
                </div>

                <div className="button-row" style={{ marginTop: 8 }}>
                  <button type="button" className="primary small" disabled={rendering} onClick={() => void confirmAddBlock()}>
                    确定插入积木
                  </button>
                  <button type="button" className="text-button small" onClick={() => setAddingType(null)}>
                    取消
                  </button>
                </div>
              </div>
            )}

            {blocks.length > 0 && (
              <div className="wx-block-list">
                {blocks.map((blk, idx) => {
                  const meta = BLOCK_TYPE_META[blk.type] || BLOCK_TYPE_META.image;
                  return (
                    <div key={blk.id || idx} className="wx-block-row">
                      <span className={`wx-block-pill ${meta.tone}`}>{meta.label}</span>
                      <span className="wx-block-desc" title={describeBlock(blk)}>{describeBlock(blk)}</span>
                      <select
                        aria-label={`调整第 ${idx + 1} 个积木位置`}
                        className="wx-block-pos"
                        disabled={rendering}
                        value={blk.position || "middle"}
                        onChange={(e) => void updateBlockPosition(idx, e.target.value)}
                      >
                        {BLOCK_POSITIONS.map((p) => (
                          <option key={p.value} value={p.value}>{p.label}</option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="text-button small"
                        disabled={idx === 0 || rendering}
                        aria-label="上移积木"
                        onClick={() => void moveBlock(idx, -1)}
                      >
                        <ArrowUp size={13} />
                      </button>
                      <button
                        type="button"
                        className="text-button small"
                        disabled={idx === blocks.length - 1 || rendering}
                        aria-label="下移积木"
                        onClick={() => void moveBlock(idx, 1)}
                      >
                        <ArrowDown size={13} />
                      </button>
                      <button
                        type="button"
                        className="text-button small"
                        disabled={rendering}
                        aria-label="删除积木"
                        onClick={() => void removeBlock(idx)}
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </details>

          {/* 4. Mobile preview */}
          <div className="mofang-preview-wrap">
            {rendering ? (
              <CartoonLoading compact text="正在实时生成文章排版预览…" />
            ) : (
              <iframe
                title="文章排版预览"
                sandbox="allow-same-origin"
                className="mofang-preview-frame"
                srcDoc={buildPreviewDoc(displayTitle, previewHtml)}
              />
            )}
          </div>

          <div className="button-row" style={{ marginTop: 8 }}>
            <button
              type="button"
              className="primary"
              disabled={saving || rendering}
              onClick={() => void run(async () => { await renderPreview({ article_type: "news", save_to_draft: true }); })}
            >
              <Check size={15} />
              {saving ? "保存中…" : "保存排版方案到稿件"}
            </button>
            <button type="button" disabled={!previewHtml} onClick={() => void copyRichWechatHtml()}>
              <Copy size={14} />
              复制微信富文本
            </button>
            <button type="button" className="text-button" disabled={!previewHtml} onClick={() => void copyRawHtml()}>
              复制 HTML
            </button>
            <button type="button" className="text-button" disabled={rendering} onClick={() => void renderPreview()}>
              <RefreshCw size={14} />
              刷新预览
            </button>
          </div>
        </>
      )}
      <ImageLightbox image={zoomImg} onClose={() => setZoomImg(null)} />
    </div>
  );
}
