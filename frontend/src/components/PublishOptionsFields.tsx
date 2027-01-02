import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { api, type Row } from "../api";
import { Field } from "./ui";

const PLATFORM_CODE_MAP: Record<string, string> = {
  抖音: "Douyin",
  小红书: "XiaoHongShu",
  视频号: "Channels",
  哔哩哔哩: "Bili",
  B站: "Bili",
  公众号: "GongZhongHao",
};

export type MediaOptionMeta = {
  id: string;
  filename: string;
  storage_mode: string;
  local_path?: string | null;
  owner_node_id?: string | null;
  bytes?: number;
  sort_order?: number;
};

export type ScheduleContentInfo = {
  title: string;
  version?: number;
  publish_copy: string;
  tags?: string[];
  video: string | null;
  cover: string | null;
  cover2?: string | null;
  video_meta?: MediaOptionMeta | null;
  cover_meta?: MediaOptionMeta | null;
  cover2_meta?: MediaOptionMeta | null;
  images?: (string | MediaOptionMeta)[];
  image_metas?: MediaOptionMeta[];
  default_content_type?: "video" | "pics";
  wechat_layout?: {
    theme_id?: string;
    theme_name?: string;
    article_type?: "news" | "newspic";
    blocks?: any[];
    skeleton?: any[];
    reference_title?: string;
  } | null;
};

export const CHANNELS_SHORT_TITLE_ALLOWED_RE = /^[A-Za-z0-9\u4e00-\u9fff《》“”:+\-% ]+$/;
const CHANNELS_SHORT_TITLE_DISALLOWED_RE = /[^A-Za-z0-9\u4e00-\u9fff《》“”:+\-% ]+/g;

export function sanitizeChannelsShortTitle(raw: string): string {
  const normalized = String(raw || "")
    .trim()
    .replace(/：/g, ":")
    .replace(/[—–]/g, "-")
    .replace(CHANNELS_SHORT_TITLE_DISALLOWED_RE, " ")
    .replace(/\s+/g, " ")
    .trim();
  const chars = Array.from(normalized);
  return chars.length > 16 ? chars.slice(0, 16).join("").trim() : normalized;
}

export function validateChannelsShortTitle(raw: string): string | null {
  const s = String(raw || "").trim();
  const len = Array.from(s).length;
  if (!s) return "视频号短标题需 6–16 字，请填写合规短标题";
  if (len < 6 || len > 16) return `视频号短标题需 6–16 字（当前 ${len} 字）`;
  if (!CHANNELS_SHORT_TITLE_ALLOWED_RE.test(s)) {
    const bad: string[] = [];
    for (const ch of Array.from(s)) {
      if (!CHANNELS_SHORT_TITLE_ALLOWED_RE.test(ch) && !bad.includes(ch)) bad.push(ch);
    }
    const shown = bad.slice(0, 6).map((c) => `「${c}」`).join("");
    return `包含视频号不支持的字符：${shown}；仅支持中英文、数字、空格及《》“”:+- %`;
  }
  return null;
}

export function defaultStructuredOptionsForPlatform(platform: string, fallbackTitle = ""): Record<string, any> {
  const code = PLATFORM_CODE_MAP[platform] || platform;
  if (code === "Douyin") return { visibility_type: 1 };
  if (code === "XiaoHongShu") return { privacy_type: 1 };
  if (code === "Channels") {
    const cleaned = sanitizeChannelsShortTitle(fallbackTitle);
    return cleaned ? { CAT_shortTitle: cleaned } : {};
  }
  return {};
}

export function beijingDateTimeAfter(minutes: number): string {
  const nowMs = Date.now();
  const nowSec = new Date(nowMs).getSeconds();
  const effMinutes = minutes === 1 && nowSec >= 45 ? 2 : minutes;
  const targetMs = nowMs + effMinutes * 60_000;
  const bj = new Date(targetMs + 8 * 3600_000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${bj.getUTCFullYear()}-${pad(bj.getUTCMonth() + 1)}-${pad(bj.getUTCDate())}T${pad(bj.getUTCHours())}:${pad(bj.getUTCMinutes())}`;
}

export function parseTagsInput(raw: string): string[] {
  const parts = raw
    .split(/[\n,，、\s]+/)
    .map((s) => s.trim().replace(/^#+/, ""))
    .filter(Boolean);
  const dedup: string[] = [];
  for (const t of parts) {
    if (!dedup.includes(t)) dedup.push(t);
    if (dedup.length >= 10) break;
  }
  return dedup;
}

export function buildMergedPlatformOptions(
  structured: Record<string, any>,
  extraJsonText: string,
): { ok: true; value: Record<string, any> } | { ok: false; error: string } {
  const base: Record<string, any> = {};
  for (const [k, v] of Object.entries(structured)) {
    if (v === "" || v === undefined || v === null) continue;
    base[k] = v;
  }
  const raw = extraJsonText.trim();
  if (!raw) return { ok: true, value: base };
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ok: false, error: "高级平台扩展参数须为 JSON 对象（例如 {\"key\": \"value\"}）" };
    }
    return { ok: true, value: { ...base, ...parsed } };
  } catch {
    return { ok: false, error: "高级平台扩展参数 JSON 格式有误，请检查括号与引号" };
  }
}

function formatBytes(b?: number): string {
  if (!b || b <= 0) return "";
  if (b >= 1024 * 1024 * 1024) return `${(b / 1024 / 1024 / 1024).toFixed(2)} GB`;
  return `${(b / 1024 / 1024).toFixed(1)} MB`;
}

function StorageTag({ meta }: { meta?: MediaOptionMeta | null }) {
  if (!meta) return null;
  const isLocal = meta.storage_mode === "local_path";
  return (
    <span className={`badge ${isLocal ? "good" : ""}`} style={{ marginLeft: 6 }}>
      {isLocal ? "本机路径·零上传" : "服务端托管"}
      {meta.bytes ? ` · ${formatBytes(meta.bytes)}` : ""}
    </span>
  );
}

type Props = {
  platform: string;
  content?: ScheduleContentInfo | null;
  contentType: "video" | "pics" | "wechat_draft";
  onContentTypeChange: (next: "video" | "pics" | "wechat_draft") => void;
  tagsText: string;
  onTagsTextChange: (next: string) => void;
  commentText: string;
  onCommentTextChange: (next: string) => void;
  structuredOptions: Record<string, any>;
  onStructuredOptionsChange: (next: Record<string, any>) => void;
  extraJsonText?: string;
  onExtraJsonTextChange?: (next: string) => void;
  extraWechatDrafts?: Array<{ id: string; title: string; skill?: string }>;
  disabled?: boolean;
  hideContentType?: boolean;
  autoApplyDefaults?: boolean;
  autoFocusShortTitle?: boolean;
  fallbackTitle?: string;
};

export default function PublishOptionsFields({
  platform,
  content,
  contentType,
  onContentTypeChange,
  tagsText,
  onTagsTextChange,
  commentText,
  onCommentTextChange,
  structuredOptions,
  onStructuredOptionsChange,
  extraWechatDrafts = [],
  disabled = false,
  hideContentType = false,
  autoApplyDefaults = true,
  autoFocusShortTitle = false,
  fallbackTitle = "",
}: Props) {
  const [schema, setSchema] = useState<Row | null>(null);
  const [loading, setLoading] = useState(false);

  const platCode = PLATFORM_CODE_MAP[platform] || platform;
  const wechat = platCode === "GongZhongHao";

  const fetchSchema = (refresh = false) => {
    setLoading(true);
    api<Row>(`/ops/publish-options/${encodeURIComponent(platCode)}${refresh ? "?refresh=1" : ""}`)
      .then((res) => setSchema(res))
      .catch(() => setSchema(null))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    fetchSchema(false);
  }, [platCode]);

  useEffect(() => {
    if (!autoApplyDefaults || wechat) return;
    const fields: Row[] = schema?.high_freq_fields || [];
    const patch: Record<string, any> = {};
    for (const f of fields) {
      const fname = String(f.name || "");
      if (!fname) continue;
      if (f.default !== undefined && (structuredOptions[fname] === undefined || structuredOptions[fname] === "")) {
        patch[fname] = f.default;
      }
    }
    if (platCode === "Douyin" && structuredOptions.visibility_type === undefined) {
      patch.visibility_type = 1;
    }
    if (platCode === "XiaoHongShu" && structuredOptions.privacy_type === undefined) {
      patch.privacy_type = 1;
    }
    if (Object.keys(patch).length > 0) {
      onStructuredOptionsChange({ ...structuredOptions, ...patch });
    }
  }, [schema, platCode, autoApplyDefaults, wechat]);

  const defaultTypes = wechat
    ? ["wechat_draft"]
    : (platCode === "Douyin" || platCode === "XiaoHongShu")
      ? ["video", "pics"]
      : ["video"];
  const rawSupportedTypes: string[] = schema?.contentTypes?.length ? schema.contentTypes : defaultTypes;
  const supportedTypes: string[] = (platCode === "Douyin" || platCode === "XiaoHongShu") && !rawSupportedTypes.includes("pics")
    ? [...rawSupportedTypes, "pics"]
    : rawSupportedTypes;
  const highFreqFields: Row[] = schema?.high_freq_fields || [];
  const parsedTags = parseTagsInput(tagsText);

  const imageMetas: MediaOptionMeta[] = content?.image_metas
    ? content.image_metas
    : (content?.images || []).map((item, idx) =>
        typeof item === "string"
          ? { id: String(idx), filename: item, storage_mode: "server" }
          : item,
      );

  if (wechat) {
    const localBodyCount = imageMetas.filter((x) => x.storage_mode === "local_path").length;
    const articleType: "news" | "newspic" =
      structuredOptions.article_type === "newspic"
        ? "newspic"
        : structuredOptions.article_type === "news"
          ? "news"
          : content?.wechat_layout?.article_type === "newspic"
            ? "newspic"
            : "news";
    const blockCount = Array.isArray(content?.wechat_layout?.blocks) ? content.wechat_layout.blocks.length : 0;
    const selectedExtraIds: string[] = Array.isArray(structuredOptions.extra_draft_ids)
      ? structuredOptions.extra_draft_ids.filter((x: unknown): x is string => typeof x === "string" && Boolean(x))
      : [];
    const toggleExtraDraft = (did: string, checked: boolean) => {
      const nextIds = checked
        ? (selectedExtraIds.includes(did) ? selectedExtraIds : [...selectedExtraIds, did].slice(0, 7))
        : selectedExtraIds.filter((x) => x !== did);
      onStructuredOptionsChange({ ...structuredOptions, extra_draft_ids: nextIds });
    };
    return (
      <div style={{ display: "grid", gap: 10, marginBottom: 12 }}>
        <Field label="公众号文章形态">
          <div className="button-row" style={{ alignItems: "center" }}>
            <button
              type="button"
              disabled={disabled}
              className={articleType === "news" ? "primary" : ""}
              onClick={() => onStructuredOptionsChange({ ...structuredOptions, article_type: "news" })}
            >
              长图文消息（news）
            </button>
            <button
              type="button"
              disabled={disabled}
              className={articleType === "newspic" ? "primary" : ""}
              onClick={() => onStructuredOptionsChange({ ...structuredOptions, article_type: "newspic", extra_draft_ids: [] })}
            >
              小绿书多图（newspic）
            </button>
          </div>
        </Field>

        {content && (
          <div className="schema-preview" style={{ padding: "8px 10px", fontSize: 13 }}>
            {articleType === "newspic" ? (
              <div>
                <strong>小绿书横滑图集：</strong>
                {imageMetas.length > 0 ? (
                  <>
                    <span>已关联 {Math.min(imageMetas.length, 20)} 张服务端配图（首图自动作为封面，正文转为纯文本配文）</span>
                    <div className="muted" style={{ marginTop: 2, wordBreak: "break-all" }}>
                      {imageMetas.slice(0, 20).map((x) => x.filename).join("、")}
                    </div>
                  </>
                ) : (
                  <span className="error-text">小绿书多图至少需要关联 1 张服务端配图，请先前往「待发布任务」上传或生成图片</span>
                )}
              </div>
            ) : (
              <>
                <div>
                  <strong>公众号封面：</strong>
                  {content.cover || (imageMetas.length ? `将自动使用第 1 张配图（${imageMetas[0].filename}）` : "未上传（建议关联 2.35:1 封面）")}
                  <StorageTag meta={content.cover_meta} />
                  {content.cover_meta?.storage_mode === "local_path" && (
                    <span className="error-text" style={{ display: "block" }}>
                      公众号封面图需上传至服务端托管，不支持本机路径模式。
                    </span>
                  )}
                </div>
                <div style={{ marginTop: 4 }}>
                  <strong>正文插图与积木：</strong>
                  {imageMetas.length > 0 ? (
                    <>
                      <span>已关联 {imageMetas.length} 张服务端配图，推送时自动转存微信素材库并插入文章段落</span>
                      <div className="muted" style={{ marginTop: 2, wordBreak: "break-all" }}>
                        {imageMetas.map((x) => x.filename).join("、")}
                      </div>
                    </>
                  ) : (
                    <span className="muted">无正文插图（纯文字富文本排版）</span>
                  )}
                  {blockCount > 0 && (
                    <div style={{ marginTop: 3, color: "#0f766e" }}>
                      已编排 {blockCount} 个内容积木（配图/视频/内链/小程序），推送草稿箱时自动按合规标签写入
                    </div>
                  )}
                </div>
              </>
            )}
            {localBodyCount > 0 && (
              <span className="error-text" style={{ display: "block", marginTop: 4 }}>
                检测到 {localBodyCount} 张本机路径图片，公众号正文插图需使用服务端托管或一键排版/AI配图。
              </span>
            )}
          </div>
        )}

        <div className={articleType === "news" ? "ai-media-grid" : ""}>
          <Field label="文章作者（最多 8 字，可选）">
            <input
              maxLength={8}
              disabled={disabled}
              value={String(structuredOptions.author || "")}
              placeholder="留空使用账号/系统默认作者"
              onChange={(e) => onStructuredOptionsChange({ ...structuredOptions, author: e.target.value })}
            />
          </Field>
          {articleType === "news" && (
            <Field label="原文链接（可选）">
              <input
                maxLength={500}
                disabled={disabled}
                value={String(structuredOptions.content_source_url || "")}
                placeholder="https://..."
                onChange={(e) => onStructuredOptionsChange({ ...structuredOptions, content_source_url: e.target.value })}
              />
            </Field>
          )}
        </div>

        {articleType === "news" && (
          <Field label="文章摘要（最多 120 字，留空自动提取）">
            <input
              maxLength={120}
              disabled={disabled}
              value={String(structuredOptions.digest || "")}
              placeholder="分享卡片与消息列表下方展示的摘要"
              onChange={(e) => onStructuredOptionsChange({ ...structuredOptions, digest: e.target.value })}
            />
          </Field>
        )}

        <div style={{ display: "grid", gap: 6 }}>
          <label className="check-row" style={{ margin: 0 }}>
            <input
              type="checkbox"
              disabled={disabled}
              checked={Boolean(structuredOptions.need_open_comment)}
              onChange={(e) =>
                onStructuredOptionsChange({
                  ...structuredOptions,
                  need_open_comment: e.target.checked,
                  ...(e.target.checked ? {} : { only_fans_can_comment: false }),
                })
              }
            />
            开启公众号文章留言功能
          </label>
          {Boolean(structuredOptions.need_open_comment) && (
            <label className="check-row" style={{ margin: "0 0 0 22px", fontSize: 13 }}>
              <input
                type="checkbox"
                disabled={disabled}
                checked={Boolean(structuredOptions.only_fans_can_comment)}
                onChange={(e) =>
                  onStructuredOptionsChange({
                    ...structuredOptions,
                    only_fans_can_comment: e.target.checked,
                  })
                }
              />
              仅粉丝可留言（未关注读者无法留言）
            </label>
          )}
        </div>

        {articleType === "news" && extraWechatDrafts.length > 0 && (
          <details className="wx-extra-bundle" open={selectedExtraIds.length > 0}>
            <summary>
              多图文次条打包（选填，最多 7 篇 · 当前已选 {selectedExtraIds.length} 篇）
            </summary>
            <small className="muted" style={{ display: "block", margin: "4px 0 8px" }}>
              将下方已批准稿件作为第 2～8 条次条一并打包进同一条公众号多图文草稿箱。
            </small>
            <div className="wx-extra-bundle-list">
              {extraWechatDrafts.map((item) => {
                const checked = selectedExtraIds.includes(item.id);
                const capped = !checked && selectedExtraIds.length >= 7;
                return (
                  <label key={item.id} className="check-row" style={{ margin: 0, fontSize: 13 }}>
                    <input
                      type="checkbox"
                      disabled={disabled || capped}
                      checked={checked}
                      onChange={(e) => toggleExtraDraft(item.id, e.target.checked)}
                    />
                    <span>{item.title}</span>
                  </label>
                );
              })}
            </div>
          </details>
        )}
      </div>
    );
  }

  return (
    <div style={{ display: "grid", gap: 10, marginBottom: 12 }}>
      {/* Layer 1: Common fields */}
      {!hideContentType && <Field label="内容形态">
        <div className="button-row" style={{ alignItems: "center" }}>
          {supportedTypes.includes("video") && (
            <button
              type="button"
              disabled={disabled}
              className={contentType === "video" ? "primary" : ""}
              onClick={() => onContentTypeChange("video")}
            >
              视频发布
            </button>
          )}
          {supportedTypes.includes("pics") && (
            <button
              type="button"
              disabled={disabled}
              className={contentType === "pics" ? "primary" : ""}
              onClick={() => onContentTypeChange("pics")}
            >
              图文 / 长图发布
            </button>
          )}
          <button
            type="button"
            className="text-button"
            disabled={loading || disabled}
            onClick={() => fetchSchema(true)}
            title="从本机发布端重新拉取最新平台参数"
          >
            <RefreshCw size={13} />
            {loading ? "刷新参数…" : "刷新平台参数"}
          </button>
        </div>
      </Field>}

      {content && (
        <div className="schema-preview" style={{ padding: "8px 10px", fontSize: 13 }}>
          {contentType === "pics" ? (
            <div>
              <strong>图文素材：</strong>
              {imageMetas.length > 0 ? (
                <>
                  <span>
                    已关联 {imageMetas.length} 张图片（
                    {imageMetas.some((x) => x.storage_mode === "local_path") ? "含本机路径零上传" : "服务端托管"}）
                  </span>
                  <div className="muted" style={{ marginTop: 2, wordBreak: "break-all" }}>
                    {imageMetas.map((x) => x.filename).join("、")}
                  </div>
                </>
              ) : (
                <span className="error-text">当前批准版本尚未关联图文图片，请先前往「待发布任务」关联图片</span>
              )}
              {content.cover && (
                <div className="muted" style={{ marginTop: 4 }}>
                  封面图：{content.cover}
                  <StorageTag meta={content.cover_meta} />
                </div>
              )}
            </div>
          ) : (
            <div>
              <div>
                <strong>视频：</strong>
                {content.video ? (
                  <>
                    <span>{content.video}</span>
                    <StorageTag meta={content.video_meta} />
                  </>
                ) : (
                  <span className="error-text">缺少当前批准版本的视频资产</span>
                )}
              </div>
              <div className="muted" style={{ marginTop: 4 }}>
                封面：{content.cover || "未设置"}
                <StorageTag meta={content.cover_meta} />
                {schema?.supports_cover2 && (
                  <>
                    {" "}
                    · 第二封面：{content.cover2 || "未设置"}
                    <StorageTag meta={content.cover2_meta} />
                  </>
                )}
              </div>
            </div>
          )}
        </div>
      )}

      <Field label={`话题标签（已自动从稿件 #话题 同步，不含 #，当前 ${parsedTags.length}/10）`}>
        <input
          value={tagsText}
          disabled={disabled}
          onChange={(e) => onTagsTextChange(e.target.value)}
          placeholder="自动提取文稿中的 #话题；也可空格分隔补充，如：保险科普 家庭保障"
          maxLength={300}
        />
      </Field>

      <Field label="发布后自动首评（可选）">
        <input
          value={commentText}
          disabled={disabled}
          onChange={(e) => onCommentTextChange(e.target.value)}
          placeholder="留空不发首评，填写将在发布后自动评论"
          maxLength={500}
        />
      </Field>

      {/* Layer 2: Platform high-frequency structured options */}
      {highFreqFields.length > 0 && (
        <div
          style={{
            display: "grid",
            gap: 8,
            padding: "10px 12px",
            borderRadius: 8,
            border: "1px solid #e2e8f0",
            background: "#f8fafc",
          }}
        >
          <strong style={{ fontSize: 13 }}>{platform}常用参数</strong>
          {highFreqFields.map((field: Row) => {
            const fname = String(field.name);
            const hasExplicitDefault = field.default !== undefined && field.default !== null;
            const val = structuredOptions[fname] ?? (hasExplicitDefault ? field.default : "");
            const isChannelsShortTitle = platCode === "Channels" && fname === "CAT_shortTitle";
            const shortTitleStr = isChannelsShortTitle ? String(val || "") : "";
            const shortTitleErr = isChannelsShortTitle ? validateChannelsShortTitle(shortTitleStr) : null;
            const shortTitleLen = isChannelsShortTitle ? Array.from(shortTitleStr.trim()).length : 0;
            const setVal = (rawVal: string) => {
              const next = { ...structuredOptions };
              if (rawVal === "") {
                delete next[fname];
              } else if (field.value_type === "int" || field.type === "number") {
                const n = Number(rawVal);
                next[fname] = Number.isNaN(n) ? rawVal : n;
              } else {
                next[fname] = rawVal;
              }
              onStructuredOptionsChange(next);
            };
            return (
              <Field
                key={fname}
                label={
                  isChannelsShortTitle
                    ? `${field.label || fname}（必填，6–16字，当前 ${shortTitleLen}/16）`
                    : (field.label || fname)
                }
              >
                {field.type === "select" ? (
                  <select
                    aria-label={field.label || fname}
                    value={String(val)}
                    disabled={disabled}
                    onChange={(e) => setVal(e.target.value)}
                  >
                    {!hasExplicitDefault && <option value="">默认（不传）</option>}
                    {(field.options || []).map((opt: Row) => (
                      <option key={String(opt.value)} value={String(opt.value)}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                ) : (
                  <>
                    <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                      <input
                        aria-label={field.label || fname}
                        type={field.type === "number" ? "number" : "text"}
                        value={String(val)}
                        disabled={disabled}
                        autoFocus={isChannelsShortTitle && autoFocusShortTitle}
                        maxLength={field.maxLength || undefined}
                        placeholder={field.placeholder || ""}
                        style={
                          isChannelsShortTitle && shortTitleErr
                            ? { flex: 1, borderColor: "#dc2626", background: "#fef2f2" }
                            : { flex: 1 }
                        }
                        onChange={(e) => setVal(e.target.value)}
                      />
                      {isChannelsShortTitle && (
                        <button
                          type="button"
                          disabled={disabled}
                          style={{ whiteSpace: "nowrap", fontSize: 12, padding: "6px 10px" }}
                          onClick={() => {
                            const seed = shortTitleStr.trim() || content?.title || fallbackTitle || "";
                            setVal(sanitizeChannelsShortTitle(seed));
                          }}
                        >
                          一键清洗
                        </button>
                      )}
                    </div>
                    {isChannelsShortTitle && (
                      shortTitleErr ? (
                        <small className="error-text" style={{ display: "block", marginTop: 4 }}>
                          {shortTitleErr}
                        </small>
                      ) : (
                        <small style={{ display: "block", marginTop: 4, color: "#0f766e" }}>
                          ✓ 符合视频号短标题格式（{shortTitleLen}/16 字）
                        </small>
                      )
                    )}
                  </>
                )}
              </Field>
            );
          })}
        </div>
      )}
    </div>
  );
}
