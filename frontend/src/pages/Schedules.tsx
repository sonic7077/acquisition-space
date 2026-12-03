import { Pagination, usePagination } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useEffect, useState, type FormEvent } from "react";
import { Plus } from "lucide-react";
import { api, post, patch, type Row } from "../api";
import {
  Badge,
  Empty,
  Card,
  Modal,
  Field,
  Notice,
  fmt,
  getError,
  STATE,
} from "../components/ui";
import { type Ctx, useRows, filterIp } from "../context";
import { publishDraftLabel } from "./publishDraftLabel";

type ScheduleAccount = { id: string; nickname: string; node_name: string };
type ScheduleContent = { title: string; publish_copy: string; video: string | null; cover: string | null };

const executionLabel = (mode: string) => mode === "draft" ? "推送草稿箱" : "正式发布";
const timingLabel = (owner: string) => owner === "platform" ? "平台原生定时" : "服务器到点执行";

function ScheduleForm({ drafts, run, close, initialDraftId = "" }: {
  drafts: Row[];
  run: Ctx["run"];
  close: () => void;
  initialDraftId?: string;
}) {
  const [requestedDraftId, setDraftId] = useState(initialDraftId);
  const [platform, setPlatform] = useState("抖音");
  const [accountId, setAccountId] = useState("");
  const [mode, setMode] = useState("publish");
  const [scheduleOwner, setScheduleOwner] = useState("server");
  const [contentResult, setContentResult] = useState<{ draftId: string; content?: ScheduleContent; error?: string } | null>(null);
  const [accountResult, setAccountResult] = useState<{ query: string; accounts: ScheduleAccount[]; error?: string } | null>(null);
  const [saveError, setSaveError] = useState("");
  const [saving, setSaving] = useState(false);
  const selectedDraft = drafts.find((d) => d.id === requestedDraftId);
  const draftId = selectedDraft?.id || "";
  const ipId = selectedDraft?.ip_id;
  const query = ipId ? new URLSearchParams({ ip_id: ipId, platform }).toString() : "";
  const result = query && accountResult?.query === query ? accountResult : null;
  const accounts = result?.accounts ?? [];
  const content = contentResult?.draftId === draftId ? contentResult : null;
  const wechat = platform === "公众号";
  const canCreate = !saving && accounts.some((a) => a.id === accountId) &&
    Boolean(content?.content && (wechat || content.content.video));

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
        if (!controller.signal.aborted) setAccountResult({ query, accounts: available });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setAccountResult({ query, accounts: [], error: getError(error) });
      });
    return () => controller.abort();
  }, [query]);

  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!canCreate) return;
    const form = new FormData(e.currentTarget);
    const plannedAt = String(form.get("planned_at")) + "+08:00";
    if (mode === "publish" && new Date(plannedAt).getTime() <= Date.now()) {
      setSaveError("正式发布的计划时间需晚于当前时间");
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
      await run(async () => {
        try {
          const schedule = await post("/schedules", {
            draft_id: draftId, platform, account_id: accountId, planned_at: plannedAt,
            mode, schedule_owner: mode === "draft" ? "server" : scheduleOwner,
            platform_options: options,
          });
          close();
          return schedule;
        } catch (error) {
          setSaveError(getError(error));
          throw error;
        }
      }, "发布排期已保存");
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={create}>
      <Field label="当前批准稿件">
        <select name="draft_id" required value={draftId} disabled={saving} onChange={(e) => {
          if (drafts.find((d) => d.id === e.target.value)?.ip_id !== ipId) setAccountResult(null);
          setContentResult(null);
          setDraftId(e.target.value);
          setAccountId("");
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
          setMode(e.target.value === "公众号" ? "draft" : "publish");
          setScheduleOwner("server");
          setAccountId("");
          setSaveError("");
        }}>
          {["抖音", "视频号", "小红书", "哔哩哔哩", "公众号"].map((p) => (
            <option key={p}>{p}</option>
          ))}
        </select>
      </Field>
      <Field label="明确发布账号">
        <select name="account_id" required value={accountId} disabled={saving || !accounts.length} onChange={(e) => {
          setAccountId(e.target.value);
          setSaveError("");
        }}>
          <option value="">{!query ? "请先选择稿件" : !result ? "正在加载渠道推广器账号…" : "请选择渠道推广器账号"}</option>
          {accounts.map((a) => (
            <option key={a.id} value={a.id}>{a.nickname || "未命名账号"}{a.node_name && ` · ${a.node_name}`}</option>
          ))}
        </select>
      </Field>
      {result?.error && <p className="error-text" role="alert">{result.error}</p>}
      {result && !result.error && !accounts.length && (
        <Notice>没有可用的{platform}账号。请在「运营 → 账号与授权」检查是否已授权并同步账号。</Notice>
      )}
      {content?.error && <p className="error-text" role="alert">{content.error}</p>}
      {content?.content && <>
        <Field label="发布标题"><input value={content.content.title} readOnly /></Field>
        {!wechat && <>
          <Field label="发布简述">
            <textarea value={content.content.publish_copy} readOnly rows={3} placeholder="未填写发布简述" />
          </Field>
          <p>视频 {content.content.video || "缺少当前批准版本的视频"} · 封面 {content.content.cover || "未上传"}</p>
        </>}
      </>}
      <Field label="执行动作">
        <select value={mode} disabled={saving || wechat} onChange={(e) => setMode(e.target.value)}>
          {!wechat && <option value="publish">正式发布</option>}
          <option value="draft">推送草稿箱</option>
        </select>
      </Field>
      {mode === "publish" && (
        <Field label="定时调度方式">
          <select value={scheduleOwner} disabled={saving} onChange={(e) => setScheduleOwner(e.target.value)}>
            <option value="server">服务器到点执行</option>
            <option value="platform">平台原生定时</option>
          </select>
        </Field>
      )}
      <Field label="计划时间（北京时间）">
        <input name="planned_at" type="datetime-local" required />
      </Field>
      {!wechat && (
        <details>
          <summary>平台扩展参数（可选）</summary>
          <Field label="平台扩展参数（JSON）">
            <textarea key={platform} name="platform_options" rows={3} maxLength={8000} disabled={saving} placeholder="{}" />
          </Field>
        </details>
      )}
      <Notice>{mode === "draft" ? "创建后，后台会将稿件推送到草稿箱。" : scheduleOwner === "platform"
        ? "创建后，后台会提前向平台提交定时发布任务。"
        : "创建后，任务会出现在「发布任务」，到计划时间由服务器提交。"}</Notice>
      {saveError && <p className="error-text" role="alert">{saveError}</p>}
      <button className="primary" disabled={!canCreate}>{saving ? "创建中…" : "创建并加入发布任务"}</button>
    </form>
  );
}

export default function Schedules(c: Ctx & { initialDraftId?: string }) {
  const rows = filterIp(useRows("/schedules", c.version), c.ip),
    drafts = filterIp(useRows(c.can("drafts") ? "/drafts" : "/drafts/options", c.version), c.ip).filter(
      (d) => d.ip_id && d.approved_version === d.version && !d.read_only,
    ),
    [newSchedule, setNewSchedule] = useState<{ draftId?: string } | null>(
      () => c.initialDraftId && c.can("ops-tasks") ? { draftId: c.initialDraftId } : null,
    ),
    [detail, setDetail] = useState<Row | null>(null);
  const schedulePage = usePagination(rows, c.ip);
  const days = Array.from({ length: 7 }, (_, i) => {
    const d = new Date();
    d.setDate(d.getDate() + i);
    return d;
  });
  return (
    <>
      <Card
        title="接下来7天"
        subtitle="按北京时间查看计划；排期和实际发表分开记录"
        action={
          <button className="primary" disabled={!c.can("ops-tasks")} title={!c.can("ops-tasks") ? "需要发布任务权限" : undefined} onClick={() => setNewSchedule({})}>
            <Plus size={16} />
            新增排期
          </button>
        }
      >
        <div className="calendar">
          {days.map((day, i) => (
            <div key={i} className={"day " + (i === 0 ? "today" : "")}>
              <div>
                <strong>
                  {i === 0
                    ? "今天"
                    : day.toLocaleDateString("zh-CN", { weekday: "short" })}
                </strong>
                <span>
                  {day.getMonth() + 1}/{day.getDate()}
                </span>
              </div>
              {rows
                .filter(
                  (r) =>
                    new Date(r.planned_at).toLocaleDateString("zh-CN", {
                      timeZone: "Asia/Shanghai",
                    }) ===
                    day.toLocaleDateString("zh-CN", {
                      timeZone: "Asia/Shanghai",
                    }),
                )
                .map((r) => (
                  <button
                    className="calendar-event"
                    key={r.id}
                    onClick={() => setDetail(r)}
                  >
                    <strong>{r.title}</strong>
                    <small>
                      {r.platform} · {r.account}
                    </small>
                    <Badge value={r.status} />
                  </button>
                ))}
              <small className="muted">
                {!rows.some(
                  (r) =>
                    new Date(r.planned_at).toDateString() ===
                    day.toDateString(),
                )
                  ? "暂无排期"
                  : ""}
              </small>
            </div>
          ))}
        </div>
      </Card>
      <Card title={`发布记录 · ${rows.length}`}>
        {rows.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>内容</th>
                  <th>账号 / 平台</th>
                  <th>计划时间</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {schedulePage.items.map((r) => (
                  <tr key={r.id}>
                    <td>
                      <strong>{r.title}</strong>
                    </td>
                    <td>
                      {r.account} / {r.platform}
                    </td>
                    <td>{fmt(r.planned_at)}</td>
                    <td>
                      <Badge value={r.status} />
                      {r.publish_task_id && <small>已关联发布任务</small>}
                    </td>
                    <td>
                      <div className="button-row">
                        <button
                          className="text-button"
                          onClick={() => setDetail(r)}
                        >
                          详情
                        </button>
                        {c.can("ops-tasks") && r.publish_task_id ? (
                          <button className="text-button" onClick={() => c.go("ops-tasks")}>查看发布任务</button>
                        ) : !r.read_only && c.can("ops-tasks") && !["cancelled", "needs_review", "unknown", "published"].includes(r.status) && (
                          <button className="text-button" onClick={() => c.go("ops-tasks", r.id)}>去运营派发</button>
                        )}
                        {c.me.role !== "member" && <DeleteRecordButton run={c.run} url={`/schedules/${r.id}`}
                          label="排期" name={r.title} textButton description="此操作移除本系统的排期记录，平台上的作品和草稿仍保留。" />}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="暂无发布计划"
            body="已批准稿件具备视频资产后，即可安排平台和账号。"
          />
        )}
        <Pagination label="发布记录" state={schedulePage} />
      </Card>
      {newSchedule && (
        <Modal title="新增发布排期" onClose={() => setNewSchedule(null)}>
          <ScheduleForm drafts={drafts} run={c.run} initialDraftId={newSchedule.draftId} close={() => setNewSchedule(null)} />
        </Modal>
      )}
      {detail && (
        <Modal
          title={detail.title + " · 发布详情"}
          onClose={() => setDetail(null)}
        >
          <p>
            {detail.account} / {detail.platform}
          </p>
          <Badge value={detail.status} />
          {detail.publish_task_id && (
            <p>{executionLabel(detail.execution_mode)} · {detail.execution_mode === "publish" ? timingLabel(detail.schedule_owner) : "后台推送"} · {fmt(detail.planned_at)}</p>
          )}
          {detail.snapshot?.video_filename && <p>视频 {detail.snapshot.video_filename} · 封面 {detail.snapshot.cover_filename || "未上传"}</p>}
          {detail.platform !== "公众号" && typeof detail.snapshot?.publish_copy === "string" && (
            <Field label="发布简述">
              <textarea aria-label="发布简述" readOnly rows={3} value={detail.snapshot.publish_copy} placeholder="未填写视频发布说明" />
            </Field>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const data = Object.fromEntries(new FormData(e.currentTarget));
              c.run(async () => {
                const r = await patch("/schedules/" + detail.id, data);
                setDetail(r);
              }, "发布状态已记录");
            }}
          >
            <Field label="实际执行状态">
              <select name="status" defaultValue={detail.status}>
                {["planned", "staged", "published", "unknown", "cancelled"].map(
                  (s) => (
                    <option key={s} value={s}>
                      {STATE[s]}
                    </option>
                  ),
                )}
              </select>
            </Field>
            <Field label="发表链接或人工核验凭证">
              <input
                name="evidence"
                defaultValue={detail.evidence || ""}
                placeholder="已发表时必填"
              />
            </Field>
            {detail.read_only ? <small>共享 · 只读</small> : <button className="primary">保存执行结果</button>}
          </form>
          <Notice>
            仅记录实际发表结果。生成文案、上传视频或暂存草稿，都不等同于发表。
          </Notice>
        </Modal>
      )}
    </>
  );
}
