import { Pagination, usePagination } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { Fragment, useEffect, useMemo, useState, useRef } from "react";
import { ArrowDown, ArrowUp, ChevronRight, FolderOpen, HardDrive, Trash2, Upload, X } from "lucide-react";
import {
  api,
  callLocalAgent,
  issueLocalAgentTicket,
  patch,
  post,
  uploadAsset,
  type Row,
} from "../api";
import { Badge, Empty, Card, Field, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import LocalNodeDeployBanner from "../components/LocalNodeDeployBanner";
import { type Ctx, useRows } from "../context";
import Teleprompter from "./Teleprompter";
import PendingContentDialog from "./PendingContentDialog";
import PixelMediaPanel from "./PixelMediaPanel";
import { PERSONAL_SETTINGS_TAB_KEY } from "./PersonalSettingsPage";
import AiCoverPanel from "./AiCoverPanel";
import SocialCardPanel from "./SocialCardPanel";
import GuizangCardPanel from "./GuizangCardPanel";
import WechatLayoutPanel from "./WechatLayoutPanel";
import { formatName, publishDraftLabel } from "./publishDraftLabel";

const approvalTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "medium", timeStyle: "short",
});

function isShortVideo(draft: Row) {
  return ["original-video-writer", "viral-rewrite-writer"].includes(draft.skill);
}

function mediaChoices(draft: Row) {
  const video = { label: "选择视频与封面", hint: "视频 MP4 / MOV · 封面 PNG / JPG / WebP", accept: ".mp4,.mov,.png,.jpg,.jpeg,.webp" };
  if (!draft.publish_derivative || isShortVideo(draft)) return video;
  const photos = { label: "选择配图", hint: "图片 PNG / JPG / WebP，可多选", accept: ".png,.jpg,.jpeg,.webp" };
  if (draft.skill !== "moments-writer") return photos;
  return { ...video, label: "选择视频或配图", hint: "视频 MP4 / MOV · 图片 PNG / JPG / WebP，可多选" };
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
  const [confirmDeleteId, setConfirmDeleteId] = useState("");
  const [deletingAssetId, setDeletingAssetId] = useState("");
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const [mediaMode, setMediaMode] = useState<"upload" | "generate">("upload");
  const [mediaSubTab, setMediaSubTab] = useState<"card" | "guizang" | "layout" | "cover">("card");
  const [wechatTab, setWechatTab] = useState<"layout" | "media">("layout");
  const [wechatMediaMode, setWechatMediaMode] = useState<"upload" | "cover" | "guizang">("upload");
  const [myNode, setMyNode] = useState<Row | null>(null);
  const [pasteType, setPasteType] = useState<"video" | "cover" | "cover2" | "image">("video");
  const [pastePaths, setPastePaths] = useState("");
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [approvedNotice, setApprovedNotice] = useState<{ draftId?: string; title: string } | null>(null);
  const uploadPanel = useRef<HTMLDialogElement>(null);
  const uploadBody = useRef<HTMLDivElement>(null);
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
        retry = rows.some(parent => parent.jobs.some((job: Row) => ["queued", "running"].includes(job.status)));
      } catch (error) {
        if (controller.signal.aborted) return;
        setLoadError(getError(error));
        retry = true;
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          if (retry) timer = window.setTimeout(load, 2000);
        }
      }
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [c.version]);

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
  const content = drafts.flatMap(parent => [parent, ...parent.children]);
  const uploadOptions = content.filter(item => !item.read_only);
  const selectedDraft = uploadOptions.find(item => item.id === target);
  const availablePreview = content.find(item => item.id === preview);
  const canApprove = c.can("drafts") && c.me.role !== "member";
  const media = selectedDraft && mediaChoices(selectedDraft);
  const allowsGeneration = !!selectedDraft && isShortVideo(selectedDraft);
  const showGeneration = allowsGeneration && mediaMode === "generate";
  const isWechatDerivative = Boolean(selectedDraft && selectedDraft.skill === "gzh-writer");
  const isTietuDraft = Boolean(selectedDraft && selectedDraft.skill === "tietu-writer");
  const isImageOnlyDerivative = Boolean(selectedDraft?.publish_derivative && selectedDraft?.skill === "tietu-writer");
  const supportsSocialCard = Boolean(selectedDraft && ["tietu-writer", "moments-writer"].includes(selectedDraft.skill));
  const supportsMofangLayout = isWechatDerivative || isTietuDraft;

  useEffect(() => {
    if (!supportsMofangLayout && mediaSubTab === "layout") {
      setMediaSubTab("card");
    }
  }, [supportsMofangLayout, mediaSubTab]);
  const busy = uploading || localBusy;
  const uploadDraftId = selectedDraft?.id;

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
  const selectedDraftImageSig = [...selectedDraftImages, ...selectedDraftCovers].map((a) => a.id).join(",");

  useEffect(() => {
    if (uploadDraftId && !uploadPanel.current?.open) uploadPanel.current?.showModal();
  }, [uploadDraftId]);

  useEffect(() => {
    if (uploadBody.current) uploadBody.current.scrollTop = 0;
  }, [mediaMode, uploadDraftId]);

  function openPreview(draftId: string, trigger: HTMLButtonElement) {
    previewTrigger.current = trigger;
    setPreview(draftId);
  }

  function closePreview() {
    setPreview("");
    previewTrigger.current?.focus();
  }

  function openUpload(draftId: string) {
    setUploads([]);
    setPastePaths("");
    setConfirmDeleteId("");
    const d = uploadOptions.find(item => item.id === draftId);
    setMediaMode(generationLocked(d) ? "generate" : "upload");
    setMediaSubTab("card");
    setWechatTab("layout");
    setWechatMediaMode("upload");
    setPasteType(d?.publish_derivative && d?.skill === "tietu-writer" ? "image" : "video");
    setTarget(draftId);
    setPreview("");
  }

  function markGenerated(draftId: string, version: number) {
    function update(draft: Row) {
      return draft.id === draftId && draft.version === version && draft.media_status !== "generated"
        ? { ...draft, media_status: "generated" } : draft;
    }
    setGroups(previous => previous.map(parent => ({
      ...update(parent),
      children: parent.children.map(update),
    })));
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
    return <>
      {mediaComplete(draft) && <Badge value="completed" />}
      {draft.media_status === "generated_incomplete" && <span className="badge warn">媒体待补齐</span>}
      {!draft.read_only && <button className="text-button" type="button" aria-haspopup="dialog" disabled={busy}
        onClick={event => {
          previewTrigger.current = event.currentTarget;
          openUpload(draft.id);
        }}>{generationLocked(draft) ? "查看媒体" : mediaComplete(draft) ? "管理媒体" : "选择上传"}</button>}
      {canSendToPublish(draft) && <button className="text-button" type="button"
        disabled={busy} onClick={() => c.go("ops-tasks/new", draft.id)}>发送到发布任务</button>}
    </>;
  }

  function canSendToPublish(draft: Row) {
    return c.can("ops-tasks") && !draft.read_only && mediaComplete(draft) &&
      draft.approved_version === draft.version &&
      (draft.has_video || isShortVideo(draft) || ["gzh-writer", "tietu-writer", "moments-writer"].includes(draft.skill));
  }

  function closeUpload() {
    if (busy) return;
    uploadPanel.current?.close();
    setTarget("");
    previewTrigger.current?.focus();
  }

  function toggle(parentId: string) {
    setExpanded(items => items.includes(parentId) ? items.filter(id => id !== parentId) : [...items, parentId]);
  }

  async function upload(files: FileList | null, forcedRole?: "cover" | "cover2" | "image") {
    if (!selectedDraft || !files?.length || busy) return;
    const batch = Array.from(files);
    const draftId = selectedDraft.id;
    setUploading(true);
    setUploads(batch.map(({ name }) => ({ name, percent: 0, status: "等待上传" })));
    function update(index: number, patchVal: Partial<UploadItem>) {
      setUploads((items) => items.map((item, i) => i === index ? { ...item, ...patchVal } : item));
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

  async function moveImage(index: number, delta: number) {
    if (!selectedDraft) return;
    const targetIdx = index + delta;
    if (targetIdx < 0 || targetIdx >= selectedDraftImages.length) return;
    const nextOrder = [...selectedDraftImages];
    const [moved] = nextOrder.splice(index, 1);
    nextOrder.splice(targetIdx, 0, moved);
    await c.run(async () => {
      await patch("/assets/reorder", {
        draft_id: selectedDraft.id,
        asset_ids: nextOrder.map((a) => a.id),
      });
    }, "图文顺序已更新");
  }

  async function deleteDraftImage(img: Row) {
    setDeletingAssetId(img.id);
    try {
      const removed = await c.run(async () => {
        return await api(`/assets/${img.id}`, { method: "DELETE" });
      }, "配图已删除");
      if (removed) setConfirmDeleteId("");
    } finally {
      setDeletingAssetId("");
    }
  }

  const draftPage = usePagination(drafts);
  const assetPage = usePagination(assets);
  const showMediaActions = c.me.role !== "member" || assetPage.items.some((a) => a.storage_mode === "local_path");

  return (
    <>
      {approvedNotice && (
        <Notice>
          <span style={{ display: "inline-flex", alignItems: "center", flexWrap: "wrap", gap: "8px 12px" }}>
            <strong>稿件「{approvedNotice.title}」已批准通过，请到待发布任务中进行下一步操作（上传/生成视频或图文媒体、安排发布任务）。</strong>
            {approvedNotice.draftId && uploadOptions.some(item => item.id === approvedNotice.draftId) && (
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
                立即上传 / 生成媒体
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
        title={`已审批稿件 · ${drafts.length}`}
        subtitle={
          myNode?.status === "online"
            ? `本机执行端「${myNode.name}」在线（127.0.0.1:${myNode.local_port || 18899}），自主上传支持大视频与图文/长图本机零上传直选`
            : "自主上传支持本机路径零上传（需启动本机执行端）或服务端托管上传（≤100 MB）；根据文案生成模式存储在服务端"
        }
      >
        {loadError && <p className="error-text" role="alert">稿件列表读取失败。{loadError}</p>}
        {drafts.length ? (
          <div className="pending-table-wrap"><table className="pending-content-table">
            <thead><tr><th>稿件标题</th><th>审批时间（北京时间） / 状态</th><th>操作</th></tr></thead>
            <tbody>
              {draftPage.items.map(parent => {
                const hasChildren = parent.children.length > 0;
                const open = hasChildren && expanded.includes(parent.id);
                return <Fragment key={parent.id}>
                  <tr>
                    <td>
                      <div className="pending-title">
                        <button
                          className={`pending-expand${hasChildren ? " has-children" : ""}${open ? " is-open" : ""}`}
                          type="button"
                          disabled={!hasChildren}
                          title={hasChildren ? (open ? `点击收起 ${parent.children.length} 条衍生子稿` : `点击展开查看 ${parent.children.length} 条衍生子稿`) : "暂无衍生子稿"}
                          aria-label={`${open ? "收起" : "展开"}${parent.title}的子项`}
                          aria-expanded={open}
                          onClick={() => toggle(parent.id)}
                        >
                          <ChevronRight size={15} strokeWidth={2.5} className="pending-expand-icon" />
                          {hasChildren && (
                            <span className="pending-expand-label">
                              {open ? "收起" : `展开(${parent.children.length})`}
                            </span>
                          )}
                        </button>
                        <button className="text-button" type="button" aria-haspopup="dialog" onClick={event => openPreview(parent.id, event.currentTarget)}>{parent.title}</button>
                      </div>
                    </td>
                    <td>{parent.approved_at ? <time dateTime={parent.approved_at}>{approvalTime.format(new Date(parent.approved_at))}</time> : "未记录"}</td>
                    <td>{parent.media_status && <div className="pending-row-actions">{mediaActions(parent)}</div>}</td>
                  </tr>
                  {(!hasChildren || open) && parent.jobs.map((job: Row) => {
                    const activeJob = ["queued", "running"].includes(job.status);
                    const prog = jobDisplayProgress(job, nowMs);
                    return (
                    <tr className="pending-child" key={job.id}>
                      <td>
                        <div>{formatName(job.skill)}</div>
                        {activeJob && <small className="muted">{prog.stage}</small>}
                        {job.error && <p className="error-text">{job.error}</p>}
                      </td>
                      <td>
                        {activeJob ? (
                          <div className="job-progress-inline">
                            <div className="job-progress-head">
                              <Badge value={job.status} />
                              <strong>{prog.percent}%</strong>
                            </div>
                            <progress max={100} value={prog.percent} aria-label={`${formatName(job.skill)} 生成进度`} />
                          </div>
                        ) : <Badge value={job.status} />}
                      </td>
                      <td>{job.status === "failed" && !parent.read_only && <button className="text-button" type="button" aria-haspopup="dialog"
                          onClick={event => openPreview(parent.id, event.currentTarget)}>重新选择</button>}
                      </td>
                    </tr>
                    );
                  })}
                  {open && parent.children.map((child: Row) => (
                    <tr className="pending-child" key={child.id}>
                      <td>
                        <button className="text-button" type="button" aria-haspopup="dialog" onClick={event => openPreview(child.id, event.currentTarget)}>{publishDraftLabel(child)}</button>
                        {child.parent_version !== parent.version && <small>基于较早的原稿</small>}
                      </td>
                      <td><Badge value={child.status} /></td>
                      <td><div className="pending-row-actions">
                        {canApprove && !child.read_only && child.approved_version !== child.version &&
                          <button className="text-button" type="button" aria-haspopup="dialog"
                            onClick={event => openPreview(child.id, event.currentTarget)}>审核</button>}
                        {mediaActions(child)}
                      </div></td>
                    </tr>
                  ))}
                </Fragment>;
              })}
            </tbody>
          </table></div>
        ) : loading ? <CartoonLoading text="正在读取已审批稿件，请稍等…" /> : (
          <Empty title="暂无已审批稿件" body="审批通过的稿件会出现在这里。">
            {c.can("drafts") && <button onClick={() => c.go("drafts")}>前往审稿</button>}
          </Empty>
        )}
        <Pagination label="已审批稿件" state={draftPage} />
      </Card>
      {!loading && target && target === c.initialDraftId && !selectedDraft && c.can("drafts") && (
        <Notice>当前记录不在可上传列表中。 <button type="button" className="text-button"
          onClick={() => c.go("drafts", target)}>去审稿查看</button></Notice>
      )}
      {selectedDraft && media && (
        <dialog className="modal media-upload-drawer" ref={uploadPanel} aria-labelledby="media-upload-title"
          onCancel={event => { event.preventDefault(); closeUpload(); }}>
          <div className="card-head modal-header">
            <h2 id="media-upload-title">媒体上传</h2>
            <button className="icon-button" type="button" aria-label="关闭" disabled={busy} onClick={closeUpload}>
              <X size={20} />
            </button>
          </div>
          {allowsGeneration && <fieldset className="field media-mode media-source-picker" disabled={busy}>
            <legend>视频与封面来源</legend>
            <div className="media-mode-options">
              <label><input type="radio" name="media-mode" checked={!showGeneration}
                onChange={() => setMediaMode("upload")} />自主上传</label>
              <label><input type="radio" name="media-mode" checked={showGeneration}
                onChange={() => setMediaMode("generate")} />根据文案生成</label>
            </div>
          </fieldset>}
          <div className="modal-body" ref={uploadBody}>
            <div className="media-upload-target">
              <span>关联稿件</span>
              <strong>{selectedDraft.title}</strong>
              {selectedDraft.publish_derivative && <small>{formatName(selectedDraft.skill)}</small>}
            </div>
            {showGeneration ? <PixelMediaPanel key={selectedDraft.id + ":" + selectedDraft.version}
              draftId={selectedDraft.id} version={selectedDraft.version} draft={selectedDraft} run={c.run}
              onAttached={() => markGenerated(selectedDraft.id, selectedDraft.version)}
              onOpenVoiceSettings={() => {
                closeUpload();
                if (c.me.role === "admin") {
                  c.go("settings");
                } else {
                  try { window.sessionStorage.setItem(PERSONAL_SETTINGS_TAB_KEY, "voice"); } catch { /* ignore */ }
                  c.go("my-settings");
                }
              }} /> : <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr)", gap: 10, minWidth: 0 }}>
              {isWechatDerivative && (
                <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr)", gap: 10, minWidth: 0 }}>
                  <div className="media-subtabs is-two" role="tablist" aria-label="公众号配图与排版方式">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={wechatTab === "layout"}
                      className={wechatTab === "layout" ? "is-active" : ""}
                      onClick={() => setWechatTab("layout")}
                    >
                      文章排版
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={wechatTab === "media"}
                      className={wechatTab === "media" ? "is-active" : ""}
                      onClick={() => setWechatTab("media")}
                    >
                      封面与配图
                      {selectedDraftCovers.length + selectedDraftImages.length > 0
                        ? `（${selectedDraftCovers.length + selectedDraftImages.length}）`
                        : ""}
                    </button>
                  </div>
                  {wechatTab === "layout" ? (
                    <WechatLayoutPanel
                      key={`mf-${selectedDraft.id}:${selectedDraft.version}`}
                      draft={selectedDraft}
                      imageSig={selectedDraftImageSig}
                      run={c.run}
                      onSaved={() => markLayoutSaved(selectedDraft.id, selectedDraft.version)}
                      onOpenMediaTab={() => setWechatTab("media")}
                    />
                  ) : (
                    <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr)", gap: 10, minWidth: 0 }}>
                      <div className="wx-media-modes" role="tablist" aria-label="封面与配图来源">
                        <button
                          type="button"
                          role="tab"
                          aria-selected={wechatMediaMode === "upload"}
                          className={wechatMediaMode === "upload" ? "is-active" : ""}
                          onClick={() => setWechatMediaMode("upload")}
                        >
                          本地上传
                        </button>
                        <button
                          type="button"
                          role="tab"
                          aria-selected={wechatMediaMode === "cover"}
                          className={wechatMediaMode === "cover" ? "is-active" : ""}
                          onClick={() => setWechatMediaMode("cover")}
                        >
                          按文案生成封面
                        </button>
                        <button
                          type="button"
                          role="tab"
                          aria-selected={wechatMediaMode === "guizang"}
                          className={wechatMediaMode === "guizang" ? "is-active" : ""}
                          onClick={() => setWechatMediaMode("guizang")}
                        >
                          归藏信息图 / 图库
                        </button>
                      </div>
                      {wechatMediaMode === "upload" ? (
                        <div className="wx-upload-hub">
                          <button
                            className="dropzone"
                            type="button"
                            disabled={busy}
                            onClick={() => coverInput.current?.click()}
                          >
                            <Upload size={22} />
                            <strong>选择公众号封面</strong>
                            <span>推荐 2.35:1 横图（如 900×383），推送时自动兼顾 1:1 裁切</span>
                          </button>
                          <button
                            className="dropzone"
                            type="button"
                            disabled={busy}
                            onClick={() => input.current?.click()}
                          >
                            <Upload size={22} />
                            <strong>选择正文配图</strong>
                            <span>PNG / JPG / WebP 可多选，上传至服务端托管（≤ 100 MB）</span>
                          </button>
                        </div>
                      ) : wechatMediaMode === "cover" ? (
                        <AiCoverPanel
                          key={`aicover-wx-${selectedDraft.id}:${selectedDraft.version}`}
                          draft={selectedDraft}
                          mediaType="wechat"
                          run={c.run}
                          onAttached={() => { void c.run(async () => {}); }}
                        />
                      ) : (
                        <GuizangCardPanel
                          key={`gz-wx-${selectedDraft.id}:${selectedDraft.version}`}
                          draft={selectedDraft}
                          run={c.run}
                          mediaType="wechat"
                          onAttached={() => { void c.run(async () => {}); }}
                        />
                      )}
                    </div>
                  )}
                </div>
              )}
              {supportsSocialCard && (
                <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr)", gap: 8, minWidth: 0 }}>
                  <div className={`media-subtabs ${isTietuDraft ? "" : "is-three"}`} role="tablist" aria-label="图文卡片与排版方式">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={mediaSubTab === "card"}
                      className={mediaSubTab === "card" ? "is-active" : ""}
                      onClick={() => setMediaSubTab("card")}
                    >
                      文案一键排版卡片
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={mediaSubTab === "guizang"}
                      className={mediaSubTab === "guizang" ? "is-active" : ""}
                      onClick={() => setMediaSubTab("guizang")}
                    >
                      归藏卡片 Skill
                    </button>
                    {isTietuDraft && (
                      <button
                        type="button"
                        role="tab"
                        aria-selected={mediaSubTab === "layout"}
                        className={mediaSubTab === "layout" ? "is-active" : ""}
                        onClick={() => setMediaSubTab("layout")}
                      >
                        文章排版
                      </button>
                    )}
                    <button
                      type="button"
                      role="tab"
                      aria-selected={mediaSubTab === "cover"}
                      className={mediaSubTab === "cover" ? "is-active" : ""}
                      onClick={() => setMediaSubTab("cover")}
                    >
                      按文案生成封面
                    </button>
                  </div>
                  {mediaSubTab === "layout" && isTietuDraft ? (
                    <WechatLayoutPanel
                      key={`mf-tt-${selectedDraft.id}:${selectedDraft.version}`}
                      draft={selectedDraft}
                      imageSig={selectedDraftImageSig}
                      run={c.run}
                      onSaved={() => markLayoutSaved(selectedDraft.id, selectedDraft.version)}
                    />
                  ) : mediaSubTab === "guizang" ? (
                    <GuizangCardPanel
                      key={`gz-sm-${selectedDraft.id}:${selectedDraft.version}`}
                      draft={selectedDraft}
                      run={c.run}
                      mediaType={selectedDraft.skill === "moments-writer" ? "moments" : "tietu"}
                      onAttached={() => { void c.run(async () => {}); }}
                    />
                  ) : mediaSubTab === "cover" ? (
                    <AiCoverPanel
                      key={`aicover-sm-${selectedDraft.id}:${selectedDraft.version}`}
                      draft={selectedDraft}
                      mediaType={selectedDraft.skill === "moments-writer" ? "moments" : "tietu"}
                      run={c.run}
                      onAttached={() => { void c.run(async () => {}); }}
                    />
                  ) : (
                    <SocialCardPanel
                      key={`sc-sm-${selectedDraft.id}:${selectedDraft.version}`}
                      draft={selectedDraft}
                      run={c.run}
                      variant={selectedDraft.skill === "moments-writer" ? "moments" : "tietu"}
                      onAttached={() => { void c.run(async () => {}); }}
                    />
                  )}
                </div>
              )}
              {generationLocked(selectedDraft) && <p className="muted">上传视频后，发布任务将选用自主上传的媒体。</p>}
              {!isWechatDerivative && (
                <div style={{ padding: "12px", borderRadius: 10, border: "1px solid #cbd5e1", background: "#f8fafc" }}>
                  <LocalNodeDeployBanner ctx={c} scene="本机自有视频零上传" compact />
                  <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 6 }}>
                    <HardDrive size={15} />
                    <strong>自主上传（本机路径 · 零上传）</strong>
                    <span className="badge good">推荐 · 不限大小</span>
                  </div>
                  <p className="muted" style={{ marginBottom: 8, fontSize: 13 }}>
                    视频与图文直接保留在本机硬盘，仅向服务端登记绝对路径，发布时由本机发布端零拷贝直读。
                  </p>
                  <div className={`local-upload-actions${isImageOnlyDerivative ? " is-single" : ""}`}>
                    {!isImageOnlyDerivative && (
                      <button type="button" className="primary local-upload-full" disabled={busy} onClick={() => pickLocalFiles("video", false)}>
                        <FolderOpen size={14} />
                        选择本机视频
                      </button>
                    )}
                    {!isImageOnlyDerivative && (
                      <>
                        <button type="button" disabled={busy} onClick={() => pickLocalFiles("cover", false)}>
                          选择本机封面
                        </button>
                        <button type="button" disabled={busy} onClick={() => pickLocalFiles("cover2", false)}>
                          选择本机第二封面
                        </button>
                      </>
                    )}
                    <button type="button" className={`${isImageOnlyDerivative ? "primary " : ""}local-upload-full`} disabled={busy} onClick={() => pickLocalFiles("image", true)}>
                      <FolderOpen size={14} />
                      选择本机图文/长图（最多35张）
                    </button>
                  </div>
                </div>
              )}
              {!isWechatDerivative && !supportsSocialCard && (
                <>
                  <AiCoverPanel
                    key={`aicover-${selectedDraft.id}:${selectedDraft.version}`}
                    draft={selectedDraft}
                    run={c.run}
                    onAttached={() => { void c.run(async () => {}); }}
                  />
                  <details className="gz-ondemand-details">
                    <summary>按需展开：归藏卡片 Skill（生成 3:4 / 4:3 封面卡 · 选用知识库存储图库）</summary>
                    <div style={{ marginTop: 10 }}>
                      <GuizangCardPanel
                        key={`gz-vid-${selectedDraft.id}:${selectedDraft.version}`}
                        draft={selectedDraft}
                        run={c.run}
                        mediaType="video"
                        onAttached={() => { void c.run(async () => {}); }}
                      />
                    </div>
                  </details>
                </>
              )}

              {!isWechatDerivative && (
                <button className="dropzone" type="button" disabled={busy} onClick={() => input.current?.click()}>
                  <Upload size={28} />
                  <strong>{media.label}</strong>
                  <span>{media.hint} · 上传至服务端托管，单文件 ≤ 100 MB</span>
                </button>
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
              {!isWechatDerivative && !isImageOnlyDerivative && (
                <div className="secondary-upload-links">
                  <button type="button" className="text-button" disabled={busy} onClick={() => cover2Input.current?.click()}>
                    上传第二封面至服务端（cover2）
                  </button>
                  <button type="button" className="text-button" disabled={busy} onClick={() => imageInput.current?.click()}>
                    上传图文/长图至服务端
                  </button>
                </div>
              )}
              <input hidden ref={cover2Input} disabled={busy} type="file" accept=".png,.jpg,.jpeg,.webp"
                onChange={(e) => upload(e.target.files, "cover2")} />
              <input hidden multiple ref={imageInput} disabled={busy} type="file" accept=".png,.jpg,.jpeg,.webp"
                onChange={(e) => upload(e.target.files, "image")} />
              <input hidden type="file" ref={coverInput} accept=".png,.jpg,.jpeg,.webp" disabled={busy}
                onChange={event => upload(event.target.files, "cover")} />

              {(!isWechatDerivative || wechatTab === "media") && selectedDraftCovers.length > 0 && (
                <div className="schema-preview">
                  <strong>当前已关联封面（{selectedDraftCovers.length}）</strong>
                  <ol style={{ margin: "8px 0 0 18px", padding: 0, display: "grid", gap: 6 }}>
                    {selectedDraftCovers.map((cov) => (
                      <li key={cov.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                        <span style={{ minWidth: 0, overflowWrap: "anywhere" }}>
                          {cov.filename}{" "}
                          <small className="muted">
                            ({cov.type === "cover2" ? "第二封面" : "封面"} · {cov.storage_mode === "local_path" ? "本机路径" : "服务端"} · {formatSize(cov.bytes)})
                          </small>
                        </span>
                        {c.me.role !== "member" && (
                          <span className="button-row" style={{ flexShrink: 0 }}>
                            {confirmDeleteId === cov.id ? (
                              <>
                                <button
                                  type="button"
                                  className="text-button danger"
                                  disabled={busy || deletingAssetId === cov.id}
                                  onClick={() => void deleteDraftImage(cov)}
                                >
                                  {deletingAssetId === cov.id ? "删除中…" : "确认删除"}
                                </button>
                                <button
                                  type="button"
                                  className="text-button"
                                  disabled={deletingAssetId === cov.id}
                                  onClick={() => setConfirmDeleteId("")}
                                >
                                  取消
                                </button>
                              </>
                            ) : (
                              <button
                                type="button"
                                className="text-button danger"
                                disabled={busy || Boolean(deletingAssetId)}
                                onClick={() => setConfirmDeleteId(cov.id)}
                                aria-label={`删除封面 ${cov.filename}`}
                                title="删除封面"
                              >
                                <Trash2 size={13} />
                                删除
                              </button>
                            )}
                          </span>
                        )}
                      </li>
                    ))}
                  </ol>
                </div>
              )}

              {(!isWechatDerivative || wechatTab === "media") && selectedDraftImages.length > 0 && (
                <div className="schema-preview">
                  <strong>当前稿件图文顺序（{selectedDraftImages.length}/35）</strong>
                  <ol style={{ margin: "8px 0 0 18px", padding: 0, display: "grid", gap: 6 }}>
                    {selectedDraftImages.map((img, idx) => (
                      <li key={img.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                        <span style={{ minWidth: 0, overflowWrap: "anywhere" }}>
                          {idx + 1}. {img.filename}{" "}
                          <small className="muted">
                            ({img.storage_mode === "local_path" ? "本机路径" : "服务端"} · {formatSize(img.bytes)})
                          </small>
                        </span>
                        <span className="button-row" style={{ flexShrink: 0 }}>
                          <button type="button" className="text-button" disabled={idx === 0 || busy || Boolean(deletingAssetId)} onClick={() => moveImage(idx, -1)} aria-label="上移图片" title="上移">
                            <ArrowUp size={13} />
                          </button>
                          <button type="button" className="text-button" disabled={idx === selectedDraftImages.length - 1 || busy || Boolean(deletingAssetId)} onClick={() => moveImage(idx, 1)} aria-label="下移图片" title="下移">
                            <ArrowDown size={13} />
                          </button>
                          {c.me.role !== "member" && (
                            img.review_image ? (
                              <small className="muted">审稿内管理</small>
                            ) : confirmDeleteId === img.id ? (
                              <>
                                <button
                                  type="button"
                                  className="text-button danger"
                                  disabled={busy || deletingAssetId === img.id}
                                  onClick={() => void deleteDraftImage(img)}
                                >
                                  {deletingAssetId === img.id ? "删除中…" : "确认删除"}
                                </button>
                                <button
                                  type="button"
                                  className="text-button"
                                  disabled={deletingAssetId === img.id}
                                  onClick={() => setConfirmDeleteId("")}
                                >
                                  取消
                                </button>
                              </>
                            ) : (
                              <button
                                type="button"
                                className="text-button danger"
                                disabled={busy || Boolean(deletingAssetId)}
                                onClick={() => setConfirmDeleteId(img.id)}
                                aria-label={`删除配图 ${img.filename}`}
                                title="删除配图"
                              >
                                <Trash2 size={13} />
                                删除
                              </button>
                            )
                          )}
                        </span>
                      </li>
                    ))}
                  </ol>
                </div>
              )}

              {!isWechatDerivative && (
                <details>
                  <summary>兜底方式：手动粘贴本机绝对路径（每行一个路径）</summary>
                  <div style={{ display: "grid", gap: 8, marginTop: 8 }}>
                    <Field label="素材类型">
                      <select value={pasteType} disabled={busy} onChange={(e) => setPasteType(e.target.value as any)}>
                        {!isImageOnlyDerivative && <option value="video">视频 (video)</option>}
                        {!isImageOnlyDerivative && <option value="cover">封面 (cover)</option>}
                        {!isImageOnlyDerivative && <option value="cover2">第二封面 (cover2)</option>}
                        <option value="image">图文图片 (image)</option>
                      </select>
                    </Field>
                    <Field label="本机文件绝对路径">
                      <textarea rows={3} disabled={busy} value={pastePaths} onChange={(e) => setPastePaths(e.target.value)}
                        placeholder="/Users/yourname/Videos/demo.mp4" />
                    </Field>
                    <div className="form-actions">
                      <button type="button" disabled={busy || !pastePaths.trim()} onClick={inspectAndRegisterPasted}>
                        校验本机路径并零上传登记
                      </button>
                    </div>
                  </div>
                </details>
              )}

              {uploads.length > 0 && <ul className="asset-uploads" aria-label="本批文件上传进度">
                {uploads.map((item, index) => (
                  <li key={index}>
                    <div><strong>{item.name}</strong><span>{item.percent}%</span></div>
                    <progress value={item.percent} max={100} aria-label={item.name + " 上传进度"} />
                    <small role="status">{item.status}</small>
                    {item.error && <p className="error-text">{item.error}</p>}
                  </li>
                ))}
              </ul>}
            </div>}
          </div>
          {((selectedDraft.publish_derivative && selectedDraft.approved_version !== selectedDraft.version) || canSendToPublish(selectedDraft)) && (
            <div className="drawer-footer">
              {selectedDraft.publish_derivative && selectedDraft.approved_version !== selectedDraft.version &&
                <Notice>子稿审核通过后即可安排发布。</Notice>}
              {canSendToPublish(selectedDraft) && <button type="button" className="primary"
                disabled={busy} onClick={() => c.go("ops-tasks/new", selectedDraft.id)}>发送到发布任务</button>}
            </div>
          )}
        </dialog>
      )}
      <Card title="已关联媒体资产">
        {assets.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>文件 / 路径</th>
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
                  return (
                    <tr key={a.id}>
                      <td>
                        <strong>{a.filename}</strong>
                        {isLocal && a.local_path && (
                          <small className="muted" style={{ display: "block", wordBreak: "break-all" }}>
                            {a.local_path}
                          </small>
                        )}
                      </td>
                      <td>
                        {assetTypeLabel(a)}
                        {["ai_generated", "wechat_ai", "cover_ai"].includes(a.source_type) && <small style={{ display: "block" }}>AI生成{a.ratio ? ` · ${a.ratio}` : ""}</small>}
                        {a.source_type === "social_card" && <small style={{ display: "block" }}>排版卡片{a.ratio ? ` · ${a.ratio}` : ""}</small>}
                        {a.source_type === "web_search" && <small style={{ display: "block" }}>联网配图</small>}
                      </td>
                      <td>
                        {content.find(item => item.id === a.draft_id)?.title || "稿件不可查看"}
                      </td>
                      <td>
                        <span className={`badge ${isLocal ? "good" : ""}`}>
                          {isLocal ? "本机路径·零上传" : "服务端托管"}
                        </span>
                      </td>
                      <td>{formatSize(a.bytes)}</td>
                      {showMediaActions && <td>
                        <div className="button-row">
                          {isLocal && a.local_path && (
                            <button type="button" className="text-button" onClick={() => revealAsset(a.local_path)}>
                              打开文件位置
                            </button>
                          )}
                          {c.me.role !== "member" && (a.review_image ? <span className="muted">在稿件内管理</span> :
                            <DeleteRecordButton run={c.run} url={`/assets/${a.id}`} label="媒体" name={a.filename} textButton />)}
                        </div>
                      </td>}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="还没有上传资产" body="上传前先确认目标稿件。" />
        )}
        <Pagination label="媒体资产" state={assetPage} />
      </Card>
      {availablePreview && <PendingContentDialog key={availablePreview.id} item={availablePreview} run={c.run}
        onClose={closePreview}
        onUpload={availablePreview.publish_derivative && uploadOptions.includes(availablePreview) && !availablePreview.media_status && !busy
          ? () => openUpload(availablePreview.id) : undefined}
        onTeleprompter={availablePreview.publish_derivative && availablePreview.skill === "original-video-writer" ? () => {
          setTele(availablePreview);
          setPreview("");
        } : undefined}
        canReview={canApprove && !availablePreview.read_only && availablePreview.publish_derivative}
        onGenerated={() => {
          setExpanded(items => items.includes(preview) ? items : [...items, preview]);
          closePreview();
        }} />}
      {tele && <Teleprompter draft={tele} run={c.run} onSaved={(updated) => setTele(updated)} onClose={() => setTele(null)} />}
    </>
  );
}
