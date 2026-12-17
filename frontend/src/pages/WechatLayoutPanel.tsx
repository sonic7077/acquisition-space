import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  Check,
  Copy,
  FileText,
  Image as ImageIcon,
  Images,
  Link2,
  Palette,
  RefreshCw,
  Smartphone,
  Trash2,
  Video,
} from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";

type MofangTheme = {
  id: string;
  name: string;
  category: string;
  group?: string;
  featured?: boolean;
  industries: string[];
  description: string;
  palette: Record<string, string>;
};

export type WechatArticleType = "news" | "newspic";

export type OrchestrationBlock = {
  id: string;
  type: "image" | "video" | "mplink" | "miniprogram";
  position: string;
  asset_id?: string;
  url?: string;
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
};

type InsertOptions = {
  images: Array<{ id: string; filename: string; preview_url: string; bytes?: number }>;
  videos: Array<{ id: string; filename: string; draft_title?: string; bytes?: number }>;
  published_articles: Array<{ title: string; url: string; published_at?: string }>;
  miniprograms: Array<{ app_id: string; nickname: string; default_path?: string; wechat_name?: string }>;
};

const THEME_GROUPS = ["全部", "精选推荐", "雅致系列", "简约系列", "聚焦系列", "醒目系列", "科技极简", "品牌与创意"] as const;

const BLOCK_POSITIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "after_intro", label: "导语后" },
  { value: "after_section:1", label: "第 1 节后" },
  { value: "after_section:2", label: "第 2 节后" },
  { value: "middle", label: "正文中部" },
  { value: "end", label: "文末" },
];

const BLOCK_TYPE_META: Record<OrchestrationBlock["type"], { label: string; tone: string }> = {
  image: { label: "配图", tone: "is-img" },
  video: { label: "视频", tone: "is-vid" },
  mplink: { label: "内链", tone: "is-link" },
  miniprogram: { label: "小程序", tone: "is-mp" },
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
  const modeTxt = blk.mode === "card" ? "卡片" : "文字链";
  return `${blk.title || blk.nickname || blk.app_id || "关联小程序"}（${modeTxt} · ${blk.app_id || ""}）`;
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
}: {
  draft: Row;
  imageSig?: string;
  run: Ctx["run"];
  onSaved?: () => void;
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
  const [articleType, setArticleType] = useState<WechatArticleType>(initialArticleType);
  const [blocks, setBlocks] = useState<OrchestrationBlock[]>(
    Array.isArray(savedCfg.blocks) ? (savedCfg.blocks as OrchestrationBlock[]) : [],
  );
  const [insertOptions, setInsertOptions] = useState<InsertOptions>({
    images: [],
    videos: [],
    published_articles: [],
    miniprograms: [],
  });
  const [themeId, setThemeId] = useState<string>(String(savedCfg.theme_id || "elegant-gold"));
  const [themeGroup, setThemeGroup] = useState<string>("全部");
  const [customPrimary, setCustomPrimary] = useState<string>(String(savedCfg.custom_primary || ""));
  const [customPalette, setCustomPalette] = useState<Record<string, string> | null>(
    savedCfg.custom_palette && typeof savedCfg.custom_palette === "object" ? savedCfg.custom_palette : null,
  );

  // Inline block creator state
  const [addingType, setAddingType] = useState<OrchestrationBlock["type"] | null>(null);
  const [newPos, setNewPos] = useState<string>("middle");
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

  const [previewHtml, setPreviewHtml] = useState<string>("");
  const [componentsUsed, setComponentsUsed] = useState<string[]>([]);
  const [activePalette, setActivePalette] = useState<Record<string, string>>({});
  const [loadingInit, setLoadingInit] = useState<boolean>(true);
  const [rendering, setRendering] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [error, setError] = useState<string>("");
  const [notice, setNotice] = useState<string>("");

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
      // Non-fatal: manual inputs remain available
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
      setComponentsUsed(Array.isArray(res.component_labels) ? res.component_labels : []);
      if (Array.isArray(res.blocks)) setBlocks(res.blocks);
      if (res.palette && typeof res.palette === "object") setActivePalette(res.palette);
      if (isSave) {
        setNotice(
          nextArticleType === "newspic"
            ? "已保存「小绿书多图（newspic）」编排方案，推送公众号草稿箱时将按横滑图集形态推送。"
            : `已保存「${res.theme_name || nextTheme}」长图文编排方案（含 ${(res.blocks || nextBlocks).length} 个内容积木），推送公众号草稿箱时自动生效。`,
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
      api<{ themes: MofangTheme[]; default_theme_id?: string }>("/wechat/layout/themes"),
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
        setInsertOptions({
          images: Array.isArray(optsRes?.images) ? optsRes.images : [],
          videos: Array.isArray(optsRes?.videos) ? optsRes.videos : [],
          published_articles: Array.isArray(optsRes?.published_articles) ? optsRes.published_articles : [],
          miniprograms: Array.isArray(optsRes?.miniprograms) ? optsRes.miniprograms : [],
        });
        setPreviewHtml(String(prevRes.html || ""));
        setComponentsUsed(Array.isArray(prevRes.component_labels) ? prevRes.component_labels : []);
        if (Array.isArray(prevRes.blocks)) setBlocks(prevRes.blocks);
        if (prevRes.article_type === "newspic" || prevRes.article_type === "news") {
          setArticleType(prevRes.article_type);
        }
        if (prevRes.palette && typeof prevRes.palette === "object") setActivePalette(prevRes.palette);
        if (prevRes.theme_id) {
          const tid = String(prevRes.theme_id);
          setThemeId(tid);
          const matched = loadedThemes.find((item) => item.id === tid);
          if (matched && !matched.featured && matched.group) {
            setThemeGroup(matched.group);
          }
        }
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

  function openBlockCreator(type: OrchestrationBlock["type"]) {
    setError("");
    setNotice("");
    setAddingType(type);
    setNewPos(type === "miniprogram" || type === "mplink" ? "end" : "middle");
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
        setError("请先在下方上传服务端配图后再插入正文积木");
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
        setError("公众号文章内链须为真实的 https://mp.weixin.qq.com/s/... 链接（外部域名会被微信自动剥离）");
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
      setNotice(`已按品牌主色 ${clean} 自动推导完整 10 项微信安全色板`);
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
      setError("浏览器拒绝访问剪贴板，请改用「复制 HTML 源码」");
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

  const hasFeatured = useMemo(() => themes.some((t) => Boolean(t.featured)), [themes]);
  const visibleThemes = useMemo(() => {
    return themes.filter((t) => {
      if (themeGroup === "全部") return true;
      if (themeGroup === "精选推荐") return hasFeatured ? Boolean(t.featured) : true;
      return t.group === themeGroup;
    });
  }, [themes, themeGroup, hasFeatured]);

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
    () => themes.find((t) => t.id === themeId) || visibleThemes[0] || themes[0] || null,
    [themes, visibleThemes, themeId],
  );

  const newspicText = useMemo(() => stripPlainNewspicText(String(draft.body || "")), [draft.body]);

  async function selectThemeGroup(nextGroup: string) {
    setThemeGroup(nextGroup);
    const nextList = themes.filter((t) => {
      if (nextGroup === "全部") return true;
      if (nextGroup === "精选推荐") return hasFeatured ? Boolean(t.featured) : true;
      return t.group === nextGroup;
    });
    if (nextList.length && !nextList.some((t) => t.id === themeId)) {
      await selectTheme(nextList[0].id);
    }
  }

  if (loadingInit) {
    return <CartoonLoading compact text="正在加载文章排版主题与预览…" />;
  }

  return (
    <div className="mofang-panel">
      <div className="mofang-header">
        <div>
          <strong>文章排版（{articleType === "newspic" ? "小绿书图片消息" : `${themes.length || 50} 套主题 + 4 类积木`}）</strong>
          <small className="muted" style={{ display: "block", marginTop: 2 }}>
            支持「长图文（news）」与「小绿书多图（newspic）」双形态；推送公众号草稿箱时自动执行微信安全标签转存与 2.35:1 / 1:1 精确裁切。
          </small>
        </div>
      </div>

      <div className="wx-mode-tabs" role="tablist" aria-label="公众号文章形态">
        <button
          type="button"
          role="tab"
          aria-selected={articleType === "news"}
          className={`wx-mode-tab ${articleType === "news" ? "is-active" : ""}`}
          onClick={() => {
            setArticleType("news");
            setNotice("");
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
          }}
        >
          <Images size={14} />
          <span>小绿书多图（newspic）</span>
        </button>
      </div>

      {error && <div className="mofang-alert is-error">{error}</div>}
      {notice && <div className="mofang-alert is-ok">{notice}</div>}

      {articleType === "newspic" ? (
        <div className="wx-newspic-panel">
          <div className="wx-newspic-hint">
            小绿书图片消息支持 <strong>1～20 张</strong>服务端配图横向滑动（第 1 张自动作为封面），正文自动转为纯文本配文（≤ 1000 字），未认证订阅号同样支持直推草稿箱。
          </div>

          <div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <strong style={{ fontSize: 13 }}>当前横滑图集（{Math.min(insertOptions.images.length, 20)} / 20 张）</strong>
              {insertOptions.images.length > 20 && (
                <small className="error-text">超出 20 张部分推送时将自动截断</small>
              )}
            </div>
            {insertOptions.images.length === 0 ? (
              <div className="wx-newspic-empty">
                当前稿件尚未关联服务端配图。请在下方上传配图，或先使用「归藏卡片 Skill / 文案一键排版卡片」生成并关联图片。
              </div>
            ) : (
              <div className="wx-newspic-grid">
                {insertOptions.images.slice(0, 20).map((img, i) => (
                  <div key={img.id} className="wx-newspic-card">
                    <img src={img.preview_url} alt={img.filename} loading="lazy" />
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
          <div className="mofang-select-grid">
            <Field label="风格分类">
              <select
                aria-label="选择文章排版风格分类"
                disabled={rendering}
                value={themeGroup}
                onChange={(e) => void selectThemeGroup(e.target.value)}
              >
                {THEME_GROUPS.map((grp) => {
                  const count = grp === "全部"
                    ? themes.length
                    : grp === "精选推荐"
                      ? themes.filter((t) => t.featured).length
                      : themes.filter((t) => t.group === grp).length;
                  if (grp !== "全部" && count === 0) return null;
                  return (
                    <option key={grp} value={grp}>
                      {grp}（{count}）
                    </option>
                  );
                })}
              </select>
            </Field>
            <Field label="排版主题">
              <select
                aria-label="选择文章排版主题"
                disabled={rendering}
                value={themeId}
                onChange={(e) => void selectTheme(e.target.value)}
              >
                {themeGroup === "全部" && groupedAllThemes.length > 1
                  ? groupedAllThemes.map(([grp, list]) => (
                      <optgroup key={grp} label={`${grp}（${list.length}）`}>
                        {list.map((t) => (
                          <option key={t.id} value={t.id}>
                            {t.name} · {t.category}
                          </option>
                        ))}
                      </optgroup>
                    ))
                  : visibleThemes.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name} · {t.category}
                      </option>
                    ))}
              </select>
            </Field>
          </div>

          {selectedThemeObj && (
            <div className="mofang-selected-theme-bar">
              <div className="mofang-theme-swatches" aria-hidden="true">
                <span style={{ background: (customPalette || selectedThemeObj.palette).primary }} />
                <span style={{ background: (customPalette || selectedThemeObj.palette).accent }} />
                <span style={{ background: (customPalette || selectedThemeObj.palette).card_bg, border: "1px solid #e2e8f0" }} />
                <span style={{ background: (customPalette || selectedThemeObj.palette).quote_bg }} />
              </div>
              <small className="muted">
                <strong>{selectedThemeObj.name}</strong>（{selectedThemeObj.category}）
                {selectedThemeObj.description ? ` · ${selectedThemeObj.description}` : ""}
              </small>
            </div>
          )}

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
                恢复预设主题
              </button>
            )}
          </div>

          {/* 4-type compliant orchestration block builder */}
          <div className="wx-blocks-panel">
            <div className="wx-blocks-head">
              <div>
                <strong style={{ fontSize: 13 }}>正文内容编排积木（{blocks.length}）</strong>
                <small className="muted" style={{ display: "block" }}>
                  仅支持微信 API 实测放行元素：服务端配图、腾讯视频/视频资产、公众号往期文章内链、已关联小程序。
                </small>
              </div>
              <div className="wx-blocks-add-row">
                <button type="button" className="small" onClick={() => openBlockCreator("image")}>
                  <ImageIcon size={13} />+ 配图
                </button>
                <button type="button" className="small" onClick={() => openBlockCreator("video")}>
                  <Video size={13} />+ 视频
                </button>
                <button type="button" className="small" onClick={() => openBlockCreator("mplink")}>
                  <Link2 size={13} />+ 往期文章内链
                </button>
                <button type="button" className="small" onClick={() => openBlockCreator("miniprogram")}>
                  <Smartphone size={13} />+ 关联小程序
                </button>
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
                            <option value="">暂无已关联的服务端配图（请先在下方上传）</option>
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
                            本稿/同选题视频资产（{insertOptions.videos.length} 条可用 · 自动上传永久视频）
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
                          <select
                            aria-label="选择视频资产"
                            value={vidAssetId}
                            onChange={(e) => setVidAssetId(e.target.value)}
                          >
                            {insertOptions.videos.map((v) => (
                              <option key={v.id} value={v.id}>
                                {v.filename}{v.draft_title ? `（${v.draft_title}）` : ""}
                              </option>
                            ))}
                          </select>
                        </Field>
                      )}
                      <Field label="视频展示标题（选填）">
                        <input
                          value={vidTitle}
                          maxLength={80}
                          placeholder="例如：3 分钟看懂条款限制"
                          onChange={(e) => setVidTitle(e.target.value)}
                        />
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
                      <Field label="公众号文章链接（须为 mp.weixin.qq.com/s/...）">
                        <input
                          value={linkUrl}
                          placeholder="https://mp.weixin.qq.com/s/..."
                          onChange={(e) => setLinkUrl(e.target.value)}
                        />
                      </Field>
                      <Field label="卡片标题">
                        <input
                          value={linkTitle}
                          maxLength={100}
                          placeholder="例如：往期深度测评：家庭重疾险怎么配"
                          onChange={(e) => setLinkTitle(e.target.value)}
                        />
                      </Field>
                      <Field label="导读说明（选填）">
                        <input
                          value={linkSummary}
                          maxLength={140}
                          placeholder="点击延伸阅读完整对比表"
                          onChange={(e) => setLinkSummary(e.target.value)}
                        />
                      </Field>
                    </>
                  )}

                  {addingType === "miniprogram" && (
                    <>
                      {insertOptions.miniprograms.length > 0 ? (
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
                                {m.nickname}（{m.app_id}）{m.wechat_name ? ` · ${m.wechat_name}` : ""}
                              </option>
                            ))}
                          </select>
                        </Field>
                      ) : (
                        <small className="muted" style={{ gridColumn: "1 / -1" }}>
                          提示：可在「管理 → 个人配置 → 微信公众号 → 编辑」中预先维护已关联小程序清单，也可在此直接填写已与公众号绑定的小程序 AppID。
                        </small>
                      )}
                      <Field label="小程序 AppID（wx 开头，须已与公众号关联）">
                        <input
                          value={mpAppId}
                          maxLength={64}
                          placeholder="wx1234567890abcdef"
                          onChange={(e) => setMpAppId(e.target.value)}
                        />
                      </Field>
                      <Field label="小程序名称">
                        <input
                          value={mpNickname}
                          maxLength={60}
                          placeholder="例如：保险方案测算助手"
                          onChange={(e) => setMpNickname(e.target.value)}
                        />
                      </Field>
                      <Field label="跳转路径">
                        <input
                          value={mpPath}
                          maxLength={200}
                          placeholder="pages/index/index"
                          onChange={(e) => setMpPath(e.target.value)}
                        />
                      </Field>
                      <Field label="展示形态">
                        <select
                          aria-label="选择小程序展示形态"
                          value={mpMode}
                          onChange={(e) => setMpMode(e.target.value as "text" | "card")}
                        >
                          <option value="text">文字链（推荐，兼容最佳）</option>
                          <option value="card">小程序卡片（mp-miniprogram）</option>
                        </select>
                      </Field>
                      <Field label="引导文案 / 卡片标题">
                        <input
                          value={mpTitle}
                          maxLength={80}
                          placeholder="例如：一键测算家庭保费预算"
                          onChange={(e) => setMpTitle(e.target.value)}
                        />
                      </Field>
                      {mpMode === "card" && insertOptions.images.length > 0 && (
                        <Field label="小程序卡片封面图（可选）">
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
          </div>

          {componentsUsed.length > 0 && (
            <div className="mofang-used-row">
              <span className="muted">本次自动匹配组件：</span>
              {componentsUsed.map((lbl) => (
                <span key={lbl} className="mofang-chip is-used">
                  {lbl}
                </span>
              ))}
            </div>
          )}

          <div className="mofang-preview-wrap">
            {rendering ? (
              <CartoonLoading compact text="正在实时生成文章排版预览…" />
            ) : (
              <iframe
                title="文章排版预览"
                sandbox="allow-same-origin"
                className="mofang-preview-frame"
                srcDoc={buildPreviewDoc(String(draft.title || ""), previewHtml)}
              />
            )}
          </div>

          <div className="button-row" style={{ marginTop: 10 }}>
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
              复制 HTML 源码
            </button>
            <button type="button" className="text-button" disabled={rendering} onClick={() => void renderPreview()}>
              <RefreshCw size={14} />
              刷新预览
            </button>
          </div>
        </>
      )}
    </div>
  );
}
