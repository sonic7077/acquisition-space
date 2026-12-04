import { Pagination, usePagination } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { Fragment, useEffect, useState, useRef } from "react";
import { ChevronDown, ChevronRight, RefreshCw, Upload, X } from "lucide-react";
import {
  api, getAssetStoragePolicy, getBrowserNetEpoch, probeLocalAgentHealth,
  requestAssetUploadPlan, syncAssetReplicas, uploadAsset, uploadFileToAgentPlan, type Row,
} from "../api";
import { Badge, Empty, Card, Notice, getError } from "../components/ui";
import { type Ctx, useRows, filterIp } from "../context";
import Teleprompter from "./Teleprompter";
import PendingContentDialog from "./PendingContentDialog";
import PixelMediaPanel from "./PixelMediaPanel";
import { formatName, publishDraftLabel } from "./publishDraftLabel";

const approvalTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "medium", timeStyle: "short",
});

function isShortVideo(draft: Row) {
  return ["original-video-writer", "viral-rewrite-writer"].includes(draft.skill);
}

function mediaChoices(draft: Row) {
  const video = { label: "选择视频与封面", hint: "视频 MP4 / MOV · 封面 PNG / JPG / JPEG", accept: ".mp4,.mov,.png,.jpg,.jpeg" };
  if (!draft.publish_derivative || isShortVideo(draft)) return video;
  const photos = { label: "选择配图", hint: "图片 PNG / JPG / JPEG，可多选", accept: ".png,.jpg,.jpeg" };
  if (draft.skill !== "moments-writer") return photos;
  return { ...video, label: "选择视频或配图", hint: "视频 MP4 / MOV · 图片 PNG / JPG / JPEG，可多选" };
}

function needsReplicaSync(asset: Row) {
  return asset.storage_mode === "agent" && (asset.ready_replicas ?? 0) < (asset.desired_replicas ?? 1);
}

type UploadItem = { name: string; percent: number; status: string; error?: string };

function mediaComplete(draft: Row) {
  return draft.media_status === "complete" || draft.media_status === "generated";
}

function generationLocked(draft?: Row) {
  return draft?.media_status === "generated" || draft?.media_status === "generated_incomplete";
}

export default function Assets(c: Ctx & { initialDraftId?: string }) {
  const assets = filterIp(useRows("/assets", c.version), c.ip);
  const [groups, setGroups] = useState<Row[]>([]);
  const [loadError, setLoadError] = useState("");
  const [loading, setLoading] = useState(true);
  const [target, setTarget] = useState(c.initialDraftId || "");
  const [tele, setTele] = useState<Row | null>(null);
  const [preview, setPreview] = useState("");
  const [expanded, setExpanded] = useState<string[]>([]);
  const [uploading, setUploading] = useState(false);
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const [storagePolicy, setStoragePolicy] = useState<Row | null>(null);
  const [mediaMode, setMediaMode] = useState<"upload" | "generate">("upload");
  const uploadPanel = useRef<HTMLDialogElement>(null);
  const previewTrigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const coverInput = useRef<HTMLInputElement>(null);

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
    getAssetStoragePolicy().then(setStoragePolicy).catch(() => {});
  }, [c.version]);

  const drafts = filterIp(groups, c.ip);
  const content = drafts.flatMap(parent => [parent, ...parent.children]);
  const uploadOptions = content.filter(item => (item.ip_id || item.publish_derivative) && !item.read_only);
  const selectedDraft = uploadOptions.find(item => item.id === target);
  const availablePreview = content.find(item => item.id === preview);
  const canApprove = c.can("drafts") && c.me.role !== "member";
  const media = selectedDraft && mediaChoices(selectedDraft);
  const generatedMedia = generationLocked(selectedDraft);
  const isAgentMode = storagePolicy?.upload_mode === "agent";
  const maxMbHint = isAgentMode && !selectedDraft?.publish_derivative
    ? (storagePolicy?.agent_max_file_mb ?? 500) : 100;
  const activeUploadAgentCount = Number(storagePolicy?.active_upload_agent_count ?? 0);
  const agentUploadBlocked = isAgentMode &&
    storagePolicy?.unreachable_upload_policy !== "fallback_server_mode" &&
    activeUploadAgentCount === 0 &&
    (storagePolicy?.video_storage_mode !== "server" || storagePolicy?.image_storage_mode === "agent");
  const allowsGeneration = !!selectedDraft && isShortVideo(selectedDraft);
  const showGeneration = allowsGeneration && (generatedMedia || mediaMode === "generate");
  const uploadDraftId = selectedDraft?.id;
  useEffect(() => {
    if (uploadDraftId && !uploadPanel.current?.open) uploadPanel.current?.showModal();
  }, [uploadDraftId]);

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
    setMediaMode("upload");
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

  function mediaActions(draft: Row) {
    return <>
      {mediaComplete(draft) && <Badge value="completed" />}
      {draft.media_status === "generated_incomplete" && <span className="badge warn">媒体待补齐</span>}
      {!draft.read_only && <button className="text-button" type="button" aria-haspopup="dialog" disabled={uploading}
        onClick={event => {
          previewTrigger.current = event.currentTarget;
          openUpload(draft.id);
        }}>{generationLocked(draft) ? "查看媒体" : mediaComplete(draft) ? "管理媒体" : "选择上传"}</button>}
      {canSendToPublish(draft) && <button className="text-button" type="button"
        disabled={uploading} onClick={() => c.go("ops-tasks/new", draft.id)}>发送到发布任务</button>}
    </>;
  }

  function canSendToPublish(draft: Row) {
    return c.can("ops-tasks") && !draft.read_only && mediaComplete(draft) &&
      draft.approved_version === draft.version &&
      (draft.has_video || isShortVideo(draft) || ["gzh-writer", "tietu-writer", "moments-writer"].includes(draft.skill));
  }

  function closeUpload() {
    if (uploading) return;
    uploadPanel.current?.close();
    setTarget("");
    previewTrigger.current?.focus();
  }

  function toggle(parentId: string) {
    setExpanded(items => items.includes(parentId) ? items.filter(id => id !== parentId) : [...items, parentId]);
  }

  async function upload(files: FileList | null, mediaRole?: "cover") {
    if (!selectedDraft || generatedMedia || !files?.length || uploading) return;
    const batch = Array.from(files);
    const draftId = selectedDraft.id;
    setUploading(true);
    setUploads(batch.map(({ name }) => ({ name, percent: 0, status: "等待上传" })));
    function update(index: number, patch: Partial<UploadItem>) {
      setUploads((items) => items.map((item, i) => i === index ? { ...item, ...patch } : item));
    }
    try {
      // Agent plans require approval and only represent videos and covers. Derivative drafts can upload
      // versioned attachments before approval, including inline images for articles and posts.
      const usePlanner = !selectedDraft.publish_derivative && (!storagePolicy || isAgentMode);
      const localHealth = usePlanner ? await probeLocalAgentHealth(350) : null;
      const localAgentNodeId = localHealth?.upload_enabled ? String(localHealth.node_id || "") : "";
      const netEpoch = getBrowserNetEpoch();
      const pageScheme = window.location.protocol === "https:" ? "https" : "http";

      for (const [index, file] of batch.entries()) {
        const uploadViaServer = async (fallbackPrefix = "") => {
          const form = new FormData();
          form.append("draft_id", draftId);
          form.append("draft_version", String(selectedDraft.version));
          if (mediaRole) form.append("media_role", mediaRole);
          form.append("file", file);
          update(index, { status: fallbackPrefix ? `${fallbackPrefix}，上传到服务器中` : "上传中" });
          const asset = await uploadAsset(
            form,
            (percent) => update(index, { percent }),
            () => update(index, { percent: 100, status: "服务器校验中" }),
          );
          update(index, { percent: 100, status: fallbackPrefix ? "已关联（已降级至服务器）" : "已关联" });
          return asset;
        };

        await c.run(async () => {
          try {
            if (!usePlanner) {
              return await uploadViaServer();
            }
            update(index, { status: "正在规划上传路由…" });
            const plan = await requestAssetUploadPlan({
              draft_id: draftId,
              filename: file.name,
              file_bytes: file.size,
              local_agent_node_id: localAgentNodeId,
              browser_net_epoch: netEpoch,
              page_scheme: pageScheme,
            });
            if (plan.resolved_mode === "server") {
              return await uploadViaServer(plan.fallback_applied ? "无可达Agent" : "");
            }
            try {
              const asset = await uploadFileToAgentPlan(file, draftId, plan, {
                onStage: (status) => update(index, { status }),
                onProgress: (percent) => update(index, { percent }),
              });
              const readyCnt = Number(asset.ready_replicas ?? 1);
              const desiredCnt = Number(asset.desired_replicas ?? plan.config_summary?.hot_standby_replicas ?? 1);
              update(index, {
                percent: 100,
                status: desiredCnt > 1 && readyCnt < desiredCnt
                  ? `已直传 Agent（主副本就绪，后台热备 ${readyCnt}/${desiredCnt}）`
                  : `已直传 Agent（副本 ${readyCnt}/${desiredCnt} 就绪）`,
              });
              return asset;
            } catch (agentErr) {
              const canFallback =
                plan.config_summary?.unreachable_upload_policy === "fallback_server_mode" &&
                file.size <= 100 * 1024 * 1024;
              if (canFallback) {
                return await uploadViaServer("Agent不可直连");
              }
              throw agentErr;
            }
          } catch (error) {
            update(index, { status: "上传失败", error: getError(error) });
            throw error;
          }
        });
      }
    } finally {
      if (input.current) input.current.value = "";
      if (coverInput.current) coverInput.current.value = "";
      setUploading(false);
    }
  }
  const draftPage = usePagination(drafts, c.ip);
  const assetPage = usePagination(assets, c.ip);
  const showMediaActions = c.me.role !== "member" || assetPage.items.some(needsReplicaSync);
  return (
    <>
      <Card
        title={`已审批稿件 · ${drafts.length}`}
      >
        {agentUploadBlocked && (
          <div role="alert" className="ops-modal-error" style={{ marginBottom: 12, alignItems: "flex-start" }}>
            <div style={{ display: "grid", gap: 6, width: "100%" }}>
              <strong>
                {storagePolicy?.upload_blocked_reason ||
                  "当前没有可用的已激活在线 Agent 节点，Agent 直传上传已阻断"}
              </strong>
              <div className="button-row">
                <button
                  type="button"
                  className="text-button"
                  onClick={() => c.go("ops-accounts")}
                >
                  前往「账号与授权」激活 / 升级 Agent
                </button>
                {c.me?.role === "admin" && (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => c.go("settings", "media_storage")}
                  >
                    修改全局上传模式
                  </button>
                )}
              </div>
            </div>
          </div>
        )}
        {storagePolicy && (
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginTop: 8 }}>
            <p className="muted" style={{ margin: 0 }}>
              当前上传策略：<strong>{isAgentMode ? "Agent 直传模式" : "服务器模式（默认）"}</strong>
              {isAgentMode && (
                <> · 视频→{storagePolicy.video_storage_mode === "agent" ? "Agent" : "服务器"} · 封面→{storagePolicy.image_storage_mode === "agent" ? "Agent" : "服务器"} · 热备 {storagePolicy.hot_standby_replicas} 副本 · 可用 Agent {activeUploadAgentCount} 台{storagePolicy.prefer_lan ? " · 局域网优先" : ""}</>
              )}
            </p>
            {c.me?.role === "admin" && (
              <button
                type="button"
                className="text-button"
                onClick={() => c.go("settings", "media_storage")}
              >
                修改上传模式
              </button>
            )}
          </div>
        )}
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
                        <button className="pending-expand" type="button" disabled={!hasChildren}
                          aria-label={`${open ? "收起" : "展开"}${parent.title}的子项`} aria-expanded={open} onClick={() => toggle(parent.id)}>
                          {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                        </button>
                        <button className="text-button" type="button" aria-haspopup="dialog" onClick={event => openPreview(parent.id, event.currentTarget)}>{parent.title}</button>
                      </div>
                    </td>
                    <td>{parent.approved_at ? <time dateTime={parent.approved_at}>{approvalTime.format(new Date(parent.approved_at))}</time> : "未记录"}</td>
                    <td>{parent.media_status && <div className="pending-row-actions">{mediaActions(parent)}</div>}</td>
                  </tr>
                  {(!hasChildren || open) && parent.jobs.map((job: Row) => (
                    <tr className="pending-child" key={job.id}>
                      <td>{formatName(job.skill)}{job.error && <p className="error-text">{job.error}</p>}</td>
                      <td><Badge value={job.status} /></td>
                      <td>{job.status === "failed" && !parent.read_only && <button className="text-button" type="button" aria-haspopup="dialog"
                          onClick={event => openPreview(parent.id, event.currentTarget)}>重新选择</button>}
                      </td>
                    </tr>
                  ))}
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
        ) : loading ? <p className="muted">正在读取已审批稿件…</p> : (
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
            <button className="icon-button" type="button" aria-label="关闭" disabled={uploading} onClick={closeUpload}>
              <X size={20} />
            </button>
          </div>
          <div className="modal-body">
            <div className="media-upload-target">
              <span>关联稿件</span>
              <strong>{selectedDraft.title}</strong>
              {selectedDraft.publish_derivative && <small>{formatName(selectedDraft.skill)}</small>}
            </div>
            {allowsGeneration && !generatedMedia && <fieldset className="field media-mode" disabled={uploading}>
              <legend>视频与封面来源</legend>
              <div className="media-mode-options">
                <label><input type="radio" name="media-mode" checked={!showGeneration}
                  onChange={() => setMediaMode("upload")} />自主上传</label>
                <label><input type="radio" name="media-mode" checked={showGeneration}
                  onChange={() => setMediaMode("generate")} />根据文案生成</label>
              </div>
            </fieldset>}
            {showGeneration ? <PixelMediaPanel key={selectedDraft.id + ":" + selectedDraft.version}
              draftId={selectedDraft.id} version={selectedDraft.version} run={c.run}
              onAttached={() => markGenerated(selectedDraft.id, selectedDraft.version)} /> : <>
              <button className="dropzone" disabled={uploading} onClick={() => input.current?.click()}>
                <Upload size={32} />
                <strong>{media.label}</strong>
                <span>{media.hint} · 单文件 ≤ {maxMbHint} MB</span>
              </button>
              <input
                hidden
                multiple
                ref={input}
                disabled={uploading}
                type="file"
                accept={media.accept}
                onChange={(e) => upload(e.target.files)}
              />
              {selectedDraft.publish_derivative && selectedDraft.skill === "gzh-writer" && <>
                <button type="button" disabled={uploading} onClick={() => coverInput.current?.click()}>选择公众号封面</button>
                <input hidden type="file" ref={coverInput} accept=".png,.jpg,.jpeg" disabled={uploading}
                  onChange={event => upload(event.target.files, "cover")} />
              </>}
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
            </>}
            {selectedDraft.publish_derivative && selectedDraft.approved_version !== selectedDraft.version &&
              <Notice>子稿审核通过后即可安排发布。</Notice>}
            {canSendToPublish(selectedDraft) && <button type="button" className="primary"
              disabled={uploading} onClick={() => c.go("ops-tasks/new", selectedDraft.id)}>发送到发布任务</button>}
          </div>
        </dialog>
      )}
      <Card title="已关联媒体资产">
        {assets.length ? (
          <table>
            <thead>
              <tr>
                <th>文件</th>
                <th>类型</th>
                <th>关联稿件</th>
                <th>存储与热备</th>
                <th>大小</th>
                {showMediaActions && <th>操作</th>}
              </tr>
            </thead>
            <tbody>
              {assetPage.items.map((a) => (
                <tr key={a.id}>
                  <td>{a.filename}</td>
                  <td>{a.type === "video" ? "视频" : a.type === "image" ? "配图" : "封面"}{a.source_type === "ai_generated" && <small>AI生成 · 已人工核对</small>}</td>
                  <td>
                    {content.find(item => item.id === a.draft_id)?.title || "稿件不可查看"}
                  </td>
                  <td>
                  {a.storage_mode === "agent" ? (
                    <div className="exec-status-cell">
                      <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                        <Badge value={a.replication_status || "ready"} />
                        <small className="muted">
                          Agent 副本 {a.ready_replicas ?? 0}/{a.desired_replicas ?? 1}
                        </small>
                      </div>
                      {Array.isArray(a.replicas) && a.replicas.length > 0 && (
                        <small className="muted">
                          {a.replicas
                            .filter((r: Row) => r.status === "ready")
                            .map((r: Row) => `${r.node_name || r.writer_node_id}${r.online ? "" : "(离线)"}`)
                            .join(" / ") || "暂无健康副本"}
                        </small>
                      )}
                    </div>
                  ) : (
                    <span className="badge">服务器存储</span>
                  )}
                </td>
                <td>{(a.bytes / 1024 / 1024).toFixed(2)}MB</td>
                  {showMediaActions && <td>
                    <div className="button-row">
                      {needsReplicaSync(a) && <button type="button" className="text-button"
                        onClick={() => c.run(async () => { await syncAssetReplicas(a.id); }, "已触发热备副本补齐任务")}>
                        <RefreshCw size={12} /> 补齐热备
                      </button>}
                      {c.me.role !== "member" && (a.review_image ? <span className="muted">在稿件内管理</span> :
                        <DeleteRecordButton run={c.run} url={`/assets/${a.id}`} label="媒体" name={a.filename} textButton />)}
                    </div>
                  </td>}
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty title="还没有上传资产" body="上传前先确认目标稿件。" />
        )}
        <Pagination label="媒体资产" state={assetPage} />
      </Card>
      {availablePreview && <PendingContentDialog key={availablePreview.id} item={availablePreview} run={c.run}
        onClose={closePreview}
        onUpload={uploadOptions.includes(availablePreview) && !availablePreview.media_status && !uploading
          ? () => openUpload(availablePreview.id) : undefined}
        onTeleprompter={!availablePreview.publish_derivative || availablePreview.skill === "original-video-writer" ? () => {
          setTele(availablePreview);
          setPreview("");
        } : undefined}
        canReview={canApprove && !availablePreview.read_only && availablePreview.publish_derivative}
        onGenerated={() => {
          setExpanded(items => items.includes(preview) ? items : [...items, preview]);
          closePreview();
        }} />}
      {tele && <Teleprompter draft={tele} onClose={() => setTele(null)} />}
    </>
  );
}
