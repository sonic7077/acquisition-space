import type { Row } from "../api";

export const FORMAT_NAMES = {
  "original-video-writer": "原创口播视频（短视频）",
  "gzh-writer": "公众号写手",
  "tietu-writer": "图文贴写手",
  "moments-writer": "朋友圈写手",
} as const;

export type Format = keyof typeof FORMAT_NAMES;

export function formatName(skill: string | null | undefined) {
  return skill === "viral-rewrite-writer" ? "复刻口播写手" :
    (skill && FORMAT_NAMES[skill as Format]) || "未指定写手";
}

export function publishDraftLabel(draft: Row) {
  const title = draft.title?.trim() || "未命名稿件";
  const writer = draft.publish_derivative ? formatName(draft.skill) :
    draft.writer_name || draft.writer_snapshot?.name || formatName(draft.skill);
  return `${title}-${writer}`;
}
