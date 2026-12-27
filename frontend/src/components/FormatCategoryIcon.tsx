import { BookOpen, Clapperboard, Images, Sparkles } from "lucide-react";

export function formatIconMeta(skill: string | null | undefined): {
  tone: "video" | "gzh" | "tietu" | "moments";
  label: string;
  Icon: typeof Clapperboard;
} {
  switch (skill) {
    case "gzh-writer":
      return { tone: "gzh", label: "公众号", Icon: BookOpen };
    case "tietu-writer":
      return { tone: "tietu", label: "图文贴", Icon: Images };
    case "moments-writer":
      return { tone: "moments", label: "朋友圈", Icon: Sparkles };
    case "original-video-writer":
    case "viral-rewrite-writer":
    default:
      return { tone: "video", label: "短视频", Icon: Clapperboard };
  }
}

export default function FormatCategoryIcon({
  skill,
  size = 13,
  withLabel = false,
}: {
  skill: string | null | undefined;
  size?: number;
  withLabel?: boolean;
}) {
  const { tone, label, Icon } = formatIconMeta(skill);
  return (
    <span className={`format-cat-icon is-${tone}${withLabel ? " has-label" : ""}`} title={label}>
      <Icon size={size} strokeWidth={2.3} />
      {withLabel && <span>{label}</span>}
    </span>
  );
}
