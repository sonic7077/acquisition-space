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
    skeleton?: any[];
    reference_title?: string;
  } | null;
};

const WECHAT_THEME_QUICK_OPTIONS: Array<{ id: string; label: string }> = [
  { id: "elegant-gold", label: "雅致·古铜金（金融/保险推荐）" },
  { id: "yuelu-zaowu", label: "月鹿造物·编辑暖调（杂志专栏）" },
  { id: "minimal-navy", label: "简约·深海蓝（商务信任）" },
  { id: "focus-navy", label: "聚焦·青蓝报告（深度拆解）" },
  { id: "nyt-classic", label: "纽约时报经典（权威观点）" },
  { id: "sspai-red", label: "少数派红（干货测评）" },
  { id: "chinese", label: "国风朱砂（文化品牌）" },
  { id: "apple", label: "苹果极简蓝（科技产品）" },
  { id: "mint-fresh", label: "薄荷清新（健康生活）" },
  { id: "coffee-house", label: "暖棕咖啡屋（案例故事）" },
  { id: "monochrome", label: "黑白极简（理性思辨）" },
  { id: "wechat-native", label: "微信原生绿（清爽通用）" },
];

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
  extraJsonText: string;
  onExtraJsonTextChange: (next: string) => void;
  disabled?: boolean;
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
  extraJsonText,
  onExtraJsonTextChange,
  disabled = false,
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
    return (
      <div style={{ display: "grid", gap: 10, marginBottom: 12 }}>
        {content && (
          <div className="schema-preview" style={{ padding: "8px 10px", fontSize: 13 }}>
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
              <strong>正文插图：</strong>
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
              {localBodyCount > 0 && (
                <span className="error-text" style={{ display: "block" }}>
                  检测到 {localBodyCount} 张本机路径图片，公众号正文插图需使用服务端托管或一键排版/AI配图。
                </span>
              )}
            </div>
          </div>
        )}
        <div className="ai-media-grid">
          <Field label="文章作者（最多 8 字，可选）">
            <input
              maxLength={8}
              disabled={disabled}
              value={String(structuredOptions.author || "")}
              placeholder="留空使用账号/系统默认作者"
              onChange={(e) => onStructuredOptionsChange({ ...structuredOptions, author: e.target.value })}
            />
          </Field>
          <Field label="原文链接（可选）">
            <input
              maxLength={500}
              disabled={disabled}
              value={String(structuredOptions.content_source_url || "")}
              placeholder="https://..."
              onChange={(e) => onStructuredOptionsChange({ ...structuredOptions, content_source_url: e.target.value })}
            />
          </Field>
        </div>
        <Field label="正文魔方排版主题">
          <select
            disabled={disabled}
            value={String(structuredOptions.theme_id ?? content?.wechat_layout?.theme_id ?? "elegant-gold")}
            onChange={(e) => onStructuredOptionsChange({ ...structuredOptions, theme_id: e.target.value })}
          >
            {WECHAT_THEME_QUICK_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
          {Boolean(content?.wechat_layout?.skeleton?.length) && (
            <small className="muted" style={{ display: "block", marginTop: 4 }}>
              当前稿件已绑定对标参考骨架（{content?.wechat_layout?.skeleton?.length} 块{content?.wechat_layout?.reference_title ? ` · ${content.wechat_layout.reference_title}` : ""}），推送草稿箱时自动沿用；可在「待发布任务 → 文章魔方排版」中调整。
            </small>
          )}
        </Field>
        <Field label="文章摘要（最多 120 字，留空自动提取）">
          <input
            maxLength={120}
            disabled={disabled}
            value={String(structuredOptions.digest || "")}
            placeholder="分享卡片与消息列表下方展示的摘要"
            onChange={(e) => onStructuredOptionsChange({ ...structuredOptions, digest: e.target.value })}
          />
        </Field>
        <label className="check-row" style={{ margin: 0 }}>
          <input
            type="checkbox"
            disabled={disabled}
            checked={Boolean(structuredOptions.need_open_comment)}
            onChange={(e) => onStructuredOptionsChange({ ...structuredOptions, need_open_comment: e.target.checked })}
          />
          开启公众号文章留言功能
        </label>
      </div>
    );
  }

  return (
    <div style={{ display: "grid", gap: 10, marginBottom: 12 }}>
      {/* Layer 1: Common fields */}
      <Field label="内容形态">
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
      </Field>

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

      <Field label={`话题标签（可选，逗号或空格分隔，不含 #，当前 ${parsedTags.length}/10）`}>
        <input
          value={tagsText}
          disabled={disabled}
          onChange={(e) => onTagsTextChange(e.target.value)}
          placeholder="例如：保险科普 家庭保障 避坑指南"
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
            const val = structuredOptions[fname] ?? "";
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
              <Field key={fname} label={field.label || fname}>
                {field.type === "select" ? (
                  <select
                    aria-label={field.label || fname}
                    value={String(val)}
                    disabled={disabled}
                    onChange={(e) => setVal(e.target.value)}
                  >
                    <option value="">默认（不传）</option>
                    {(field.options || []).map((opt: Row) => (
                      <option key={String(opt.value)} value={String(opt.value)}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    aria-label={field.label || fname}
                    type={field.type === "number" ? "number" : "text"}
                    value={String(val)}
                    disabled={disabled}
                    maxLength={field.maxLength || undefined}
                    placeholder={field.placeholder || ""}
                    onChange={(e) => setVal(e.target.value)}
                  />
                )}
              </Field>
            );
          })}
        </div>
      )}

      {/* Layer 3: Collapsed advanced platformOptions JSON fallback */}
      <details>
        <summary>高级平台扩展参数 JSON（可选，覆盖或补充底层字段）</summary>
        <Field label="platformOptions（JSON 对象）">
          <textarea
            key={platCode}
            rows={3}
            maxLength={8000}
            disabled={disabled}
            value={extraJsonText}
            onChange={(e) => onExtraJsonTextChange(e.target.value)}
            placeholder='{"visibility_type": 1}'
          />
        </Field>
      </details>
    </div>
  );
}
