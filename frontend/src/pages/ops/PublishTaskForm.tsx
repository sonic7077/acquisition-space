import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, post } from "../../api";
import { Field, Modal, Notice, getError } from "../../components/ui";
import LocalNodeDeployBanner from "../../components/LocalNodeDeployBanner";
import AccountNameWithLogin from "../../components/AccountNameWithLogin";
import { useAccountHealth } from "../../components/AccountHealthContext";
import { type Ctx, useRows } from "../../context";
import { publishDraftLabel } from "../publishDraftLabel";
import PublishOptionsFields, {
  beijingDateTimeAfter,
  buildMergedPlatformOptions,
  defaultStructuredOptionsForPlatform,
  parseTagsInput,
  sanitizeChannelsShortTitle,
  validateChannelsShortTitle,
  type ScheduleContentInfo,
} from "../../components/PublishOptionsFields";

type ScheduleAccount = {
  id: string;
  nickname: string;
  vendor_uid?: string;
  platform?: string;
  platform_name?: string;
  node_name: string;
  login_status?: string;
  availability_status?: string;
  availability_reason?: string;
  can_operate_node?: boolean;
  wechat_configured?: boolean;
  wechat_certified?: boolean;
  wechat_author?: string;
  wechat_need_open_comment?: boolean;
  is_default_personal?: boolean;
};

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
  const drafts = useRows("/drafts/options", c.version).filter(
    draft => draft.approved_version === draft.version && !draft.read_only &&
      (!calendar || draft.skill !== "moments-writer"),
  );
  const [requestedDraftId, setDraftId] = useState(initialDraftId);
  const [platformChoice, setPlatform] = useState("");
  const [accountId, setAccountId] = useState("");
  const [manualAccount, setManualAccount] = useState("");
  const [action, setAction] = useState("auto_publish");
  const [plannedTime, setPlannedTime] = useState(() => initialTime || beijingDateTimeAfter(1));
  const [timeConfirmed, setTimeConfirmed] = useState(Boolean(initialTime));
  const plannedInputRef = useRef<HTMLInputElement | null>(null);
  const [contentType, setContentType] = useState<"video" | "pics" | "wechat_draft">("video");
  const [tagsText, setTagsText] = useState("");
  const [commentText, setCommentText] = useState("");
  const [structuredOptions, setStructuredOptions] = useState<Record<string, any>>({});
  const [contentResult, setContentResult] = useState<{ draftId: string; content?: ScheduleContentInfo; error?: string } | null>(null);
  const [accountResult, setAccountResult] = useState<{ query: string; accounts: ScheduleAccount[]; error?: string } | null>(null);
  const [accountReloadNonce, setAccountReloadNonce] = useState(0);
  const [saveError, setSaveError] = useState("");
  const [saving, setSaving] = useState(false);
  const { getAccountHealth } = useAccountHealth();

  const selectedDraft = drafts.find((d) => d.id === requestedDraftId);
  const draftId = selectedDraft?.id || "";
  const skill = selectedDraft?.skill;
  const platform = platformChoice || (skill === "gzh-writer" ? "公众号"
    : skill === "tietu-writer" ? "小红书" : skill === "moments-writer" ? "朋友圈" : "抖音");
  const content = contentResult?.draftId === draftId ? contentResult : null;
  const hasVideo = Boolean(content?.content?.video);
  const imageCount = (content?.content?.image_metas || content?.content?.images || []).length;
  const supportsAutoPics = platform === "抖音" || platform === "小红书";
  const canManual = !calendar && (skill === "tietu-writer" || skill === "moments-writer");
  const forcedManual =
    platform === "朋友圈" ||
    (canManual && !supportsAutoPics && platform !== "公众号" && content?.content != null && !hasVideo);
  const manual = forcedManual || (canManual && action === "manual");
  const query = draftId && !manual ? new URLSearchParams({ platform, include_expired: "true" }).toString() : "";
  const result = query && accountResult?.query === query ? accountResult : null;
  const accounts = result?.accounts ?? [];
  const isAccountExpired = (a?: ScheduleAccount | null) => {
    if (!a) return false;
    const live = getAccountHealth(a.id, { platform: a.platform, platformName: a.platform_name || platform, nickname: a.nickname });
    const avail = live?.availability_status || a.availability_status || "ready";
    return avail === "platform_expired";
  };
  const selectedAccount = accounts.find((a) => a.id === accountId);
  const selectedAccountExpired = isAccountExpired(selectedAccount);
  const expiredAccountsInPlatform = accounts.filter((a) => isAccountExpired(a));
  const wechat = !manual && platform === "公众号";
  const wechatCertified = Boolean(selectedAccount?.wechat_certified && selectedAccount?.wechat_configured);
  const effectiveContentType: "video" | "pics" | "wechat_draft" = wechat
    ? "wechat_draft"
    : supportsAutoPics
      ? (contentType === "wechat_draft"
          ? (hasVideo ? "video" : "pics")
          : contentType)
      : "video";
  const effectiveAction = manual
    ? "manual"
    : wechat
      ? (action === "auto_publish" && !wechatCertified ? "immediate_draft" : action === "manual" ? "immediate_draft" : action)
      : (action === "manual" ? "auto_publish" : action);
  const immediate = effectiveAction === "immediate_draft";
  const formal = effectiveAction === "auto_publish";
  const hasLocalWxImage = Boolean((content?.content?.image_metas || []).some((m) => m.storage_mode === "local_path"));
  const wechatArticleType: "news" | "newspic" =
    structuredOptions.article_type === "newspic"
      ? "newspic"
      : structuredOptions.article_type === "news"
        ? "news"
        : content?.content?.wechat_layout?.article_type === "newspic"
          ? "newspic"
          : content?.content?.wechat_layout?.article_type === "news"
            ? "news"
            : skill === "tietu-writer"
              ? "newspic"
              : "news";
  const mediaReady = Boolean(
    content?.content && (
      manual
        ? (imageCount > 0 || hasVideo)
        : wechat
          ? (
              content.content.cover_meta?.storage_mode !== "local_path" &&
              !hasLocalWxImage &&
              (wechatArticleType !== "newspic" || imageCount > 0)
            )
          : effectiveContentType === "pics"
            ? imageCount > 0
            : hasVideo
    ),
  );
  const extraWechatDrafts = wechat
    ? drafts
        .filter((d) => d.id !== draftId && (d.skill === "gzh-writer" || d.skill === "tietu-writer"))
        .map((d) => ({ id: d.id, title: publishDraftLabel(d), skill: d.skill }))
    : [];
  const canCreate = !saving && Boolean((immediate || plannedTime) && mediaReady && (
    manual ? manualAccount.trim() : (accounts.some((a) => a.id === accountId) && !selectedAccountExpired)
  ));

  useEffect(() => {
    if (!draftId) return;
    if (platform === "公众号") {
      setContentType("wechat_draft");
      setAction((prev) => (prev === "auto_publish" || prev === "manual" ? "immediate_draft" : prev));
    } else if (platform === "朋友圈") {
      setAction("manual");
    } else if (platform === "抖音" || platform === "小红书") {
      setAction((prev) => (prev === "manual" ? "auto_publish" : prev));
      if (skill === "tietu-writer" || skill === "gzh-writer") {
        setContentType("pics");
      }
    } else {
      setContentType("video");
    }
    const defs = defaultStructuredOptionsForPlatform(platform);
    if (Object.keys(defs).length > 0) {
      setStructuredOptions((prev) => {
        const next = { ...prev };
        let changed = false;
        for (const [k, v] of Object.entries(defs)) {
          if (next[k] === undefined || next[k] === "") {
            next[k] = v;
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    }
  }, [draftId, platform, skill]);

  useEffect(() => {
    if (!immediate && !plannedTime) {
      setPlannedTime(beijingDateTimeAfter(1));
      setTimeConfirmed(false);
    }
  }, [immediate, plannedTime]);

  useEffect(() => {
    if (!draftId) return;
    const controller = new AbortController();
    api<ScheduleContentInfo>(`/schedules/content-options?draft_id=${encodeURIComponent(draftId)}`, { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) {
          setContentResult({ draftId, content: value });
          const autoTags = Array.isArray(value.tags) ? value.tags.filter(Boolean).slice(0, 10) : [];
          setTagsText(autoTags.join(" "));
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) setContentResult({ draftId, error: getError(error) });
      });
    return () => controller.abort();
  }, [draftId]);

  useEffect(() => {
    const info = content?.content;
    if (!info || platform === "朋友圈") return;
    if (platform === "公众号") {
      const nextArt: "news" | "newspic" =
        info.wechat_layout?.article_type === "newspic"
          ? "newspic"
          : info.wechat_layout?.article_type === "news"
            ? "news"
            : skill === "tietu-writer"
              ? "newspic"
              : "news";
      setStructuredOptions((prev) => (prev.article_type ? prev : { ...prev, article_type: nextArt }));
      return;
    }
    if (platform === "抖音" || platform === "小红书") {
      const hasImgs = Boolean(info.image_metas?.length || info.images?.length);
      const nextType = info.video
        ? "video"
        : ((hasImgs || skill === "tietu-writer" || skill === "gzh-writer") ? "pics" : "video");
      setContentType(nextType);
    } else {
      setContentType("video");
    }
    if (platform === "视频号" && info.title) {
      const cleanedShort = sanitizeChannelsShortTitle(info.title);
      if (cleanedShort) {
        setStructuredOptions((prev) =>
          prev.CAT_shortTitle ? prev : { ...prev, CAT_shortTitle: cleanedShort },
        );
      }
    }
  }, [draftId, content?.content, platform, skill]);

  useEffect(() => {
    if (!query) return;
    const controller = new AbortController();
    api<ScheduleAccount[]>(`/ops/schedule-accounts?${query}`, { signal: controller.signal })
      .then((available) => {
        if (controller.signal.aborted) return;
        setAccountResult({ query, accounts: available });
        if (defaultAccountId && available.some(a => a.id === defaultAccountId)) {
          setAccountId(current => current || defaultAccountId);
        } else if (platform === "公众号") {
          const defPersonal = available.find((a) => a.is_default_personal);
          if (defPersonal) setAccountId(current => current || defPersonal.id);
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) setAccountResult({ query, accounts: [], error: getError(error) });
      });
    return () => controller.abort();
  }, [query, defaultAccountId, platform, accountReloadNonce, c.version]);

  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!canCreate) return;
    const plannedAt = immediate ? new Date().toISOString() : plannedTime + "+08:00";
    if (!immediate && new Date(plannedAt).getTime() <= Date.now()) {
      setSaveError("计划时间需晚于当前时间，可点击时间右侧「+1分钟」重新设置");
      return;
    }
    if (!manual && platform === "视频号") {
      const stErr = validateChannelsShortTitle(String(structuredOptions.CAT_shortTitle || ""));
      if (stErr) {
        setSaveError(`视频号短标题格式有误：${stErr}`);
        return;
      }
    }
    const wechatOpts: Record<string, any> = {};
    if (wechat) {
      wechatOpts.article_type = wechatArticleType;
      if (structuredOptions.author?.trim()) wechatOpts.author = structuredOptions.author.trim();
      if (wechatArticleType === "news") {
        if (structuredOptions.digest?.trim()) wechatOpts.digest = structuredOptions.digest.trim();
        if (structuredOptions.content_source_url?.trim()) wechatOpts.content_source_url = structuredOptions.content_source_url.trim();
        const extraIds = Array.isArray(structuredOptions.extra_draft_ids)
          ? structuredOptions.extra_draft_ids.filter((x: unknown): x is string => typeof x === "string" && Boolean(x.trim())).slice(0, 7)
          : [];
        if (extraIds.length > 0) wechatOpts.extra_draft_ids = extraIds;
      }
      if (structuredOptions.need_open_comment !== undefined) {
        wechatOpts.need_open_comment = Boolean(structuredOptions.need_open_comment);
        if (structuredOptions.need_open_comment && structuredOptions.only_fans_can_comment !== undefined) {
          wechatOpts.only_fans_can_comment = Boolean(structuredOptions.only_fans_can_comment);
        }
      }
    }
    const mergedOpts = manual
      ? { ok: true as const, value: {} }
      : wechat
        ? { ok: true as const, value: wechatOpts }
        : buildMergedPlatformOptions(structuredOptions, "");
    if (!mergedOpts.ok) {
      setSaveError(mergedOpts.error);
      return;
    }
    const tags = parseTagsInput(tagsText);
    const comment = commentText.trim() || null;

    setSaving(true);
    setSaveError("");
    try {
      await c.run(async () => {
        try {
          const schedule = await post("/schedules", {
            draft_id: draftId,
            draft_version: content?.content?.version,
            platform,
            planned_at: plannedAt,
            ...(manual ? { mode: "manual", account: manualAccount.trim() } : {
              account_id: accountId,
              mode: formal ? "publish" : "draft",
              content_type: effectiveContentType,
              schedule_mode: effectiveAction,
              schedule_owner: "server",
              platform_options: mergedOpts.value,
              ...(tags.length ? { tags } : {}),
              ...(comment ? { comment } : {}),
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
        {!manual && !wechat && (
          <LocalNodeDeployBanner ctx={c} scene="自动发布、定时发布与推送草稿箱" compact />
        )}
        <Field label="当前批准稿件">
          <select name="draft_id" required value={draftId} disabled={saving} onChange={(e) => {
            setPlatform("");
            setAction("auto_publish");
            setContentResult(null);
            setDraftId(e.target.value);
            setAccountId("");
            setManualAccount("");
            setTagsText("");
            setStructuredOptions({});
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
            const nextPlat = e.target.value;
            setAccountResult(null);
            setPlatform(nextPlat);
            setAccountId("");
            setManualAccount("");
            setStructuredOptions(defaultStructuredOptionsForPlatform(nextPlat, content?.content?.title || ""));
            if (nextPlat === "公众号") {
              setContentType("wechat_draft");
              setAction("immediate_draft");
            } else if (nextPlat === "朋友圈") {
              setAction("manual");
            } else if (nextPlat === "抖音" || nextPlat === "小红书") {
              if (action === "manual") setAction("auto_publish");
              setContentType(hasVideo ? "video" : ((imageCount > 0 || skill === "tietu-writer" || skill === "gzh-writer") ? "pics" : "video"));
            } else {
              setContentType("video");
            }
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
            <option value="">{!query ? "请先选择稿件" : !result ? "正在加载业务账号…" : "请选择业务账号"}</option>
            {accounts.map((a) => {
              const expired = isAccountExpired(a);
              const suffix = wechat
                ? [
                    a.is_default_personal ? "默认个人号" : "",
                    a.wechat_configured
                      ? (a.wechat_certified ? "官方API · 已认证可发表" : "官方API · 推草稿箱")
                      : "未配置API密钥",
                  ].filter(Boolean).join(" · ")
                : expired
                  ? "未登录 · 请点击下方登录角标"
                  : a.node_name;
              return (
                <option key={a.id} value={a.id}>
                  {expired ? "⚠ " : ""}{a.nickname || "未命名账号"}{suffix ? ` · ${suffix}` : ""}
                </option>
              );
            })}
          </select>
          {!wechat && expiredAccountsInPlatform.length > 0 && (
            <div className="acc-select-relogin-strip">
              <span>{selectedAccountExpired ? "所选账号未登录，请扫码后继续发布：" : "该平台有未登录账号，可原地登录："}</span>
              {(selectedAccountExpired && selectedAccount ? [selectedAccount] : expiredAccountsInPlatform).map((acc) => (
                <AccountNameWithLogin
                  key={acc.id}
                  accountId={acc.id}
                  nickname={acc.nickname}
                  platform={acc.platform}
                  platformName={acc.platform_name || platform}
                  loginStatus={acc.login_status}
                  availabilityStatus="platform_expired"
                  canOperateNode={acc.can_operate_node !== false}
                  variant="pill"
                  onReloginSuccess={() => {
                    setAccountId(acc.id);
                    setAccountReloadNonce((n) => n + 1);
                  }}
                />
              ))}
            </div>
          )}
        </Field>}
        {wechat && selectedAccount && !selectedAccount.wechat_configured && (
          <Notice>
            当前公众号尚未配置 AppID / AppSecret，推送时仅生成本地占位记录。请前往
            {c.me.role === "admin" ? "「运营 → 账号与授权」或「管理 → 系统设置 → 微信公众号」" : "「管理 → 个人配置 → 微信公众号」"}
            填写密钥并测试连通。
            {c.me.role !== "admin" && (
              <>
                {" "}
                <button type="button" className="text-button" onClick={() => { close(); c.go("my-settings"); }}>
                  去配置我的公众号
                </button>
              </>
            )}
          </Notice>
        )}
        {result?.error && <p className="error-text" role="alert">{result.error}</p>}
        {result && !result.error && !accounts.length && (
          <Notice>
            {wechat ? (
              c.me.role === "admin" ? (
                "尚未接入公众号账号。请前往「运营 → 账号与授权」点击「接入公众号（官方API）」添加公众号。"
              ) : (
                <>
                  尚未配置个人微信公众号。请前往左侧「管理 → 个人配置」填写你的 AppID / AppSecret，保存后即可直接选用。{" "}
                  <button type="button" className="text-button" onClick={() => { close(); c.go("my-settings"); }}>
                    去配置我的公众号
                  </button>
                </>
              )
            ) : (
              <>
                没有可用的{platform}账号。请在「运营 → 账号与授权」检查是否已授权并同步账号。
                {canManual && (
                  <>
                    {" "}
                    <button type="button" className="text-button" onClick={() => { setAction("manual"); setSaveError(""); }}>
                      切换为人工发布
                    </button>
                  </>
                )}
              </>
            )}
          </Notice>
        )}
        {draftId && !content && <p className="muted" role="status">正在读取稿件和媒体…</p>}
        {content?.error && <p className="error-text" role="alert">{content.error}</p>}
        {content?.content && <>
          <Field label="发布标题"><input value={content.content.title} readOnly /></Field>
          {!wechat && !manual && <>
            <Field label="发布简述">
              <textarea value={content.content.publish_copy} readOnly rows={3} placeholder="未填写发布简述" />
            </Field>
            {effectiveContentType === "video" && (
              <p>视频 {content.content.video || "缺少当前批准版本的视频"} · 封面 {content.content.cover || "未上传"}</p>
            )}
          </>}
          {Boolean(content.content.images?.length) && (manual || (!wechat && effectiveContentType === "video")) && (
            <p>配图 {(content.content.images || []).map((x) => (typeof x === "string" ? x : x.filename)).join("、")}</p>
          )}
          {manual && content.content.video && <p>视频 {content.content.video}</p>}
        </>}
        {!manual && (
          <PublishOptionsFields
            platform={platform}
            content={content?.content}
            contentType={effectiveContentType}
            onContentTypeChange={setContentType}
            tagsText={tagsText}
            onTagsTextChange={setTagsText}
            commentText={commentText}
            onCommentTextChange={setCommentText}
            structuredOptions={structuredOptions}
            onStructuredOptionsChange={setStructuredOptions}
            extraWechatDrafts={extraWechatDrafts}
            disabled={saving}
          />
        )}
        <Field label="执行方式">
          <select value={effectiveAction} disabled={saving || forcedManual} onChange={(e) => {
            const nextAct = e.target.value;
            setAction(nextAct);
            if (nextAct === "auto_publish") {
              const curMs = plannedTime ? new Date(plannedTime + "+08:00").getTime() : 0;
              if (!curMs || curMs <= Date.now() + 30_000) {
                setPlannedTime(beijingDateTimeAfter(1));
                setTimeConfirmed(false);
              }
            }
            setSaveError("");
          }}>
            {forcedManual ? (
              <option value="manual">人工发布</option>
            ) : platform === "公众号" ? (
              <>
                <option value="immediate_draft">立即推送公众号草稿箱</option>
                <option value="scheduled_draft">定时推送公众号草稿箱</option>
                <option value="auto_publish" disabled={!wechatCertified}>
                  {wechatCertified ? "定时自动正式发表（已认证公众号）" : "定时自动正式发表（需已认证且已配置公众号 API）"}
                </option>
                {canManual && <option value="manual">人工发布（手动录入账号）</option>}
              </>
            ) : (
              <>
                <option value="auto_publish">正式发布</option>
                <option value="scheduled_draft">定时推送草稿箱</option>
                <option value="immediate_draft">立即推送草稿箱</option>
                {canManual && <option value="manual">人工发布（无需绑定账号）</option>}
              </>
            )}
          </select>
        </Field>
        {!immediate && <Field label="计划时间（北京时间）">
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <input
              ref={plannedInputRef}
              type="datetime-local"
              required
              value={plannedTime}
              disabled={saving}
              style={{ flex: 1, minWidth: 210 }}
              onChange={(e) => {
                setPlannedTime(e.target.value);
                setTimeConfirmed(false);
                setSaveError("");
              }}
            />
            <button
              type="button"
              disabled={saving}
              style={{ whiteSpace: "nowrap" }}
              onClick={() => {
                setPlannedTime(beijingDateTimeAfter(1));
                setTimeConfirmed(true);
                setSaveError("");
                plannedInputRef.current?.blur();
              }}
            >
              1分钟后
            </button>
            <button
              type="button"
              className={timeConfirmed ? "" : "primary"}
              disabled={saving || !plannedTime}
              style={{ whiteSpace: "nowrap" }}
              onClick={() => {
                const chosenMs = plannedTime ? new Date(plannedTime + "+08:00").getTime() : 0;
                if (!chosenMs || chosenMs <= Date.now()) {
                  setPlannedTime(beijingDateTimeAfter(1));
                  setTimeConfirmed(true);
                  setSaveError("");
                } else {
                  setTimeConfirmed(true);
                  setSaveError("");
                }
                plannedInputRef.current?.blur();
              }}
            >
              {timeConfirmed ? "已确认时间" : "确认时间"}
            </button>
          </div>
          {formal && !wechat && timeConfirmed && plannedTime && (
            <small style={{ display: "block", marginTop: 4, color: "#0f766e" }}>
              ✓ 已确认计划时间：{plannedTime.replace("T", " ")}（北京时间）
            </small>
          )}
        </Field>}
        {(() => {
          const noticeText =
            forcedManual && platform !== "朋友圈"
              ? `${platform}暂不支持自动图文发布，已自动切换为人工发布（如需自动图文发布，可将平台切换为「小红书」或「抖音」）。`
              : manual
                ? "创建后可在发布任务查看正文和媒体。请在平台发表后登记凭证。"
                : wechat
                  ? (formal
                    ? "服务端将在计划时间通过微信官方 API 自动上传封面与正文插图，并提交正式发表（freepublish），完成后自动回填文章链接。"
                    : immediate
                      ? "创建后服务端将立即通过微信官方 API 推送图文到公众号草稿箱（含封面与正文插图）；认证号可在发布任务中一键转正式发表。"
                      : "服务端将在计划时间自动把图文推送到公众号草稿箱（含封面与正文插图）。")
                  : immediate
                    ? "创建后，后台会推送草稿箱。"
                    : !formal
                      ? "到计划时间推送草稿箱。"
                      : "";
          return noticeText ? <Notice>{noticeText}</Notice> : null;
        })()}
        {saveError && <p className="error-text" role="alert">{saveError}</p>}
        <div className="modal-actions">
          <button className="primary" disabled={!canCreate}>{saving ? "创建中…" : "创建发布任务"}</button>
        </div>
      </form>
    </Modal>
  );
}
