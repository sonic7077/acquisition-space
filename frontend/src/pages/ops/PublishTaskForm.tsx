import { useEffect, useState, type FormEvent } from "react";
import { api, post } from "../../api";
import { Field, Modal, Notice, getError } from "../../components/ui";
import { type Ctx, filterIp, useRows } from "../../context";
import { publishDraftLabel } from "../publishDraftLabel";

type ScheduleAccount = { id: string; nickname: string; node_name: string };
type ScheduleContent = { title: string; version: number; publish_copy: string; video: string | null; cover: string | null; images: string[] };

const platforms = ["抖音", "视频号", "小红书", "哔哩哔哩", "公众号"];

export default function PublishTaskForm({ c, close, onCreated, initialDraftId = "", initialTime = "", defaultAccountId, calendar = false }: {
  c: Ctx;
  close: () => void;
  onCreated: () => void;
  initialDraftId?: string;
  initialTime?: string;
  defaultAccountId?: string;
  calendar?: boolean;
}) {
  const drafts = filterIp(useRows("/drafts/options", c.version), c.ip).filter(
    draft => draft.approved_version === draft.version && !draft.read_only &&
      (!calendar || !["tietu-writer", "moments-writer"].includes(draft.skill)),
  );
  const [requestedDraftId, setDraftId] = useState(initialDraftId);
  const [platformChoice, setPlatform] = useState("");
  const [accountId, setAccountId] = useState("");
  const [manualAccount, setManualAccount] = useState("");
  const [action, setAction] = useState("auto_publish");
  const [plannedTime, setPlannedTime] = useState(initialTime);
  const [scheduleOwner, setScheduleOwner] = useState("server");
  const [contentResult, setContentResult] = useState<{ draftId: string; content?: ScheduleContent; error?: string } | null>(null);
  const [accountResult, setAccountResult] = useState<{ query: string; accounts: ScheduleAccount[]; error?: string } | null>(null);
  const [saveError, setSaveError] = useState("");
  const [saving, setSaving] = useState(false);
  const selectedDraft = drafts.find((d) => d.id === requestedDraftId);
  const draftId = selectedDraft?.id || "";
  const skill = selectedDraft?.skill;
  const platform = platformChoice || (skill === "gzh-writer" ? "公众号"
    : skill === "tietu-writer" ? "小红书" : skill === "moments-writer" ? "朋友圈" : "抖音");
  const content = contentResult?.draftId === draftId ? contentResult : null;
  const manual = skill === "tietu-writer" || (skill === "moments-writer" &&
    (platform === "朋友圈" || (content?.content != null && !content.content.video)));
  const ipId = selectedDraft?.ip_id || "";
  const query = draftId && !manual ? new URLSearchParams(ipId ? { ip_id: ipId, platform } : { platform }).toString() : "";
  const result = query && accountResult?.query === query ? accountResult : null;
  const accounts = result?.accounts ?? [];
  const wechat = !manual && platform === "公众号";
  const effectiveAction = manual ? "manual" : wechat ? "immediate_draft" : action;
  const immediate = effectiveAction === "immediate_draft";
  const formal = effectiveAction === "auto_publish";
  const canCreate = !saving && Boolean((immediate || plannedTime) && content?.content && (
    manual ? manualAccount.trim() && (content.content.images?.length || content.content.video)
      : accounts.some((a) => a.id === accountId) && (wechat || content.content.video)
  ));

  useEffect(() => {
    if (!draftId) return;
    const controller = new AbortController();
    api<ScheduleContent>(`/schedules/content-options?draft_id=${encodeURIComponent(draftId)}`, { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) setContentResult({ draftId, content: value });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setContentResult({ draftId, error: getError(error) });
      });
    return () => controller.abort();
  }, [draftId]);

  useEffect(() => {
    if (!query) return;
    const controller = new AbortController();
    api<ScheduleAccount[]>(`/ops/schedule-accounts?${query}`, { signal: controller.signal })
      .then((available) => {
        if (controller.signal.aborted) return;
        setAccountResult({ query, accounts: available });
        if (defaultAccountId && available.some(a => a.id === defaultAccountId)) setAccountId(current => current || defaultAccountId);
      })
      .catch((error) => {
        if (!controller.signal.aborted) setAccountResult({ query, accounts: [], error: getError(error) });
      });
    return () => controller.abort();
  }, [query, defaultAccountId]);

  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!canCreate) return;
    const form = new FormData(e.currentTarget);
    const plannedAt = immediate ? new Date().toISOString() : plannedTime + "+08:00";
    if (!immediate && new Date(plannedAt).getTime() <= Date.now()) {
      setSaveError("计划时间需晚于当前时间");
      return;
    }
    let options = {};
    const rawOptions = String(form.get("platform_options") || "").trim();
    if (rawOptions) {
      try {
        const parsed = JSON.parse(rawOptions);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error();
        options = parsed;
      } catch {
        setSaveError("平台扩展参数须为 JSON 对象");
        return;
      }
    }
    setSaving(true);
    setSaveError("");
    try {
      await c.run(async () => {
        try {
          const schedule = await post("/schedules", {
            draft_id: draftId, draft_version: content?.content?.version, platform, planned_at: plannedAt,
            ...(manual ? { mode: "manual", account: manualAccount.trim() } : {
              account_id: accountId, mode: formal ? "publish" : "draft", schedule_mode: effectiveAction,
              schedule_owner: formal ? scheduleOwner : "server", platform_options: options,
            }),
          });
          onCreated();
          close();
          return schedule;
        } catch (error) {
          setSaveError(getError(error));
          throw error;
        }
      }, "发布任务已创建");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal title="新建发布任务" onClose={() => { if (!saving) close(); }}>
      <form onSubmit={create} aria-busy={saving}>
        <Field label="当前批准稿件">
          <select name="draft_id" required value={draftId} disabled={saving} onChange={(e) => {
            setPlatform("");
            setContentResult(null);
            setDraftId(e.target.value);
            setAccountId("");
            setManualAccount("");
            setSaveError("");
          }}>
            <option value="">请选择稿件</option>
            {drafts.map((d) => (
              <option key={d.id} value={d.id}>{publishDraftLabel(d)}</option>
            ))}
          </select>
        </Field>
        <Field label="发布平台">
          <select name="platform" value={platform} disabled={saving} onChange={(e) => {
            setAccountResult(null);
            setPlatform(e.target.value);
            setScheduleOwner("server");
            setAccountId("");
            setManualAccount("");
            setSaveError("");
          }}>
            {(skill === "moments-writer" ? [...platforms, "朋友圈"] : platforms).map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </Field>
        {manual ? <Field label="发布账号名称">
          <input required maxLength={100} value={manualAccount} disabled={saving}
            onChange={e => { setManualAccount(e.target.value); setSaveError(""); }} />
        </Field> : <Field label="明确发布账号">
          <select name="account_id" required value={accountId} disabled={saving || !accounts.length} onChange={(e) => {
            setAccountId(e.target.value);
            setSaveError("");
          }}>
            <option value="">{!query ? "请先选择稿件" : !result ? "正在加载渠道推广器账号…" : "请选择渠道推广器账号"}</option>
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>{a.nickname || "未命名账号"}{a.node_name && ` · ${a.node_name}`}</option>
            ))}
          </select>
        </Field>}
        {result?.error && <p className="error-text" role="alert">{result.error}</p>}
        {result && !result.error && !accounts.length && (
          <Notice>没有可用的{platform}账号。请在「运营 → 账号与授权」检查是否已授权并同步账号。</Notice>
        )}
        {draftId && !content && <p className="muted" role="status">正在读取稿件和媒体…</p>}
        {content?.error && <p className="error-text" role="alert">{content.error}</p>}
        {content?.content && <>
          <Field label="发布标题"><input value={content.content.title} readOnly /></Field>
          {!wechat && !manual && <>
            <Field label="发布简述">
              <textarea value={content.content.publish_copy} readOnly rows={3} placeholder="未填写发布简述" />
            </Field>
            <p>视频 {content.content.video || "缺少当前批准版本的视频"} · 封面 {content.content.cover || "未上传"}</p>
          </>}
          {Boolean(content.content.images?.length) && <p>配图 {content.content.images.join("、")}</p>}
          {manual && content.content.video && <p>视频 {content.content.video}</p>}
        </>}
        <Field label="执行方式">
          <select value={effectiveAction} disabled={saving || wechat || manual} onChange={(e) => {
            setAction(e.target.value);
            setSaveError("");
          }}>
            {!wechat && !manual && <>
              <option value="auto_publish">正式发布</option>
              <option value="scheduled_draft">定时推送草稿箱</option>
            </>}
            {manual ? <option value="manual">人工发布</option> : <option value="immediate_draft">立即推送草稿箱</option>}
          </select>
        </Field>
        {formal && (
          <Field label="定时调度方式">
            <select value={scheduleOwner} disabled={saving} onChange={(e) => setScheduleOwner(e.target.value)}>
              <option value="server">服务器到点执行</option>
              <option value="platform">平台原生定时</option>
            </select>
          </Field>
        )}
        {!immediate && <Field label="计划时间（北京时间）">
          <input type="datetime-local" required value={plannedTime} disabled={saving}
            onChange={e => { setPlannedTime(e.target.value); setSaveError(""); }} />
        </Field>}
        {!wechat && !manual && (
          <details>
            <summary>平台扩展参数（可选）</summary>
            <Field label="平台扩展参数（JSON）">
              <textarea key={platform} name="platform_options" rows={3} maxLength={8000} disabled={saving} placeholder="{}" />
            </Field>
          </details>
        )}
        <Notice>{manual ? "创建后可在发布任务查看正文和媒体。请在平台发表后登记凭证。"
          : wechat ? "稿件进入公众号草稿流程，群发后可在发布任务登记公开链接。"
          : immediate ? "创建后，后台会推送草稿箱。"
          : !formal ? "到计划时间推送草稿箱。"
          : scheduleOwner === "platform" ? "创建后，后台会提前向平台提交定时发布任务。"
          : "服务器按配置提前推送草稿，到计划时间执行正式发布。"}</Notice>
        {saveError && <p className="error-text" role="alert">{saveError}</p>}
        <button className="primary" disabled={!canCreate}>{saving ? "创建中…" : "创建发布任务"}</button>
      </form>
    </Modal>
  );
}
