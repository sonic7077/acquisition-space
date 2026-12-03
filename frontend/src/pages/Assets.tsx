import { Pagination, usePagination } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useEffect, useState, useRef } from "react";
import { Upload, RefreshCw } from "lucide-react";
import {
  getAssetStoragePolicy,
  getBrowserNetEpoch,
  probeLocalAgentHealth,
  requestAssetDownloadTicket,
  requestAssetUploadPlan,
  syncAssetReplicas,
  uploadAsset,
  uploadFileToAgentPlan,
  type Row,
} from "../api";
import { Badge, Empty, Card, Field, Notice, getError } from "../components/ui";
import { type Ctx, useRows, filterIp } from "../context";
import Teleprompter from "./Teleprompter";

type UploadItem = { name: string; percent: number; status: string; error?: string };

export default function Assets(c: Ctx & { initialDraftId?: string }) {
  const allDrafts = filterIp(useRows(c.can("drafts") ? "/drafts" : "/drafts/options", c.version), c.ip),
    drafts = allDrafts.filter((d) => d.approved_version === d.version),
    assets = filterIp(useRows("/assets", c.version), c.ip),
    [target, setTarget] = useState(c.initialDraftId || ""),
    [tele, setTele] = useState<Row | null>(null),
    [uploading, setUploading] = useState(false),
    [uploads, setUploads] = useState<UploadItem[]>([]),
    [storagePolicy, setStoragePolicy] = useState<Row | null>(null);
  useEffect(() => {
    if (c.initialDraftId) setTarget(c.initialDraftId);
  }, [c.initialDraftId]);
  useEffect(() => {
    getAssetStoragePolicy().then(setStoragePolicy).catch(() => {});
  }, [c.version]);
  const input = useRef<HTMLInputElement>(null);
  const selectedDraft = drafts.find((draft) => draft.id === target && !draft.read_only);
  const targetedDraft = target ? allDrafts.find((draft) => draft.id === target) : null;
  const unapprovedTarget = targetedDraft && targetedDraft.approved_version !== targetedDraft.version;

  async function downloadAgentAsset(asset: Row) {
    await c.run(async () => {
      const info = await requestAssetDownloadTicket(asset.id);
      if (info.storage_mode === "server" && info.download_url) {
        window.open(info.download_url, "_blank", "noopener,noreferrer");
        return;
      }
      const isHttps = window.location.protocol === "https:";
      const eps: Row[] = info.endpoints || [];
      const ep =
        eps.find((e) => e.kind === "loopback") ||
        (isHttps ? eps.find((e) => e.scheme === "https") : null) ||
        eps[0];
      if (!ep?.url || !info.read_ticket) {
        throw new Error("未找到可用的 Agent 下载地址或读取票据");
      }
      const dlUrl = `${String(ep.url).replace(/\/$/, "")}/agent-media/assets/${encodeURIComponent(asset.id)}?ticket=${encodeURIComponent(info.read_ticket)}&download=1&filename=${encodeURIComponent(asset.filename || "asset.mp4")}`;
      window.open(dlUrl, "_blank", "noopener,noreferrer");
    });
  }

  async function upload(files: FileList | null) {
    if (!selectedDraft || !files?.length || uploading) return;
    const batch = Array.from(files);
    const draftId = selectedDraft.id;
    setUploading(true);
    setUploads(batch.map(({ name }) => ({ name, percent: 0, status: "等待上传" })));
    function update(index: number, patch: Partial<UploadItem>) {
      setUploads((items) => items.map((item, i) => i === index ? { ...item, ...patch } : item));
    }
    try {
      const usePlanner = !storagePolicy || storagePolicy.upload_mode === "agent";
      const localHealth = usePlanner ? await probeLocalAgentHealth(350) : null;
      const localAgentNodeId = localHealth?.upload_enabled ? String(localHealth.node_id || "") : "";
      const netEpoch = getBrowserNetEpoch();
      const pageScheme = window.location.protocol === "https:" ? "https" : "http";

      for (const [index, file] of batch.entries()) {
        const uploadViaServer = async (fallbackPrefix = "") => {
          const form = new FormData();
          form.append("draft_id", draftId);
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
      setUploading(false);
    }
  }
  const draftPage = usePagination(drafts, c.ip);
  const assetPage = usePagination(assets, c.ip);
  const isAgentMode = storagePolicy?.upload_mode === "agent";
  const maxMbHint = isAgentMode ? (storagePolicy?.agent_max_file_mb ?? 500) : 100;
  const activeUploadAgentCount = Number(storagePolicy?.active_upload_agent_count ?? 0);
  const agentUploadBlocked =
    Boolean(storagePolicy) &&
    isAgentMode &&
    storagePolicy?.unreachable_upload_policy !== "fallback_server_mode" &&
    activeUploadAgentCount === 0 &&
    (storagePolicy?.video_storage_mode !== "server" || storagePolicy?.image_storage_mode === "agent");
  return (
    <>
      <div className="two-columns">
        <Card
          title={`待拍摄 / 已批准 · ${drafts.length}`}
          subtitle="提词和资产均使用当前批准版本"
        >
          {drafts.length ? (
            draftPage.items.map((d) => (
              <div className="shooting-row" key={d.id}>
                <div>
                  <strong>{d.title}</strong>
                  <small>
                    {d.id.slice(0, 8)} · v{d.version}
                  </small>
                </div>
                <div className="button-row">
                  <button onClick={() => setTele(d)}>提词器</button>
                  <button
                    className={target === d.id ? "primary" : ""}
                    disabled={uploading}
                    onClick={() => setTarget(d.id)}
                  >
                    选择上传
                  </button>
                </div>
              </div>
            ))
          ) : (
            <Empty
              title="暂无已批准稿件"
              body="当前 IP 范围内的稿件需由团队长或管理员批准后才能上传。"
            >
              <button onClick={() => c.go("drafts")}>前往审稿</button>
            </Empty>
          )}
          <Pagination label="待拍摄稿件" state={draftPage} />
        </Card>
        <Card
          title="视频与封面投递箱"
          subtitle="选择已批准稿件，上传的文件将关联到该 IP 和批准版本"
        >
          {unapprovedTarget && (
            <Notice>
              稿件「{targetedDraft.title}」当前版本（v{targetedDraft.version}）尚未批准，需批准后才能上传新版本视频。
              <button
                type="button"
                className="text-button"
                style={{ marginLeft: 8 }}
                onClick={() => c.go("drafts", target)}
              >
                去审稿页批准该稿件
              </button>
            </Notice>
          )}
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
          <Field label="明确关联稿件">
            <select value={selectedDraft?.id ?? ""} disabled={!drafts.length || uploading} onChange={(e) => setTarget(e.target.value)}>
              <option value="">{drafts.length ? "请选择已批准稿件" : "暂无可选稿件"}</option>
              {drafts.filter(d => !d.read_only).map((d) => (
                <option key={d.id} value={d.id}>
                  {c.ips.find((i) => i.id === d.ip_id)?.name} / {d.title} / v
                  {d.version}
                </option>
              ))}
            </select>
          </Field>
          {!selectedDraft && <p className="muted" id="upload-requirement">
            {drafts.length ? "选择稿件后即可上传视频。" : "稿件批准后，即可在这里选择并上传。"}
          </p>}
          <button className="dropzone" disabled={!selectedDraft || uploading} aria-describedby={selectedDraft ? undefined : "upload-requirement"} onClick={() => input.current?.click()}>
            <Upload size={32} />
            <strong>选择视频与封面</strong>
            <span>视频 MP4 / MOV · 封面 PNG / JPG / JPEG · 单文件 ≤ {maxMbHint} MB</span>
          </button>
          <input
            hidden
            multiple
            ref={input}
            disabled={!selectedDraft || uploading}
            type="file"
            accept=".mp4,.mov,.png,.jpg,.jpeg"
            onChange={(e) => upload(e.target.files)}
          />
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
          <Notice>
            视频可以单独上传，封面可稍后补传。上传后可在「已关联媒体资产」下载核对，再前往发布排期。
          </Notice>
        </Card>
      </div>
      <Card title="已关联媒体资产">
        {assets.length ? (
          <table>
            <thead>
              <tr>
                <th>文件</th>
                <th>类型</th>
                <th>稿件版本</th>
                <th>存储与热备</th>
                <th>大小</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {assetPage.items.map((a) => (
                <tr key={a.id}>
                  <td>{a.filename}</td>
                  <td>{a.type === "video" ? "视频" : "封面"}{a.source_type === "ai_generated" && <small>AI生成 · 已人工核对</small>}</td>
                  <td>
                    {a.draft_id.slice(0, 8)} · v{a.draft_version}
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
                  <td>
                    <div className="button-row">
                      {a.storage_mode === "agent" ? (
                        <button type="button" className="text-button" onClick={() => downloadAgentAsset(a)}>
                          下载核对
                        </button>
                      ) : (
                        <a href={`/api/assets/${a.id}/download`}>下载核对</a>
                      )}
                      {a.storage_mode === "agent" && (a.ready_replicas ?? 0) < (a.desired_replicas ?? 1) && (
                        <button
                          type="button"
                          className="text-button"
                          onClick={() =>
                            c.run(async () => {
                              await syncAssetReplicas(a.id);
                            }, "已触发热备副本补齐任务")
                          }
                        >
                          <RefreshCw size={12} /> 补齐热备
                        </button>
                      )}
                      {c.me.role !== "member" && <DeleteRecordButton run={c.run} url={`/assets/${a.id}`}
                        label="媒体" name={a.filename} textButton />}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty title="还没有上传资产" body="上传前先确认目标稿件。" />
        )}
        <Pagination label="媒体资产" state={assetPage} />
      </Card>
      {tele && <Teleprompter draft={tele} onClose={() => setTele(null)} />}
    </>
  );
}
