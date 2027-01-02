import { Pagination, usePagination } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronRight,
  FolderOpen,
  HardDrive,
  Search,
  Upload,
} from "lucide-react";
import {
  api,
  callLocalAgent,
  issueLocalAgentTicket,
  post,
  uploadAsset,
  type Row,
} from "../api";
import { Badge, Empty, Card, Field, Modal, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import FormatCategoryIcon from "../components/FormatCategoryIcon";
import ImageLightbox, { type LightboxImage } from "../components/ImageLightbox";
import LocalNodeDeployBanner from "../components/LocalNodeDeployBanner";
import { type Ctx, useRows } from "../context";
import Teleprompter from "./Teleprompter";
import PendingContentDialog from "./PendingContentDialog";
import PixelMediaPanel from "./PixelMediaPanel";
import { PERSONAL_SETTINGS_TAB_KEY } from "./PersonalSettingsPage";
import AiCoverPanel from "./AiCoverPanel";
import SocialCardPanel from "./SocialCardPanel";
import MofangWechatPanel from "./MofangWechatPanel";
import BaoyuTietuPanel from "./BaoyuTietuPanel";
import {
  formatCategoryShortName,
  formatGenerateButtonLabel,
  formatName,
  publishDraftLabel,
} from "./publishDraftLabel";

const approvalTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  dateStyle: "medium",
  timeStyle: "short",
});

function isShortVideo(draft: Row) {
  return ["original-video-writer", "viral-rewrite-writer"].includes(draft.skill);
}

function isDraftApproved(draft?: Row | null): boolean {
  if (!draft) return false;
  return draft.approved_version === draft.version && draft.status === "approved";
}

function mediaChoices(draft: Row) {
  const video = {
    label: "上传视频或封面至服务端",
    hint: "支持 MP4 / MOV 视频与 PNG / JPG / WebP 封面",
    accept: ".mp4,.mov,.png,.jpg,.jpeg,.webp",
  };
  if (!draft.publish_derivative || isShortVideo(draft)) return video;
  const photos = {
    label: "上传图文配图至服务端",
    hint: "支持 PNG / JPG / WebP 图片（可多选，最多 35 张）",
    accept: ".png,.jpg,.jpeg,.webp",
  };
  if (draft.skill !== "moments-writer") return photos;
  return {
    ...video,
    label: "上传朋友圈配图或短视频至服务端",
    hint: "支持 PNG / JPG / WebP 多图或 MP4 / MOV 短视频",
  };
}

function formatSize(bytes?: number): string {
  const b = Number(bytes || 0);
  if (b >= 1024 * 1024 * 1024) return `${(b / 1024 / 1024 / 1024).toFixed(2)} GB`;
  return `${(b / 1024 / 1024).toFixed(2)} MB`;
}

function assetTypeLabel(a: Row): string {
  if (a.type === "video") return "视频";
  if (a.type === "cover") return "封面";
  if (a.type === "cover2") return "第二封面";
  if (a.type === "image") return a.sort_order != null ? `配图 #${Number(a.sort_order) + 1}` : "配图";
  return String(a.type || "素材");
}

type UploadItem = { name: string; percent: number; status: string; error?: string };
type StudioTab = "primary" | "cover" | "upload";

function mediaComplete(draft: Row) {
  return draft.media_status === "complete" || draft.media_status === "generated";
}

function generationLocked(draft?: Row) {
  return draft?.media_status === "generated" || draft?.media_status === "generated_incomplete";
}

function jobDisplayProgress(job: Row, nowMs: number): { percent: number; stage: string } {
  const base = Math.max(0, Math.min(100, Math.round(Number(job.progress ?? 0))));
  if (job.status === "completed") return { percent: 100, stage: job.stage || "已完成" };
  if (job.status === "failed") return { percent: base, stage: job.stage || "生成失败" };
  if (job.status === "queued") return { percent: Math.max(5, base || 5), stage: job.stage || "排队等待执行" };
  const startedMs = job.started_at ? Date.parse(job.started_at) : NaN;
  const elapsedSec = Number.isFinite(startedMs) ? Math.max(0, (nowMs - startedMs) / 1000) : 0;
  const estimated = base >= 85 ? base : Math.min(86, Math.max(base || 20, Math.round(20 + (elapsedSec / 35) * 65)));
  return { percent: estimated, stage: job.stage || "正在调用模型生成内容" };
}

export default function Assets(c: Ctx & { initialDraftId?: string }) {
  const assets = useRows("/assets", c.version);
  const [groups, setGroups] = useState<Row[]>([]);
  const [loadError, setLoadError] = useState("");
  const [loading, setLoading] = useState(true);
  const [target, setTarget] = useState(c.initialDraftId || "");
  const [tele, setTele] = useState<Row | null>(null);
  const [preview, setPreview] = useState("");
  const [expanded, setExpanded] = useState<string[]>([]);
  const [uploading, setUploading] = useState(false);
  const [localBusy, setLocalBusy] = useState(false);
  const [retryingJobId, setRetryingJobId] = useState("");
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const [studioTab, setStudioTab] = useState<StudioTab>("primary");
  const [myNode, setMyNode] = useState<Row | null>(null);
  const [pasteType, setPasteType] = useState<"video" | "cover" | "cover2" | "image">("video");
  const [pastePaths, setPastePaths] = useState("");
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [refreshTick, setRefreshTick] = useState(0);
  const [approvedNotice, setApprovedNotice] = useState<{ draftId?: string; title: string } | null>(null);
  const [filterMode, setFilterMode] = useState<"all" | "need_media" | "unfinished">("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [zoomImg, setZoomImg] = useState<LightboxImage | null>(null);
  const previewTrigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const coverInput = useRef<HTMLInputElement>(null);
  const cover2Input = useRef<HTMLInputElement>(null);
  const imageInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    async function load() {
      let retry = false;
      try {
        const rows = await api<Row[]>("/assets/pending-content", { signal: controller.signal });
        if (controller.signal.aborted) return;
        setGroups(rows);
        setLoadError("");
        const hasPendingTextJobs = rows.some((parent) =>
          (parent.jobs || []).some((job: Row) => ["queued", "running"].includes(job.status)),
        );
        const hasPendingMediaJobs = rows.some(
          (parent) =>
            Boolean(parent.media_job?.active) ||
            (parent.children || []).some((child: Row) => Boolean(child.media_job?.active)),
        );
        retry = hasPendingTextJobs || hasPendingMediaJobs;
      } catch (error) {
        if (controller.signal.aborted) return;
        setLoadError(getError(error));
        retry = true;
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          if (retry) timer = window.setTimeout(load, 2500);
        }
      }
    }
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [c.version, refreshTick]);

  useEffect(() => {
    try {
      const raw = window.sessionStorage.getItem("approved_draft_redirect_notice");
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed.title === "string" && Date.now() - Number(parsed.at || 0) < 3 * 60 * 1000) {
        setApprovedNotice({ draftId: parsed.draftId, title: parsed.title });
      }
      window.sessionStorage.removeItem("approved_draft_redirect_notice");
    } catch {
      // ignore storage errors
    }
  }, [c.version]);

  useEffect(() => {
    api<Row>("/ops/nodes")
      .then((res) => setMyNode(res?.my_node || null))
      .catch(() => {});
  }, [c.version]);

  const hasActiveJobs = groups.some((parent) =>
    (parent.jobs || []).some((job: Row) => ["queued", "running"].includes(job.status)),
  );

  useEffect(() => {
    if (!hasActiveJobs) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasActiveJobs]);

  const drafts = groups;
  const content = drafts.flatMap((parent) => [parent, ...(Array.isArray(parent.children) ? parent.children : [])]);
  const uploadOptions = content.filter((item) => !item.read_only && isDraftApproved(item));
  const selectedDraft = uploadOptions.find((item) => item.id === target);
  const availablePreview = content.find((item) => item.id === preview);
  const canApprove = c.can("drafts") && c.me.role !== "member";
  const media = selectedDraft && mediaChoices(selectedDraft);
  const allowsVideoGeneration = !!selectedDraft && isShortVideo(selectedDraft);
  const isWechatDerivative = Boolean(selectedDraft && selectedDraft.skill === "gzh-writer");
  const isTietuDraft = Boolean(selectedDraft && selectedDraft.skill === "tietu-writer");
  const isMomentsDraft = Boolean(selectedDraft && selectedDraft.skill === "moments-writer");
  const isImageOnlyDerivative = Boolean(selectedDraft?.publish_derivative && selectedDraft?.skill === "tietu-writer");
  const busy = uploading || localBusy;

  function groupNeedMediaCount(parent: Row): number {
    const chs = Array.isArray(parent.children) ? parent.children : [];
    const hasBackendFlags =
      typeof parent.needs_media === "boolean" || chs.some((ch: Row) => typeof ch.needs_media === "boolean");
    if (hasBackendFlags) {
      const childNeed = chs.filter(
        (ch: Row) => isDraftApproved(ch) && ch.needs_media === true && !mediaComplete(ch),
      ).length;
      const parentNeed =
        isDraftApproved(parent) && parent.needs_media === true && !mediaComplete(parent) ? 1 : 0;
      return childNeed + parentNeed;
    }
    const childNeed = chs.filter((ch: Row) => isDraftApproved(ch) && !mediaComplete(ch)).length;
    const hasCurrentApprovedChild = chs.some(
      (ch: Row) => isDraftApproved(ch) && ch.parent_version === parent.version,
    );
    const parentNeed =
      isDraftApproved(parent) && !mediaComplete(parent) && !hasCurrentApprovedChild ? 1 : 0;
    return childNeed + parentNeed;
  }

  function groupHasUnfinished(parent: Row): boolean {
    const chs = Array.isArray(parent.children) ? parent.children : [];
    const jbs = Array.isArray(parent.jobs) ? parent.jobs : [];
    return (
      jbs.some((j: Row) => ["failed", "queued", "running"].includes(j.status)) ||
      chs.some((ch: Row) => !isDraftApproved(ch) || Boolean(ch.media_job?.active) || ch.media_job?.status === "failed") ||
      Boolean(parent.media_job?.active) ||
      parent.media_job?.status === "failed"
    );
  }

  const approvedDerivativeCount = useMemo(
    () =>
      drafts.reduce((sum, parent) => {
        const chs = Array.isArray(parent.children) ? parent.children : [];
        return sum + chs.filter((ch: Row) => isDraftApproved(ch)).length;
      }, 0),
    [drafts],
  );
  const totalApprovedCount = drafts.length + approvedDerivativeCount;
  const totalNeedMediaCount = useMemo(
    () => drafts.reduce((sum, parent) => sum + groupNeedMediaCount(parent), 0),
    [drafts],
  );
  const unfinishedGroupCount = useMemo(
    () => drafts.filter((parent) => groupHasUnfinished(parent)).length,
    [drafts],
  );

  function accountDisplay(name?: unknown, username?: unknown): { primary: string; secondary: string; key: string } {
    const n = String(name || "").trim();
    const u = String(username || "").trim();
    if (n && u && n !== u) return { primary: n, secondary: u, key: u };
    if (n || u) return { primary: n || u, secondary: "", key: u || n };
    return { primary: "未知账号", secondary: "", key: "" };
  }

  function collectExtraOperators(parent: Row, primaryKey: string): string[] {
    const seen = new Set<string>(primaryKey ? [primaryKey] : []);
    const extras: string[] = [];
    const push = (name?: unknown, username?: unknown) => {
      const info = accountDisplay(name, username);
      if (!info.key || seen.has(info.key)) return;
      seen.add(info.key);
      extras.push(info.secondary ? `${info.primary}(${info.secondary})` : info.primary);
    };
    if (parent.media_job) {
      push(parent.media_job.operator_name, parent.media_job.operator_username);
    }
    for (const ch of Array.isArray(parent.children) ? parent.children : []) {
      push(ch.operator_name || ch.owner_name, ch.operator_username || ch.owner_username);
      if (ch.media_job) {
        push(ch.media_job.operator_name, ch.media_job.operator_username);
      }
    }
    for (const j of Array.isArray(parent.jobs) ? parent.jobs : []) {
      push(j.operator_name, j.operator_username);
    }
    return extras;
  }

  const isAdmin = c.me.role === "admin";
  const filteredDrafts = useMemo(() => {
    const kw = searchQuery.trim().toLowerCase();
    return drafts.filter((parent) => {
      if (filterMode === "need_media" && groupNeedMediaCount(parent) <= 0) return false;
      if (filterMode === "unfinished" && !groupHasUnfinished(parent)) return false;
      if (!kw) return true;
      const chs = Array.isArray(parent.children) ? parent.children : [];
      const jobs = Array.isArray(parent.jobs) ? parent.jobs : [];
      const matchesAccount = (row: Row) =>
        isAdmin &&
        [
          row.owner_username,
          row.owner_name,
          row.operator_username,
          row.operator_name,
          row.approved_by_username,
          row.approved_by_name,
          row.media_job?.operator_username,
          row.media_job?.operator_name,
        ].some((val) => String(val || "").toLowerCase().includes(kw));
      const parentHit =
        String(parent.title || "").toLowerCase().includes(kw) ||
        formatName(parent.skill).toLowerCase().includes(kw) ||
        matchesAccount(parent);
      if (parentHit) return true;
      if (
        jobs.some(
          (j: Row) =>
            isAdmin &&
            [j.operator_username, j.operator_name].some((val) => String(val || "").toLowerCase().includes(kw)),
        )
      ) {
        return true;
      }
      return chs.some(
        (ch: Row) =>
          String(ch.title || "").toLowerCase().includes(kw) ||
          publishDraftLabel(ch).toLowerCase().includes(kw) ||
          formatName(ch.skill).toLowerCase().includes(kw) ||
          matchesAccount(ch),
      );
    });
  }, [drafts, filterMode, searchQuery, isAdmin]);

  const selectedDraftVideos = useMemo(() => {
    if (!selectedDraft) return [];
    return assets.filter(
      (a) =>
        a.draft_id === selectedDraft.id &&
        a.draft_version === selectedDraft.version &&
        a.type === "video",
    );
  }, [assets, selectedDraft]);

  const selectedDraftImages = useMemo(() => {
    if (!selectedDraft) return [];
    return assets
      .filter(
        (a) =>
          a.draft_id === selectedDraft.id &&
          a.draft_version === selectedDraft.version &&
          a.type === "image",
      )
      .sort((a, b) => Number(a.sort_order ?? 0) - Number(b.sort_order ?? 0));
  }, [assets, selectedDraft]);

  const selectedDraftCovers = useMemo(() => {
    if (!selectedDraft) return [];
    return assets.filter(
      (a) =>
        a.draft_id === selectedDraft.id &&
        a.draft_version === selectedDraft.version &&
        (a.type === "cover" || a.type === "cover2"),
    );
  }, [assets, selectedDraft]);

  function openPreview(draftId: string, trigger: HTMLButtonElement) {
    previewTrigger.current = trigger;
    setPreview(draftId);
  }

  function closePreview() {
    setPreview("");
    previewTrigger.current?.focus();
  }

  async function retryFailedJob(parent: Row, job: Row) {
    if (retryingJobId) return;
    setRetryingJobId(job.id);
    try {
      const result = await c.run(
        () =>
          post(`/assets/pending-content/${parent.id}/generate`, {
            version: parent.version,
            skills: [job.skill],
          }),
        `已重新提交「${formatName(job.skill)}」生成任务`,
      );
      if (result) {
        setExpanded((prev) => (prev.includes(parent.id) ? prev : [...prev, parent.id]));
      }
    } finally {
      setRetryingJobId("");
    }
  }

  function openUpload(draftId: string) {
    setUploads([]);
    setPastePaths("");
    const d = uploadOptions.find((item) => item.id === draftId);
    setStudioTab("primary");
    setPasteType(d?.publish_derivative && d?.skill === "tietu-writer" ? "image" : "video");
    setTarget(draftId);
    setPreview("");
  }

  function markGenerated(draftId: string, version: number) {
    function update(draft: Row) {
      return draft.id === draftId && draft.version === version && draft.media_status !== "generated"
        ? { ...draft, media_status: "generated" }
        : draft;
    }
    setGroups((previous) =>
      previous.map((parent) => ({
        ...update(parent),
        children: parent.children.map(update),
      })),
    );
  }

  function markLayoutSaved(draftId: string, version: number) {
    function update(draft: Row) {
      return draft.id === draftId && draft.version === version && !mediaComplete(draft)
        ? { ...draft, media_status: "complete" }
        : draft;
    }
    setGroups((previous) =>
      previous.map((parent) => ({
        ...update(parent),
        children: parent.children.map(update),
      })),
    );
  }

  function mediaActions(draft: Row) {
    // Strictly hide generation / upload actions until the draft version is approved
    if (!isDraftApproved(draft)) {
      return null;
    }
    const actionLabel = generationLocked(draft)
      ? `${formatCategoryShortName(draft.skill)}生成（查看）`
      : mediaComplete(draft)
        ? `${formatCategoryShortName(draft.skill)}生成（管理）`
        : formatGenerateButtonLabel(draft.skill);
    const mediaJob = draft.media_job as Row | null | undefined;
    const showMediaProgress = Boolean(mediaJob && (mediaJob.active || mediaJob.status === "ready"));
    const showMediaFailed = Boolean(mediaJob && mediaJob.status === "failed");
    const mediaPct = showMediaProgress
      ? Math.max(0, Math.min(100, Math.round(Number(mediaJob?.progress ?? 0))))
      : 0;
    const mediaStage = showMediaProgress ? String(mediaJob?.stage || "正在生成") : "";
    const mediaFailStage = showMediaFailed
      ? String(mediaJob?.stage || `${formatCategoryShortName(draft.skill)}生成失败`)
      : "";
    const mediaFailError = showMediaFailed
      ? String(mediaJob?.error || "生成失败，请点击查看并重试")
      : "";
    return (
      <div className="pending-media-action-wrap">
        <div className="pending-media-action-btns">
          {mediaComplete(draft) && <Badge value="completed" />}
          {draft.media_status === "generated_incomplete" && <span className="badge warn">媒体待补齐</span>}
          {!draft.read_only && (
            <button
              className="text-button format-generate-link"
              type="button"
              aria-haspopup="dialog"
              disabled={busy}
              onClick={(event) => {
                previewTrigger.current = event.currentTarget;
                openUpload(draft.id);
              }}
            >
              {actionLabel}
            </button>
          )}
          {canSendToPublish(draft) && (
            <button
              className="text-button"
              type="button"
              disabled={busy}
              onClick={() => c.go("ops-tasks/new", draft.id)}
            >
              发送到发布任务
            </button>
          )}
        </div>
        {showMediaProgress && (
          <button
            type="button"
            className={`pending-media-progress${mediaJob?.active ? "" : " is-ready"}`}
            title={`${mediaStage}（${mediaPct}%），点击打开查看详情`}
            onClick={(event) => {
              previewTrigger.current = event.currentTarget;
              openUpload(draft.id);
            }}
          >
            <div className="pending-media-progress-head">
              <span className="pending-media-progress-stage">{mediaStage}</span>
              <strong>{mediaPct}%</strong>
            </div>
            <progress
              max={100}
              value={mediaPct}
              aria-label={`${formatCategoryShortName(draft.skill)}生成进度 ${mediaPct}%`}
            />
          </button>
        )}
        {showMediaFailed && (
          <button
            type="button"
            role="alert"
            className="pending-media-failed-alert"
            title={`${mediaFailStage}：${mediaFailError}`}
            onClick={(event) => {
              previewTrigger.current = event.currentTarget;
              openUpload(draft.id);
            }}
          >
            <span className="pending-media-failed-head">
              <AlertTriangle size={13} strokeWidth={2.4} aria-hidden="true" />
              <strong>{mediaFailStage}</strong>
              <span className="pending-media-failed-cta">点击重试</span>
            </span>
            <span className="pending-media-failed-detail">{mediaFailError}</span>
          </button>
        )}
      </div>
    );
  }

  function canSendToPublish(draft: Row) {
    return (
      c.can("ops-tasks") &&
      !draft.read_only &&
      mediaComplete(draft) &&
      isDraftApproved(draft) &&
      (draft.has_video || isShortVideo(draft) || ["gzh-writer", "tietu-writer", "moments-writer"].includes(draft.skill))
    );
  }

  function closeUpload() {
    if (busy) return;
    setTarget("");
    setRefreshTick((v) => v + 1);
    previewTrigger.current?.focus();
  }

  function toggle(parentId: string) {
    setExpanded((items) => (items.includes(parentId) ? items.filter((id) => id !== parentId) : [...items, parentId]));
  }

  async function upload(files: FileList | null, forcedRole?: "cover" | "cover2" | "image") {
    if (!selectedDraft || !files?.length || busy) return;
    const batch = Array.from(files);
    const draftId = selectedDraft.id;
    setUploading(true);
    setUploads(batch.map(({ name }) => ({ name, percent: 0, status: "等待上传" })));
    function update(index: number, patchVal: Partial<UploadItem>) {
      setUploads((items) => items.map((item, i) => (i === index ? { ...item, ...patchVal } : item)));
    }
    try {
      for (const [index, file] of batch.entries()) {
        const form = new FormData();
        form.append("draft_id", draftId);
        form.append("draft_version", String(selectedDraft.version));
        if (forcedRole) form.append("media_role", forcedRole);
        form.append("file", file);
        update(index, { status: "上传中" });
        await c.run(async () => {
          try {
            const asset = await uploadAsset(
              form,
              (percent) => update(index, { percent }),
              () => update(index, { percent: 100, status: "服务器校验中" }),
            );
            update(index, { percent: 100, status: "已关联" });
            return asset;
          } catch (error) {
            update(index, { status: "上传失败", error: getError(error) });
            throw error;
          }
        });
      }
    } finally {
      if (input.current) input.current.value = "";
      if (coverInput.current) coverInput.current.value = "";
      if (cover2Input.current) cover2Input.current.value = "";
      if (imageInput.current) imageInput.current.value = "";
      setUploading(false);
    }
  }

  async function pickLocalFiles(kind: "video" | "cover" | "cover2" | "image", multiple = false) {
    if (!selectedDraft || busy) return;
    setLocalBusy(true);
    await c.run(async () => {
      const ticket = await issueLocalAgentTicket();
      const picked = await callLocalAgent<{
        cancelled: boolean;
        items: Row[];
        errors: Row[];
        node_id: string;
      }>("/local/pick-file", { kind, multiple }, ticket);
      if (picked.cancelled || !(picked.items || []).length) {
        if ((picked.errors || []).length) {
          throw new Error(picked.errors[0].error || "所选文件校验失败");
        }
        return;
      }
      await post("/assets/register-local", {
        draft_id: selectedDraft.id,
        draft_version: selectedDraft.version,
        asset_type: kind,
        owner_node_id: picked.node_id || ticket.node_id,
        items: picked.items.map((it) => ({
          local_path: it.local_path,
          filename: it.filename,
          bytes: it.bytes,
          mtime_ns: it.mtime_ns,
          hash: it.quick_hash,
        })),
      });
      c.notify(`已零上传关联 ${picked.items.length} 个本机${kind === "video" ? "视频" : "图片"}文件`);
    });
    setLocalBusy(false);
  }

  async function inspectAndRegisterPasted() {
    if (!selectedDraft || busy) return;
    const paths = pastePaths
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!paths.length) return;
    setLocalBusy(true);
    await c.run(async () => {
      const ticket = await issueLocalAgentTicket();
      const inspected = await callLocalAgent<{
        items: Row[];
        errors: Row[];
        node_id: string;
      }>("/local/inspect-path", { paths, kind: pasteType }, ticket);
      if (!(inspected.items || []).length) {
        throw new Error(inspected.errors?.[0]?.error || "未找到可用的本机文件");
      }
      await post("/assets/register-local", {
        draft_id: selectedDraft.id,
        draft_version: selectedDraft.version,
        asset_type: pasteType,
        owner_node_id: inspected.node_id || ticket.node_id,
        items: inspected.items.map((it) => ({
          local_path: it.local_path,
          filename: it.filename,
          bytes: it.bytes,
          mtime_ns: it.mtime_ns,
          hash: it.quick_hash,
        })),
      });
      setPastePaths("");
    }, "已校验并零上传关联本机路径素材");
    setLocalBusy(false);
  }

  async function revealAsset(localPath: string) {
    await c.run(async () => {
      await callLocalAgent("/local/reveal", { path: localPath });
    }, "已在本机打开文件所在位置");
  }

  const draftPage = usePagination(filteredDrafts, `${filterMode}:${searchQuery}`);
  const assetPage = usePagination(assets);
  const expandableFilteredIds = useMemo(
    () =>
      filteredDrafts
        .filter(
          (p) =>
            (Array.isArray(p.children) ? p.children.length : 0) + (Array.isArray(p.jobs) ? p.jobs.length : 0) > 0,
        )
        .map((p) => p.id),
    [filteredDrafts],
  );
  const allFilteredExpanded =
    expandableFilteredIds.length > 0 && expandableFilteredIds.every((id) => expanded.includes(id));

  function toggleExpandAll() {
    if (allFilteredExpanded) {
      setExpanded((prev) => prev.filter((id) => !expandableFilteredIds.includes(id)));
    } else {
      setExpanded((prev) => Array.from(new Set([...prev, ...expandableFilteredIds])));
    }
  }
  const showMediaActions = c.me.role !== "member" || assetPage.items.some((a) => a.storage_mode === "local_path");

  const studioTabs: Array<{ id: StudioTab; label: string }> = useMemo(() => {
    if (!selectedDraft) return [];
    if (allowsVideoGeneration) {
      return [
        { id: "primary", label: "AI 视频与封面生成" },
        { id: "upload", label: "本地上传视频 / 封面" },
      ];
    }
    if (isWechatDerivative) {
      return [
        { id: "primary", label: "42-魔方排版（完全体）" },
        { id: "upload", label: "本地上传封面 / 配图" },
      ];
    }
    if (isTietuDraft) {
      return [
        { id: "primary", label: "宝玉图文工坊（完全体）" },
        { id: "upload", label: "本地上传图文配图" },
      ];
    }
    return [
      { id: "primary", label: "一键排版朋友圈卡片" },
      { id: "cover", label: "AI 配图生成" },
      { id: "upload", label: "本地上传配图 / 视频" },
    ];
  }, [selectedDraft, allowsVideoGeneration, isWechatDerivative, isTietuDraft]);

  const totalAttachedForSelected =
    selectedDraftVideos.length + selectedDraftCovers.length + selectedDraftImages.length;

  return (
    <>
      {approvedNotice && (
        <Notice>
          <span style={{ display: "inline-flex", alignItems: "center", flexWrap: "wrap", gap: "8px 12px" }}>
            <strong>
              稿件「{approvedNotice.title}」已批准通过，可在下方点击对应分类生成按钮制作短视频、公众号排版或图文卡片，或点击稿件标题衍生其他平台子稿。
            </strong>
            {approvedNotice.draftId && uploadOptions.some((item) => item.id === approvedNotice.draftId) && (
              <button
                type="button"
                className="text-button"
                style={{ fontWeight: 600 }}
                onClick={() => {
                  const id = approvedNotice.draftId!;
                  setApprovedNotice(null);
                  openUpload(id);
                }}
              >
                立即打开媒体生成
              </button>
            )}
            <button type="button" className="text-button" onClick={() => setApprovedNotice(null)}>
              我知道了
            </button>
          </span>
        </Notice>
      )}
      <LocalNodeDeployBanner ctx={c} scene="本机自有视频零上传、发布与推送草稿箱" />
      <Card
        title={
          approvedDerivativeCount > 0
            ? `已审批稿件 · ${totalApprovedCount}（${drafts.length} 组母稿 · ${approvedDerivativeCount} 篇衍生子稿）`
            : `已审批稿件 · ${drafts.length}`
        }
        subtitle={
          myNode?.status === "online"
            ? `本机执行端「${myNode.name}」在线（127.0.0.1:${myNode.local_port || 18899}），支持 AI 一键生成媒体与本机零上传直选`
            : "点击稿件标题可在顶部快捷继续生成多平台衍生稿；审核通过后点击分类生成按钮即可在弹窗内完成制作或上传"
        }
      >
        {loadError && (
          <p className="error-text" role="alert">
            稿件列表读取失败。{loadError}
          </p>
        )}
        {drafts.length > 0 && (
          <div className="pending-filter-bar">
            <div className="pending-filter-tabs" role="tablist" aria-label="已审批稿件筛选">
              <button
                type="button"
                role="tab"
                aria-selected={filterMode === "all"}
                className={`pending-filter-tab${filterMode === "all" ? " is-active" : ""}`}
                onClick={() => setFilterMode("all")}
              >
                全部 ({drafts.length} 组)
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={filterMode === "need_media"}
                className={`pending-filter-tab${filterMode === "need_media" ? " is-active" : ""}${totalNeedMediaCount > 0 ? " has-pending" : ""}`}
                onClick={() => setFilterMode("need_media")}
              >
                待制作媒体
                <span className={`pending-filter-count${totalNeedMediaCount > 0 ? " is-alert" : ""}`}>
                  {totalNeedMediaCount}
                </span>
              </button>
              {unfinishedGroupCount > 0 && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={filterMode === "unfinished"}
                  className={`pending-filter-tab${filterMode === "unfinished" ? " is-active" : ""}`}
                  onClick={() => setFilterMode("unfinished")}
                >
                  待审核 / 进行中 / 失败 ({unfinishedGroupCount})
                </button>
              )}
            </div>
            <div className="pending-filter-tools">
              <label className="pending-search-box">
                <Search size={14} aria-hidden="true" />
                <input
                  type="search"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder={isAdmin ? "搜索标题、文体或操作账号…" : "搜索母稿或衍生子稿标题、文体…"}
                  aria-label="搜索已审批稿件"
                />
              </label>
              {expandableFilteredIds.length > 0 && (
                <button type="button" className="text-button" onClick={toggleExpandAll}>
                  {allFilteredExpanded ? "收起全部" : "展开全部"}
                </button>
              )}
            </div>
          </div>
        )}
        {filteredDrafts.length ? (
          <div className="pending-table-wrap">
            <table className="pending-content-table">
              <thead>
                <tr>
                  <th>稿件标题</th>
                  {isAdmin && <th className="pending-col-operator">操作账号</th>}
                  <th className="pending-col-status">审批时间（北京时间） / 状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {draftPage.items.map((parent) => {
                  const parentChildren = Array.isArray(parent.children) ? parent.children : [];
                  const parentJobs = Array.isArray(parent.jobs) ? parent.jobs : [];
                  const totalSubCount = parentChildren.length + parentJobs.length;
                  const hasSubItems = totalSubCount > 0;
                  const open = hasSubItems && expanded.includes(parent.id);
                  const failedJobsCount = parentJobs.filter((j: Row) => j.status === "failed").length;
                  const runningJobsCount = parentJobs.filter((j: Row) => ["queued", "running"].includes(j.status)).length;
                  const pendingReviewCount = parentChildren.filter((ch: Row) => !isDraftApproved(ch)).length;
                  const approvedNeedMediaCount =
                    parentChildren.filter(
                      (ch: Row) =>
                        isDraftApproved(ch) &&
                        ch.needs_media === true &&
                        !mediaComplete(ch) &&
                        !ch.media_job?.active,
                    ).length +
                    (parent.publish_derivative &&
                      parent.needs_media === true &&
                      !mediaComplete(parent) &&
                      !parent.media_job?.active
                      ? 1
                      : 0);
                  const failedMediaCount =
                    parentChildren.filter((ch: Row) => ch.media_job?.status === "failed").length +
                    (parent.media_job?.status === "failed" ? 1 : 0);
                  const activeMediaCount =
                    parentChildren.filter(
                      (ch: Row) => Boolean(ch.media_job?.active) && ch.media_job?.status !== "failed",
                    ).length +
                    (Boolean(parent.media_job?.active) && parent.media_job?.status !== "failed" ? 1 : 0);
                  const totalFailedCount = failedJobsCount + failedMediaCount;
                  const hasFailed = totalFailedCount > 0;
                  const unfinishedCount =
                    failedJobsCount + runningJobsCount + pendingReviewCount + failedMediaCount + activeMediaCount;
                  const hasUnfinished = unfinishedCount > 0;
                  const unfinishedParts: string[] = [];
                  if (failedJobsCount > 0) unfinishedParts.push(`${failedJobsCount} 失败`);
                  if (failedMediaCount > 0) unfinishedParts.push(`${failedMediaCount} 媒体失败`);
                  if (runningJobsCount > 0) unfinishedParts.push(`${runningJobsCount} 生成中`);
                  if (pendingReviewCount > 0) unfinishedParts.push(`${pendingReviewCount} 待审核`);
                  if (activeMediaCount > 0) unfinishedParts.push(`${activeMediaCount} 媒体生成中`);
                  const unfinishedSummary = unfinishedParts.join(" · ");
                  const showLatestChildTime = Boolean(
                    parent.latest_child_approved_at &&
                      (!parent.approved_at || String(parent.latest_child_approved_at) > String(parent.approved_at)),
                  );
                  const showParentMediaActions = Boolean(parent.publish_derivative);
                  return (
                    <Fragment key={parent.id}>
                      <tr
                        className={
                          hasFailed
                            ? "pending-row-failed"
                            : approvedNeedMediaCount > 0
                              ? "pending-row-need-media"
                              : hasUnfinished
                                ? "pending-row-unfinished"
                                : undefined
                        }
                      >
                        <td>
                          <div className="pending-title">
                            {hasSubItems ? (
                              <button
                                className={`pending-expand has-children${hasFailed ? " has-failed" : ""}${open ? " is-open" : ""}`}
                                type="button"
                                title={`已处理，${open ? "点击收起" : "点击展开查看"} ${totalSubCount} 条衍生任务${approvedNeedMediaCount > 0 ? `（含 ${approvedNeedMediaCount} 篇已批准待制作媒体）` : ""}${hasFailed ? `（存在失败：${unfinishedSummary}）` : hasUnfinished ? `（提示：${unfinishedSummary}）` : ""}`}
                                aria-label={`${open ? "收起" : "已处理，展开"}${parent.title}的子项`}
                                aria-expanded={open}
                                onClick={() => toggle(parent.id)}
                              >
                                <ChevronRight size={15} strokeWidth={2.5} className="pending-expand-icon" />
                                <span className="pending-expand-label">
                                  {open ? "收起" : `已处理(${totalSubCount})`}
                                </span>
                                {hasFailed && (
                                  <span
                                    className="pending-expand-alert-dot"
                                    aria-label={`有 ${totalFailedCount} 项失败任务`}
                                  />
                                )}
                              </button>
                            ) : (
                              <button
                                className="pending-expand is-unprocessed"
                                type="button"
                                title="尚未生成多平台衍生文案，点击打开开始生成"
                                aria-label={`未处理，打开${parent.title}生成衍生文案`}
                                onClick={(event) => openPreview(parent.id, event.currentTarget)}
                              >
                                <span className="pending-expand-label">未处理</span>
                              </button>
                            )}
                            <FormatCategoryIcon skill={parent.skill} />
                            <button
                              className="text-button"
                              type="button"
                              aria-haspopup="dialog"
                              onClick={(event) => openPreview(parent.id, event.currentTarget)}
                            >
                              {parent.title}
                            </button>
                          </div>
                        </td>
                        {isAdmin && (() => {
                          const acc = accountDisplay(
                            parent.operator_name || parent.owner_name,
                            parent.operator_username || parent.owner_username,
                          );
                          const extras = collectExtraOperators(parent, acc.key);
                          return (
                            <td className="pending-col-operator">
                              <div className="pending-operator-cell">
                                <span className="pending-operator-primary">{acc.primary}</span>
                                {acc.secondary && <small className="pending-operator-sub">{acc.secondary}</small>}
                                {extras.length > 0 && (
                                  <small
                                    className="pending-operator-extra"
                                    title={`组内其他操作账号：${extras.join("、")}`}
                                  >
                                    另含：{extras.join("、")}
                                  </small>
                                )}
                              </div>
                            </td>
                          );
                        })()}
                        <td className="pending-col-status">
                          <div className="pending-time-status-cell">
                            {parent.approved_at ? (
                              <time dateTime={parent.approved_at}>
                                {approvalTime.format(new Date(parent.approved_at))}
                              </time>
                            ) : (
                              <span>未记录</span>
                            )}
                            {showLatestChildTime && (
                              <small className="pending-child-activity-time">
                                子稿新审：{approvalTime.format(new Date(parent.latest_child_approved_at))}
                              </small>
                            )}
                            {(approvedNeedMediaCount > 0 || hasUnfinished) && (
                              <div className="pending-status-pills">
                                {approvedNeedMediaCount > 0 && (
                                  <span
                                    className="pending-unfinished-pill is-need-media"
                                    title={`有 ${approvedNeedMediaCount} 篇已批准稿件待制作或上传媒体`}
                                  >
                                    <span className="pending-unfinished-dot" aria-hidden="true" />
                                    待制作媒体 {approvedNeedMediaCount} 篇
                                  </span>
                                )}
                                {hasUnfinished && (
                                  <span
                                    className={`pending-unfinished-pill ${hasFailed ? "is-failed" : "is-hint"}`}
                                    title={
                                      hasFailed
                                        ? `存在 ${totalFailedCount} 项失败任务：${unfinishedSummary}`
                                        : `提示：${unfinishedSummary}`
                                    }
                                  >
                                    <span className="pending-unfinished-dot" aria-hidden="true" />
                                    {hasFailed
                                      ? `未完成 ${unfinishedCount} 项${unfinishedSummary ? `（${unfinishedSummary}）` : ""}`
                                      : unfinishedSummary || `待处理 ${unfinishedCount} 项`}
                                  </span>
                                )}
                              </div>
                            )}
                          </div>
                        </td>
                        <td>
                          {showParentMediaActions && (
                            <div className="pending-row-actions">
                              {mediaActions(parent)}
                            </div>
                          )}
                        </td>
                      </tr>
                      {open &&
                        parentJobs.map((job: Row) => {
                          const activeJob = ["queued", "running"].includes(job.status);
                          const prog = jobDisplayProgress(job, nowMs);
                          return (
                            <tr className="pending-child" key={job.id}>
                              <td>
                                <div className="pending-child-title-row">
                                  <FormatCategoryIcon skill={job.skill} withLabel />
                                  <span>{formatName(job.skill)}</span>
                                </div>
                                {activeJob && <small className="muted">{prog.stage}</small>}
                                {job.error && <p className="error-text">{job.error}</p>}
                              </td>
                              {isAdmin && (() => {
                                const acc = accountDisplay(
                                  job.operator_name || parent.operator_name || parent.owner_name,
                                  job.operator_username || parent.operator_username || parent.owner_username,
                                );
                                return (
                                  <td className="pending-col-operator">
                                    <div className="pending-operator-cell">
                                      <span className="pending-operator-primary">{acc.primary}</span>
                                      {acc.secondary && <small className="pending-operator-sub">{acc.secondary}</small>}
                                    </div>
                                  </td>
                                );
                              })()}
                              <td className="pending-col-status">
                                {activeJob ? (
                                  <div className="job-progress-inline">
                                    <div className="job-progress-head">
                                      <Badge value={job.status} />
                                      <strong>{prog.percent}%</strong>
                                    </div>
                                    <progress
                                      max={100}
                                      value={prog.percent}
                                      aria-label={`${formatName(job.skill)} 生成进度`}
                                    />
                                  </div>
                                ) : (
                                  <Badge value={job.status} />
                                )}
                              </td>
                              <td>
                                {job.status === "failed" && !parent.read_only && (
                                  <div className="pending-media-action-wrap">
                                    <span className="pending-job-failed-pill" role="alert">
                                      <AlertTriangle size={12} strokeWidth={2.4} aria-hidden="true" />
                                      生成失败
                                    </span>
                                    <div className="pending-row-actions">
                                      <button
                                        className="text-button"
                                        type="button"
                                        disabled={retryingJobId === job.id}
                                        onClick={() => void retryFailedJob(parent, job)}
                                      >
                                        {retryingJobId === job.id ? "重试中…" : "重试生成"}
                                      </button>
                                      <button
                                        className="text-button"
                                        type="button"
                                        aria-haspopup="dialog"
                                        onClick={(event) => openPreview(parent.id, event.currentTarget)}
                                      >
                                        重新选择
                                      </button>
                                    </div>
                                  </div>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      {open &&
                        parentChildren.map((child: Row) => {
                          const childApproved = isDraftApproved(child);
                          const childNeedsMedia =
                            childApproved && child.needs_media === true && !mediaComplete(child);
                          const childMediaFailed = Boolean(child.media_job && child.media_job.status === "failed");
                          const justApproved = Boolean(approvedNotice?.draftId && approvedNotice.draftId === child.id);
                          return (
                            <tr
                              className={`pending-child${childMediaFailed ? " is-media-failed" : childNeedsMedia ? " is-need-media" : ""}${justApproved ? " is-just-approved" : ""}`}
                              key={child.id}
                            >
                              <td>
                                <div className="pending-child-title-row">
                                  <FormatCategoryIcon skill={child.skill} withLabel />
                                  <button
                                    className="text-button"
                                    type="button"
                                    aria-haspopup="dialog"
                                    onClick={(event) => openPreview(child.id, event.currentTarget)}
                                  >
                                    {publishDraftLabel(child)}
                                  </button>
                                </div>
                                {child.parent_version !== parent.version && <small>基于较早的原稿</small>}
                              </td>
                              {isAdmin && (() => {
                                const acc = accountDisplay(
                                  child.operator_name || child.owner_name || parent.operator_name || parent.owner_name,
                                  child.operator_username || child.owner_username || parent.operator_username || parent.owner_username,
                                );
                                const mediaOp = child.media_job
                                  ? accountDisplay(child.media_job.operator_name, child.media_job.operator_username)
                                  : null;
                                const showMediaOp = Boolean(mediaOp && mediaOp.key && mediaOp.key !== acc.key);
                                return (
                                  <td className="pending-col-operator">
                                    <div className="pending-operator-cell">
                                      <span className="pending-operator-primary">{acc.primary}</span>
                                      {acc.secondary && <small className="pending-operator-sub">{acc.secondary}</small>}
                                      {showMediaOp && mediaOp && (
                                        <small className="pending-operator-extra">
                                          媒体：{mediaOp.secondary ? `${mediaOp.primary}(${mediaOp.secondary})` : mediaOp.primary}
                                        </small>
                                      )}
                                    </div>
                                  </td>
                                );
                              })()}
                              <td className="pending-col-status">
                                <div className="pending-child-status-cell">
                                  <div className="pending-child-status-row">
                                    <Badge value={child.status} />
                                    {childMediaFailed ? (
                                      <span className="badge bad">媒体生成失败</span>
                                    ) : childNeedsMedia && !child.media_job?.active ? (
                                      <span className="pending-child-need-tag">待制作媒体</span>
                                    ) : null}
                                  </div>
                                  {childApproved && child.approved_at && (
                                    <small className="pending-child-approved-time">
                                      {approvalTime.format(new Date(child.approved_at))}
                                    </small>
                                  )}
                                </div>
                              </td>
                              <td>
                                <div className="pending-row-actions">
                                  {canApprove && !child.read_only && !childApproved && (
                                    <button
                                      className="text-button"
                                      type="button"
                                      aria-haspopup="dialog"
                                      onClick={(event) => openPreview(child.id, event.currentTarget)}
                                    >
                                      审核
                                    </button>
                                  )}
                                  {childApproved && mediaActions(child)}
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : loading ? (
          <CartoonLoading text="正在读取已审批稿件，请稍等…" />
        ) : drafts.length > 0 ? (
          <Empty
            title="当前筛选条件下暂无匹配稿件"
            body={
              searchQuery.trim()
                ? `未找到包含「${searchQuery.trim()}」的母稿或衍生子稿，可清空搜索词或切换筛选查看全部。`
                : "当前全部已审批稿件均已完成媒体制作，可切换「全部」查看历史记录。"
            }
          >
            <button
              type="button"
              onClick={() => {
                setFilterMode("all");
                setSearchQuery("");
              }}
            >
              查看全部已审批稿件
            </button>
          </Empty>
        ) : (
          <Empty title="暂无已审批稿件" body="审批通过的稿件会出现在这里。">
            {c.can("drafts") && <button onClick={() => c.go("drafts")}>前往审稿</button>}
          </Empty>
        )}
        <Pagination label="已审批稿件" state={draftPage} />
      </Card>

      {!loading && target && target === c.initialDraftId && !selectedDraft && c.can("drafts") && (
        <Notice>
          当前稿件尚未完成审核或不在可生成列表中。{" "}
          <button type="button" className="text-button" onClick={() => c.go("drafts", target)}>
            去审稿查看
          </button>
        </Notice>
      )}

      {selectedDraft && media && (
        <Modal
          className="modal-wide media-studio-modal"
          title={`${formatGenerateButtonLabel(selectedDraft.skill)} · ${selectedDraft.title || "未命名稿件"}`}
          onClose={closeUpload}
        >
          <div className="media-studio-shell">
            {(mediaComplete(selectedDraft) || canSendToPublish(selectedDraft)) && (
              <div className="media-studio-target-bar">
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", minWidth: 0 }}>
                  <FormatCategoryIcon skill={selectedDraft.skill} withLabel />
                  {mediaComplete(selectedDraft) && <Badge value="completed" />}
                </div>
                {canSendToPublish(selectedDraft) && (
                  <button
                    type="button"
                    className="primary"
                    disabled={busy}
                    onClick={() => c.go("ops-tasks/new", selectedDraft.id)}
                  >
                    发送到发布任务
                  </button>
                )}
              </div>
            )}

            {totalAttachedForSelected > 0 && (
              <div className="media-attached-hint" role="status" aria-label="当前已关联媒体">
                <span className="media-attached-hint-dot" aria-hidden="true" />
                <span>
                  当前已关联媒体：共 {totalAttachedForSelected} 项
                  {selectedDraftVideos.length > 0 ? ` · 视频 ${selectedDraftVideos.length}` : ""}
                  {selectedDraftCovers.length > 0 ? ` · 封面 ${selectedDraftCovers.length}` : ""}
                  {selectedDraftImages.length > 0 ? ` · 配图 ${selectedDraftImages.length}` : ""}
                </span>
              </div>
            )}

            {/* Single-level clean workflow switcher */}
            <div
              className={`media-subtabs${studioTabs.length === 3 ? " is-three" : ""}`}
              role="tablist"
              aria-label="媒体生成与上传方式"
            >
              {studioTabs.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  disabled={busy}
                  aria-selected={studioTab === t.id}
                  className={studioTab === t.id ? "is-active" : ""}
                  onClick={() => setStudioTab(t.id)}
                >
                  {t.label}
                </button>
              ))}
            </div>

            {/* Tab 1: Primary Skill Generation */}
            {studioTab === "primary" && (
              <div className="media-studio-pane">
                {allowsVideoGeneration ? (
                  <PixelMediaPanel
                    key={`${selectedDraft.id}:${selectedDraft.version}`}
                    draftId={selectedDraft.id}
                    version={selectedDraft.version}
                    draft={selectedDraft}
                    run={c.run}
                    onAttached={() => markGenerated(selectedDraft.id, selectedDraft.version)}
                    onOpenVoiceSettings={() => {
                      closeUpload();
                      if (c.me.role === "admin") {
                        c.go("settings");
                      } else {
                        try {
                          window.sessionStorage.setItem(PERSONAL_SETTINGS_TAB_KEY, "voice");
                        } catch {
                          /* ignore */
                        }
                        c.go("my-settings");
                      }
                    }}
                    onOpenChanjingSettings={() => {
                      closeUpload();
                      if (c.me.role === "admin") {
                        c.go("settings");
                      } else {
                        try {
                          window.sessionStorage.setItem(PERSONAL_SETTINGS_TAB_KEY, "chanjing");
                        } catch {
                          /* ignore */
                        }
                        c.go("my-settings");
                      }
                    }}
                  />
                ) : isWechatDerivative ? (
                  <MofangWechatPanel
                    key={`mf-${selectedDraft.id}:${selectedDraft.version}`}
                    draft={selectedDraft}
                    run={c.run}
                    onSaved={() => markLayoutSaved(selectedDraft.id, selectedDraft.version)}
                  />
                ) : isTietuDraft ? (
                  <BaoyuTietuPanel
                    key={`by-${selectedDraft.id}:${selectedDraft.version}`}
                    draft={selectedDraft}
                    run={c.run}
                    onAttached={() => {
                      void c.run(async () => {});
                    }}
                  />
                ) : (
                  <SocialCardPanel
                    key={`sc-${selectedDraft.id}:${selectedDraft.version}`}
                    draft={selectedDraft}
                    run={c.run}
                    variant="moments"
                    onAttached={() => {
                      void c.run(async () => {});
                    }}
                  />
                )}
              </div>
            )}

            {/* Tab 2: Dedicated Cover Generation (Moments only; WeChat & Tietu use dedicated full-body skills) */}
            {studioTab === "cover" && isMomentsDraft && (
              <div className="media-studio-pane" style={{ display: "grid", gap: 10 }}>
                <AiCoverPanel
                  key={`aicover-${selectedDraft.id}:${selectedDraft.version}`}
                  draft={selectedDraft}
                  mediaType="moments"
                  run={c.run}
                  onAttached={() => {
                    void c.run(async () => {});
                  }}
                />
              </div>
            )}

            {/* Tab 3: Unified Clean Local Upload (zero redundant stacked upload boxes) */}
            {studioTab === "upload" && (
              <div className="media-studio-pane" style={{ display: "grid", gap: 12 }}>
                {generationLocked(selectedDraft) && (
                  <Notice>当前稿件已关联 AI 生成视频；重新上传自有视频后，发布任务将优先采用新上传的媒体。</Notice>
                )}

                {isWechatDerivative ? (
                  <div className="wx-upload-hub">
                    <button
                      className="dropzone"
                      type="button"
                      disabled={busy}
                      onClick={() => coverInput.current?.click()}
                    >
                      <Upload size={22} />
                      <strong>选择公众号主封面</strong>
                      <span>推荐 2.35:1 横图（如 900×383），推送时自动兼顾 1:1 裁切</span>
                    </button>
                    <button
                      className="dropzone"
                      type="button"
                      disabled={busy}
                      onClick={() => input.current?.click()}
                    >
                      <Upload size={22} />
                      <strong>选择公众号正文配图</strong>
                      <span>PNG / JPG / WebP 可多选，上传至服务端托管（≤ 100 MB）</span>
                    </button>
                  </div>
                ) : (
                  <>
                    <div className="unified-upload-grid">
                      <button
                        className="dropzone"
                        type="button"
                        disabled={busy}
                        onClick={() => input.current?.click()}
                      >
                        <Upload size={24} />
                        <strong>{media.label}</strong>
                        <span>{media.hint}（服务端托管 ≤ 100 MB）</span>
                      </button>

                      <div className="local-zero-upload-box">
                        <LocalNodeDeployBanner ctx={c} scene="本机大文件零上传" compact />
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <HardDrive size={15} />
                          <strong>本机路径零上传（大视频/多图免上传）</strong>
                          <span className="badge good">不限大小</span>
                        </div>
                        <p className="muted" style={{ margin: "4px 0 8px", fontSize: 12.5 }}>
                          文件保留在本机硬盘，仅登记路径，发布时由本机执行端直读。
                        </p>
                        <div className="button-row" style={{ flexWrap: "wrap" }}>
                          {!isImageOnlyDerivative && (
                            <>
                              <button
                                type="button"
                                className="primary"
                                disabled={busy}
                                onClick={() => pickLocalFiles("video", false)}
                              >
                                <FolderOpen size={14} /> 选择本机视频
                              </button>
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => pickLocalFiles("cover", false)}
                              >
                                选择本机封面
                              </button>
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => pickLocalFiles("cover2", false)}
                              >
                                选择第二封面
                              </button>
                            </>
                          )}
                          <button
                            type="button"
                            className={isImageOnlyDerivative ? "primary" : ""}
                            disabled={busy}
                            onClick={() => pickLocalFiles("image", true)}
                          >
                            <FolderOpen size={14} /> 选择本机配图（最多35张）
                          </button>
                        </div>
                      </div>
                    </div>

                    {!isImageOnlyDerivative && (
                      <div className="secondary-upload-links">
                        <button type="button" className="text-button" disabled={busy} onClick={() => coverInput.current?.click()}>
                          单独上传主封面至服务端
                        </button>
                        <button type="button" className="text-button" disabled={busy} onClick={() => cover2Input.current?.click()}>
                          单独上传第二封面至服务端
                        </button>
                        <button type="button" className="text-button" disabled={busy} onClick={() => imageInput.current?.click()}>
                          单独上传图文/长图至服务端
                        </button>
                      </div>
                    )}

                    <details>
                      <summary>高级：手动粘贴本机文件绝对路径（每行一个）</summary>
                      <div style={{ display: "grid", gap: 8, marginTop: 8 }}>
                        <Field label="素材类型">
                          <select value={pasteType} disabled={busy} onChange={(e) => setPasteType(e.target.value as any)}>
                            {!isImageOnlyDerivative && <option value="video">视频 (video)</option>}
                            {!isImageOnlyDerivative && <option value="cover">封面 (cover)</option>}
                            {!isImageOnlyDerivative && <option value="cover2">第二封面 (cover2)</option>}
                            <option value="image">图文配图 (image)</option>
                          </select>
                        </Field>
                        <Field label="本机文件绝对路径">
                          <textarea
                            rows={2}
                            disabled={busy}
                            value={pastePaths}
                            onChange={(e) => setPastePaths(e.target.value)}
                            placeholder="/Users/yourname/Videos/demo.mp4"
                          />
                        </Field>
                        <div className="form-actions">
                          <button type="button" disabled={busy || !pastePaths.trim()} onClick={inspectAndRegisterPasted}>
                            校验路径并登记
                          </button>
                        </div>
                      </div>
                    </details>
                  </>
                )}

                {uploads.length > 0 && (
                  <ul className="asset-uploads" aria-label="本批文件上传进度">
                    {uploads.map((item, index) => (
                      <li key={index}>
                        <div>
                          <strong>{item.name}</strong>
                          <span>{item.percent}%</span>
                        </div>
                        <progress value={item.percent} max={100} aria-label={item.name + " 上传进度"} />
                        <small role="status">{item.status}</small>
                        {item.error && <p className="error-text">{item.error}</p>}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            <input
              hidden
              multiple
              ref={input}
              disabled={busy}
              type="file"
              accept={media.accept}
              onChange={(e) => upload(e.target.files)}
            />
            <input
              hidden
              ref={cover2Input}
              disabled={busy}
              type="file"
              accept=".png,.jpg,.jpeg,.webp"
              onChange={(e) => upload(e.target.files, "cover2")}
            />
            <input
              hidden
              multiple
              ref={imageInput}
              disabled={busy}
              type="file"
              accept=".png,.jpg,.jpeg,.webp"
              onChange={(e) => upload(e.target.files, "image")}
            />
            <input
              hidden
              type="file"
              ref={coverInput}
              accept=".png,.jpg,.jpeg,.webp"
              disabled={busy}
              onChange={(event) => upload(event.target.files, "cover")}
            />
          </div>
        </Modal>
      )}

      {c.me.role === "admin" && (
        <Card title="已关联媒体资产">
        {assets.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>文件 / 预览</th>
                  <th>类型</th>
                  <th>关联稿件</th>
                  <th>存储方式</th>
                  <th>大小</th>
                  {showMediaActions && <th>操作</th>}
                </tr>
              </thead>
              <tbody>
                {assetPage.items.map((a) => {
                  const isLocal = a.storage_mode === "local_path";
                  const isPreviewableImage = !isLocal && ["cover", "cover2", "image"].includes(String(a.type));
                  const previewUrl = isPreviewableImage ? `/api/assets/${encodeURIComponent(a.id)}/preview` : "";
                  return (
                    <tr key={a.id}>
                      <td>
                        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                          {isPreviewableImage && (
                            <img
                              src={previewUrl}
                              alt={a.filename}
                              loading="lazy"
                              title="点击放大查看图片"
                              style={{
                                width: 42,
                                height: 42,
                                borderRadius: 6,
                                objectFit: "cover",
                                border: "1px solid #e2e8f0",
                                cursor: "zoom-in",
                                flexShrink: 0,
                              }}
                              onClick={() =>
                                setZoomImg({
                                  src: previewUrl,
                                  alt: a.filename,
                                  subtitle: `${assetTypeLabel(a)} · ${formatSize(a.bytes)}`,
                                })
                              }
                            />
                          )}
                          <div style={{ minWidth: 0 }}>
                            <strong>{a.filename}</strong>
                            {isLocal && a.local_path && (
                              <small className="muted" style={{ display: "block", wordBreak: "break-all" }}>
                                {a.local_path}
                              </small>
                            )}
                          </div>
                        </div>
                      </td>
                      <td>
                        {assetTypeLabel(a)}
                        {["ai_generated", "wechat_ai", "cover_ai"].includes(a.source_type) && (
                          <small style={{ display: "block" }}>AI生成{a.ratio ? ` · ${a.ratio}` : ""}</small>
                        )}
                        {a.source_type === "social_card" && (
                          <small style={{ display: "block" }}>排版卡片{a.ratio ? ` · ${a.ratio}` : ""}</small>
                        )}
                        {a.source_type === "web_search" && <small style={{ display: "block" }}>联网配图</small>}
                      </td>
                      <td>{content.find((item) => item.id === a.draft_id)?.title || "稿件不可查看"}</td>
                      <td>
                        <span className={`badge ${isLocal ? "good" : ""}`}>
                          {isLocal ? "本机路径·零上传" : "服务端托管"}
                        </span>
                      </td>
                      <td>{formatSize(a.bytes)}</td>
                      {showMediaActions && (
                        <td>
                          <div className="button-row">
                            {isLocal && a.local_path && (
                              <button type="button" className="text-button" onClick={() => revealAsset(a.local_path)}>
                                打开文件位置
                              </button>
                            )}
                            {c.me.role !== "member" &&
                              (a.review_image ? (
                                <span className="muted">在稿件内管理</span>
                              ) : (
                                <DeleteRecordButton
                                  run={c.run}
                                  url={`/assets/${a.id}`}
                                  label="媒体"
                                  name={a.filename}
                                  textButton
                                />
                              ))}
                          </div>
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="还没有上传资产" body="审核通过后点击分类生成按钮即可制作或上传媒体。" />
        )}
        <Pagination label="媒体资产" state={assetPage} />
        </Card>
      )}

      {availablePreview && (
        <PendingContentDialog
          key={availablePreview.id}
          item={availablePreview}
          run={c.run}
          canMaterials={c.can("materials")}
          onJumpToMaterial={(page, materialId) => {
            setPreview("");
            c.go(page, materialId);
          }}
          onClose={closePreview}
          onTeleprompter={
            isShortVideo(availablePreview)
              ? () => {
                  setTele(availablePreview);
                  setPreview("");
                }
              : undefined
          }
          canReview={canApprove && !availablePreview.read_only && availablePreview.publish_derivative}
          onGenerated={() => {
            setExpanded((items) => (items.includes(preview) ? items : [...items, preview]));
            closePreview();
          }}
        />
      )}
      {tele && <Teleprompter draft={tele} run={c.run} onSaved={(updated) => setTele(updated)} onClose={() => setTele(null)} />}
      <ImageLightbox image={zoomImg} onClose={() => setZoomImg(null)} />
    </>
  );
}
