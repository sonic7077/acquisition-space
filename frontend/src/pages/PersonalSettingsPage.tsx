import { useEffect, useRef, useState, type CSSProperties, type FormEvent } from "react";
import { ChevronRight, ShieldCheck, Send, Eye, EyeOff, KeyRound, Mic, Volume2, Trash2, Check, Pencil, Loader2, HelpCircle, ExternalLink, Video } from "lucide-react";
import { api, post, patch, type Row } from "../api";
import { Badge, Card, Field, Notice, fmt, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import AccountNameWithLogin from "../components/AccountNameWithLogin";
import type { Ctx } from "../context";

type PersonalTab = "wechat" | "voice" | "chanjing" | "password";
type PersonalChanjingPerson = {
  id: string;
  name: string;
  ready: boolean;
  status?: number;
  reason?: string;
};
type PersonalChanjingBinding = Pick<PersonalChanjingPerson, "id" | "name">;
type PersonalChanjingConfig = {
  app_id: string;
  secret_key_configured: boolean;
  enabled: boolean;
};
type PersonalChanjingState = {
  personal_config: PersonalChanjingConfig;
  credential_source: "personal" | "system" | "none";
  system_ready: boolean;
  runtime_ready: boolean;
  person: PersonalChanjingBinding | null;
};
type PersonalVoice = {
  id: string;
  voice_id: string;
  voice_name: string;
  is_default: boolean;
  source?: string;
  credential_scope?: "personal" | "system";
  created_at?: string | null;
  updated_at?: string | null;
};
type PersonalMiniMaxConfig = {
  base_url: string;
  api_key_configured: boolean;
  group_id: string;
  model: string;
  voice_id: string;
  voice_name: string;
  enabled: boolean;
};
type PersonalVoiceState = {
  service_ready: boolean;
  credential_source?: "personal" | "system" | "none";
  system_service_ready?: boolean;
  enabled: boolean;
  model: string;
  max_voices: number;
  personal_config?: PersonalMiniMaxConfig;
  voices: PersonalVoice[];
  default_voice: PersonalVoice | null;
};
type CloudClonedVoice = { voice_id: string; voice_name: string };

const MINIMAX_MODELS = [
  ["speech-2.8-hd", "高拟真标准版（推荐）"],
  ["speech-2.8-turbo", "极速低延迟版"],
  ["speech-02-hd", "经典高拟真版"],
  ["speech-02-turbo", "经典极速版"],
  ["speech-2.6-hd", "标准版 2.6"],
  ["speech-2.6-turbo", "极速版 2.6"],
] as const;

const MAX_CLONE_BYTES = 20 * 1024 * 1024;
export const PERSONAL_SETTINGS_TAB_KEY = "acq.personal_settings_tab";

function consumeInitialPersonalTab(): PersonalTab {
  try {
    const wanted = window.sessionStorage.getItem(PERSONAL_SETTINGS_TAB_KEY);
    if (wanted) window.sessionStorage.removeItem(PERSONAL_SETTINGS_TAB_KEY);
    if (wanted === "voice" || wanted === "chanjing" || wanted === "password" || wanted === "wechat") return wanted;
  } catch {
    // ignore storage errors
  }
  return "wechat";
}

export default function PersonalSettingsPage(c: Ctx) {
  const [tab, setTab] = useState<PersonalTab>(consumeInitialPersonalTab);
  const [cfg, setCfg] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const [checkMsg, setCheckMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [loadError, setLoadError] = useState("");

  // Personal voice clone state
  const [voiceState, setVoiceState] = useState<PersonalVoiceState | null>(null);
  const [voiceLoadError, setVoiceLoadError] = useState("");
  const [voiceCfgBusy, setVoiceCfgBusy] = useState(false);
  const [voiceCheckBusy, setVoiceCheckBusy] = useState(false);
  const [voiceCheckMsg, setVoiceCheckMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [cloudVoices, setCloudVoices] = useState<CloudClonedVoice[]>([]);
  const [voiceSample, setVoiceSample] = useState<File | undefined>(undefined);
  const [voiceLocalPreview, setVoiceLocalPreview] = useState("");
  const [voiceName, setVoiceName] = useState("");
  const [customVoiceId, setCustomVoiceId] = useState("");
  const [voiceAuthorized, setVoiceAuthorized] = useState(false);
  const [voiceCloning, setVoiceCloning] = useState(false);
  const [voiceActionBusyId, setVoiceActionBusyId] = useState("");
  const [voiceMsg, setVoiceMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [renamingId, setRenamingId] = useState("");
  const [renameDraft, setRenameDraft] = useState("");
  const [auditioningId, setAuditioningId] = useState("");
  const [auditionAudio, setAuditionAudio] = useState<{ id: string; name: string; url: string } | null>(null);
  const voiceFileInputRef = useRef<HTMLInputElement>(null);

  // Personal Chanjing digital human state
  const [chanjingState, setChanjingState] = useState<PersonalChanjingState | null>(null);
  const [chanjingLoadError, setChanjingLoadError] = useState("");
  const [chanjingBusy, setChanjingBusy] = useState(false);
  const [chanjingCheckBusy, setChanjingCheckBusy] = useState(false);
  const [chanjingCheckMsg, setChanjingCheckMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [chanjingPeople, setChanjingPeople] = useState<PersonalChanjingPerson[] | undefined>(undefined);
  const [chanjingPage, setChanjingPage] = useState(1);
  const [chanjingHasMore, setChanjingHasMore] = useState(false);
  const [chanjingSelected, setChanjingSelected] = useState("");
  const [chanjingConfirmed, setChanjingConfirmed] = useState(false);
  const [chanjingPersonBusy, setChanjingPersonBusy] = useState(false);
  const [chanjingPersonMsg, setChanjingPersonMsg] = useState<{ text: string; error?: boolean } | null>(null);

  // Password form state
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showCurrent, setShowCurrent] = useState(false);
  const [showNew, setShowNew] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [pwBusy, setPwBusy] = useState(false);
  const [pwMsg, setPwMsg] = useState<{ text: string; error?: boolean } | null>(null);

  function load() {
    api<Row>("/my/wechat-settings")
      .then((res) => {
        setCfg(res);
        setLoadError("");
      })
      .catch((err) => setLoadError(getError(err)));
  }

  function loadVoiceState() {
    api<PersonalVoiceState>("/my/voice-clone", { cache: "no-store" })
      .then((res) => {
        setVoiceState(res);
        setVoiceLoadError("");
      })
      .catch((err) => setVoiceLoadError(getError(err)));
  }

  function loadChanjingState() {
    api<PersonalChanjingState>("/my/chanjing-settings", { cache: "no-store" })
      .then((res) => {
        setChanjingState(res);
        setChanjingLoadError("");
      })
      .catch((err) => setChanjingLoadError(getError(err)));
  }

  useEffect(() => {
    load();
    loadVoiceState();
    loadChanjingState();
  }, [c.version]);

  useEffect(() => {
    if (!voiceSample) {
      setVoiceLocalPreview("");
      return;
    }
    const url = URL.createObjectURL(voiceSample);
    setVoiceLocalPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [voiceSample]);

  useEffect(() => {
    return () => {
      if (auditionAudio?.url) URL.revokeObjectURL(auditionAudio.url);
    };
  }, [auditionAudio]);

  async function submitPersonalVoiceSettings(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setVoiceCfgBusy(true);
    setVoiceCheckMsg(null);
    const form = e.currentTarget;
    const f = new FormData(form);
    const payload: Row = {
      base_url: String(f.get("base_url") || "").trim(),
      group_id: String(f.get("group_id") || "").trim(),
      model: String(f.get("model") || "speech-2.8-hd").trim(),
      voice_id: String(f.get("voice_id") || "").trim(),
      voice_name: String(f.get("voice_name") || "").trim(),
      enabled: f.get("enabled") === "on",
    };
    const apiKey = String(f.get("api_key") || "").trim();
    if (apiKey) payload.api_key = apiKey;

    try {
      const saved = await c.run(async () => {
        const res = await api<PersonalVoiceState>("/my/voice-clone/settings", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        setVoiceState(res);
        return res;
      }, "个人音频与声音克隆配置已保存（仅当前账号独立生效）");
      if (saved) form.reset();
    } finally {
      setVoiceCfgBusy(false);
    }
  }

  async function clearPersonalVoiceSecret() {
    if (!window.confirm("确定清除你的个人音频 API Key 吗？清除后不再使用个人密钥，可重新填写或复用平台音频服务。")) return;
    setVoiceCfgBusy(true);
    setVoiceCheckMsg(null);
    try {
      await c.run(async () => {
        const res = await api<PersonalVoiceState>("/my/voice-clone/secret", { method: "DELETE" });
        setVoiceState(res);
        setCloudVoices([]);
        return res;
      }, "已清除个人音频服务 API Key");
    } finally {
      setVoiceCfgBusy(false);
    }
  }

  async function checkPersonalVoiceConnection() {
    setVoiceCheckBusy(true);
    setVoiceCheckMsg({ text: "正在验证你的个人音频 API Key 并读取云端已有音色…" });
    try {
      const res = await post("/my/voice-clone/check", {}) as { ok: boolean; cloned_voices?: CloudClonedVoice[] };
      const list = Array.isArray(res?.cloned_voices) ? res.cloned_voices : [];
      setCloudVoices(list);
      setVoiceCheckMsg({
        text: list.length
          ? `个人音频服务连接正常，从你的账号共读取到 ${list.length} 个云端可用音色（点击可一键绑定）。`
          : "个人音频服务连接正常，当前账号尚未创建云端克隆音色（可在下方上传录音一键克隆）。",
      });
    } catch (err) {
      setVoiceCheckMsg({ text: getError(err), error: true });
    } finally {
      setVoiceCheckBusy(false);
    }
  }

  async function bindCloudVoice(item: CloudClonedVoice) {
    setVoiceCfgBusy(true);
    try {
      await c.run(async () => {
        const res = await api<PersonalVoiceState>("/my/voice-clone/settings", {
          method: "PUT",
          body: JSON.stringify({
            voice_id: item.voice_id,
            voice_name: item.voice_name,
          }),
        });
        setVoiceState(res);
        return res;
      }, `已绑定为我的默认克隆声音：${item.voice_name}`);
    } finally {
      setVoiceCfgBusy(false);
    }
  }

  async function submitVoiceClone(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!voiceSample || !voiceAuthorized || voiceCloning) return;
    setVoiceCloning(true);
    setVoiceMsg(null);
    try {
      const form = new FormData();
      form.append("reference_audio", voiceSample);
      form.append("authorized", "true");
      if (voiceName.trim()) form.append("voice_name", voiceName.trim());
      if (customVoiceId.trim()) form.append("voice_id", customVoiceId.trim());
      const created = await api<PersonalVoice>("/my/voice-clone", { method: "POST", body: form });
      setVoiceSample(undefined);
      setVoiceName("");
      setCustomVoiceId("");
      setVoiceAuthorized(false);
      if (voiceFileInputRef.current) voiceFileInputRef.current.value = "";
      const okText = `个人声音「${created.voice_name}」已克隆成功并设为你的默认配音，仅本人可见与使用`;
      setVoiceMsg({ text: okText });
      c.notify(okText);
      loadVoiceState();
    } catch (err) {
      setVoiceMsg({ text: getError(err), error: true });
    } finally {
      setVoiceCloning(false);
    }
  }

  async function setDefaultVoice(item: PersonalVoice) {
    setVoiceActionBusyId(item.id);
    setVoiceMsg(null);
    try {
      await patch(`/my/voice-clone/${item.id}`, { is_default: true });
      setVoiceMsg({ text: `已将「${item.voice_name}」设为默认个人声音` });
      c.notify(`已设为默认声音：${item.voice_name}`);
      loadVoiceState();
    } catch (err) {
      setVoiceMsg({ text: getError(err), error: true });
    } finally {
      setVoiceActionBusyId("");
    }
  }

  async function saveRenameVoice(item: PersonalVoice) {
    const cleaned = renameDraft.trim();
    if (!cleaned) {
      setVoiceMsg({ text: "音色名称不能为空", error: true });
      return;
    }
    setVoiceActionBusyId(item.id);
    setVoiceMsg(null);
    try {
      await patch(`/my/voice-clone/${item.id}`, { voice_name: cleaned });
      setRenamingId("");
      setRenameDraft("");
      setVoiceMsg({ text: `音色名称已更新为「${cleaned}」` });
      loadVoiceState();
    } catch (err) {
      setVoiceMsg({ text: getError(err), error: true });
    } finally {
      setVoiceActionBusyId("");
    }
  }

  async function deleteVoice(item: PersonalVoice) {
    if (!window.confirm(`确定删除你的个人克隆音色「${item.voice_name}」吗？删除后需重新上传音频克隆。`)) return;
    setVoiceActionBusyId(item.id);
    setVoiceMsg(null);
    try {
      await api(`/my/voice-clone/${item.id}`, { method: "DELETE" });
      if (auditionAudio?.id === item.id) {
        URL.revokeObjectURL(auditionAudio.url);
        setAuditionAudio(null);
      }
      setVoiceMsg({ text: `已删除个人克隆音色「${item.voice_name}」` });
      c.notify(`已删除个人声音：${item.voice_name}`);
      loadVoiceState();
    } catch (err) {
      setVoiceMsg({ text: getError(err), error: true });
    } finally {
      setVoiceActionBusyId("");
    }
  }

  async function auditionVoice(item: PersonalVoice) {
    setAuditioningId(item.id);
    setVoiceMsg(null);
    try {
      const resp = await fetch(`/api/my/voice-clone/${encodeURIComponent(item.id)}/preview`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!resp.ok) {
        let msg = `试听生成失败（HTTP ${resp.status}）`;
        try {
          const errJson = await resp.json();
          if (errJson?.detail) msg = String(errJson.detail);
        } catch {
          // ignore
        }
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      setAuditionAudio((prev) => {
        if (prev?.url) URL.revokeObjectURL(prev.url);
        return { id: item.id, name: item.voice_name, url };
      });
    } catch (err) {
      setVoiceMsg({ text: getError(err), error: true });
    } finally {
      setAuditioningId("");
    }
  }

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setCheckMsg(null);
    const form = e.currentTarget;
    const f = new FormData(form);
    const payload: Row = {
      nickname: String(f.get("nickname") || "").trim(),
      app_id: String(f.get("app_id") || "").trim(),
      author: String(f.get("author") || "").trim(),
      enabled: f.get("enabled") === "on",
      enable_freepublish: f.get("enable_freepublish") === "on",
      need_open_comment: f.get("need_open_comment") === "on",
    };
    const secret = String(f.get("app_secret") || "").trim();
    if (secret) payload.app_secret = secret;

    try {
      const saved = await c.run(async () => {
        const res = await api<Row>("/my/wechat-settings", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        setCfg(res);
        return res;
      }, "个人微信公众号配置已保存，已自动同步为你的专属发布账号");
      if (saved) form.reset();
    } finally {
      setBusy(false);
    }
  }

  async function checkConnection() {
    setBusy(true);
    setCheckMsg({ text: "正在测试你的个人微信公众号 AppID / AppSecret 与草稿箱权限…" });
    try {
      const res = await post("/my/wechat-settings/check", {});
      setCheckMsg({
        text: `微信公众号接口连通正常（当前草稿箱已有 ${res?.draft_count ?? 0} 篇草稿）`,
      });
      load();
    } catch (err) {
      setCheckMsg({ text: getError(err), error: true });
      load();
    } finally {
      setBusy(false);
    }
  }

  async function clearSecret() {
    setBusy(true);
    setCheckMsg(null);
    try {
      await c.run(async () => {
        const res = await api<Row>("/my/wechat-settings/secret", { method: "DELETE" });
        setCfg(res);
        return res;
      }, "个人微信公众号密钥已清除");
    } finally {
      setBusy(false);
    }
  }

  async function submitPersonalChanjingSettings(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setChanjingBusy(true);
    setChanjingCheckMsg(null);
    const form = e.currentTarget;
    const f = new FormData(form);
    const payload: Row = {
      app_id: String(f.get("app_id") || "").trim(),
      enabled: f.get("enabled") === "on",
    };
    const secretKey = String(f.get("secret_key") || "").trim();
    if (secretKey) payload.secret_key = secretKey;

    try {
      const saved = await c.run(async () => {
        const res = await api<PersonalChanjingState>("/my/chanjing-settings", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        setChanjingState(res);
        setChanjingPeople(undefined);
        setChanjingSelected("");
        setChanjingConfirmed(false);
        return res;
      }, "个人禅境数字人配置已保存（仅当前账号独立生效）");
      if (saved) form.reset();
    } finally {
      setChanjingBusy(false);
    }
  }

  async function clearPersonalChanjingSecret() {
    if (!window.confirm("确定清除你的个人禅境 Secret Key 吗？清除后将不再使用个人凭证，可重新填写或复用平台数字人服务。")) return;
    setChanjingBusy(true);
    setChanjingCheckMsg(null);
    try {
      await c.run(async () => {
        const res = await api<PersonalChanjingState>("/my/chanjing-settings/secret", { method: "DELETE" });
        setChanjingState(res);
        setChanjingPeople(undefined);
        setChanjingSelected("");
        setChanjingConfirmed(false);
        return res;
      }, "已清除个人禅境数字人密钥");
    } finally {
      setChanjingBusy(false);
    }
  }

  async function checkPersonalChanjingConnection() {
    setChanjingCheckBusy(true);
    setChanjingCheckMsg({ text: "正在验证你的个人禅境 App ID 与 Secret Key 连通性…" });
    try {
      await post("/my/chanjing-settings/check", {});
      setChanjingCheckMsg({ text: "个人禅境开放平台接口连通正常，凭证有效。" });
    } catch (err) {
      setChanjingCheckMsg({ text: getError(err), error: true });
    } finally {
      setChanjingCheckBusy(false);
    }
  }

  async function loadMyChanjingPeople(page: number) {
    setChanjingPersonBusy(true);
    setChanjingPersonMsg(null);
    try {
      const result = await api<{ people: PersonalChanjingPerson[]; has_more: boolean }>(
        `/my/chanjing-settings/person/catalog?page=${page}`,
        { cache: "no-store" },
      );
      setChanjingPeople(result.people);
      setChanjingSelected("");
      setChanjingConfirmed(false);
      setChanjingPage(page);
      setChanjingHasMore(result.has_more);
    } catch (err) {
      setChanjingPersonMsg({ text: getError(err), error: true });
    } finally {
      setChanjingPersonBusy(false);
    }
  }

  async function saveMyChanjingPerson(method: "PUT" | "DELETE") {
    setChanjingPersonBusy(true);
    setChanjingPersonMsg(null);
    try {
      const result = await api<{ person: PersonalChanjingBinding | null }>("/my/chanjing-settings/person", {
        method,
        ...(method === "PUT" ? { body: JSON.stringify({ person_id: chanjingSelected, confirmed: chanjingConfirmed }) } : {}),
      });
      setChanjingState((prev) => (prev ? { ...prev, person: result.person } : prev));
      setChanjingConfirmed(false);
      const okText = method === "PUT"
        ? `已绑定本人数字人形象：${result.person?.name || ""}`
        : "已解除本人数字人形象绑定";
      setChanjingPersonMsg({ text: okText });
      c.notify(okText);
    } catch (err) {
      setChanjingPersonMsg({ text: getError(err), error: true });
    } finally {
      setChanjingPersonBusy(false);
    }
  }

  async function submitPassword(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setPwMsg(null);

    if (!currentPassword) {
      setPwMsg({ text: "请输入当前登录密码", error: true });
      return;
    }
    if (newPassword.length < 10 || newPassword.length > 256) {
      setPwMsg({ text: "新密码长度应为 10 至 256 位", error: true });
      return;
    }
    if (newPassword !== confirmPassword) {
      setPwMsg({ text: "两次输入的新密码不一致，请核对", error: true });
      return;
    }
    if (newPassword === currentPassword) {
      setPwMsg({ text: "新密码不能与当前密码相同", error: true });
      return;
    }

    setPwBusy(true);
    try {
      const res = await post("/auth/change-password", {
        current_password: currentPassword,
        new_password: newPassword,
      });
      const okText = res?.message || "登录密码已修改，其他设备登录会话已自动下线";
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setShowCurrent(false);
      setShowNew(false);
      setShowConfirm(false);
      setPwMsg({ text: okText });
      c.notify(okText);
    } catch (err) {
      setPwMsg({ text: getError(err), error: true });
    } finally {
      setPwBusy(false);
    }
  }

  const eyeBtnStyle: CSSProperties = {
    position: "absolute",
    right: 6,
    top: "50%",
    transform: "translateY(-50%)",
    border: "none",
    background: "transparent",
    minHeight: "auto",
    padding: "4px 6px",
    color: "#64748b",
  };

  const passwordMismatch = Boolean(confirmPassword && newPassword !== confirmPassword);

  return (
    <>
      {tab === "wechat" ? (
        <Notice>
          当前配置仅对你的登录账号（<strong>{c.me.name}</strong>）有效，与管理员及其他成员完全隔离；AppSecret 加密存储，页面仅展示是否已配置，留空保留原密钥。
        </Notice>
      ) : tab === "voice" ? (
        <Notice>
          个人声音克隆数据严格按账号隔离：你在此配置的克隆声音仅绑定当前账号（<strong>{c.me.name}</strong>），与其他成员完全不共享，仅本人可用于视频配音生成（管理员可在后台查看全员音色清单）。
        </Notice>
      ) : tab === "chanjing" ? (
        <Notice>
          个人禅境数字人配置严格按账号隔离：你在此保存的 App ID、Secret Key 与本人数字人形象仅对当前账号（<strong>{c.me.name}</strong>）生效，密钥加密存储且不与其他成员共享。
        </Notice>
      ) : (
        <Notice>
          正在为当前登录账号（<strong>{c.me.name}</strong> · 登录名 <code>{c.me.username}</code>）修改密码；修改成功后本机自动保持登录状态，其他设备已登录会话将自动下线。
        </Notice>
      )}
      <div className="settings-layout">
        <div className="settings-nav">
          <button
            type="button"
            className={tab === "wechat" ? "active" : ""}
            onClick={() => setTab("wechat")}
          >
            微信公众号
            <ChevronRight size={14} />
          </button>
          <button
            type="button"
            className={tab === "voice" ? "active" : ""}
            onClick={() => {
              setTab("voice");
              setVoiceMsg(null);
            }}
          >
            声音克隆
            <ChevronRight size={14} />
          </button>
          <button
            type="button"
            className={tab === "chanjing" ? "active" : ""}
            onClick={() => {
              setTab("chanjing");
              setChanjingCheckMsg(null);
              setChanjingPersonMsg(null);
            }}
          >
            禅境数字人
            <ChevronRight size={14} />
          </button>
          <button
            type="button"
            className={tab === "password" ? "active" : ""}
            onClick={() => {
              setTab("password");
              setPwMsg(null);
            }}
          >
            修改密码
            <ChevronRight size={14} />
          </button>
        </div>

        {tab === "wechat" ? (
          <Card
            title="个人微信公众号配置"
            subtitle="服务端直连微信官方 REST API，无需本机桌面执行端在线；保存后自动为你绑定专属公众号发布账号，仅本人可见与使用。"
          >
            {loadError && <p className="error-text" role="alert">{loadError}</p>}
            {cfg ? (
              <form
                key={JSON.stringify([
                  cfg.nickname,
                  cfg.app_id,
                  cfg.app_secret_configured,
                  cfg.author,
                  cfg.enabled,
                  cfg.enable_freepublish,
                  cfg.need_open_comment,
                ])}
                onSubmit={submit}
                className="settings-form"
              >
                <div
                  className="schema-preview"
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 10,
                    flexWrap: "wrap",
                    marginBottom: 14,
                  }}
                >
                  <div>
                    <strong>当前专属公众号状态：</strong>
                    <Badge value={cfg.login_status || "待配置密钥"} />
                    {cfg.account_id && (
                      <span className="muted" style={{ marginLeft: 8, fontSize: 12, display: "inline-flex", alignItems: "center", gap: 4 }}>
                        已绑定专属发布账号
                        <AccountNameWithLogin
                          accountId={cfg.account_id}
                          nickname={cfg.account_nickname || cfg.nickname}
                          platform="GongZhongHao"
                          platformName="公众号"
                          variant="inline"
                        />
                        {cfg.enable_freepublish ? " · 已认证可正式发表" : " · 推草稿箱模式"}
                      </span>
                    )}
                  </div>
                  {cfg.account_id && c.can("ops-tasks") && (
                    <button type="button" className="text-button" onClick={() => c.go("ops-tasks")}>
                      <Send size={13} />
                      前往发布任务
                    </button>
                  )}
                </div>

                <Field label="公众号名称（必填）">
                  <input
                    name="nickname"
                    required
                    maxLength={80}
                    defaultValue={cfg.nickname || ""}
                    placeholder="例如：张伟保险规划笔记"
                  />
                </Field>
                <Field label="公众号 AppID">
                  <input
                    name="app_id"
                    maxLength={64}
                    autoComplete="off"
                    defaultValue={cfg.app_id || ""}
                    placeholder="在微信公众平台「设置与开发 → 基本配置」获取，如 wx..."
                  />
                </Field>
                <Field label={`公众号 AppSecret · ${cfg.app_secret_configured ? "已配置" : "未配置"}`}>
                  <input
                    name="app_secret"
                    type="password"
                    maxLength={128}
                    autoComplete="new-password"
                    defaultValue=""
                    placeholder="留空保留原值，输入新值替换"
                  />
                </Field>
                <Field label="默认作者名（最多 8 字，可选）">
                  <input
                    name="author"
                    maxLength={8}
                    autoComplete="off"
                    defaultValue={cfg.author || ""}
                    placeholder="留空则推送时不填作者"
                  />
                </Field>

                <label className="check-row">
                  <input name="enabled" type="checkbox" defaultChecked={cfg.enabled ?? true} />
                  启用我的个人微信公众号官方 API 配置
                </label>
                <label className="check-row">
                  <input name="enable_freepublish" type="checkbox" defaultChecked={Boolean(cfg.enable_freepublish)} />
                  我的公众号已通过微信认证，允许自动正式发表（freepublish）
                </label>
                <label className="check-row">
                  <input name="need_open_comment" type="checkbox" defaultChecked={Boolean(cfg.need_open_comment)} />
                  推送草稿时默认开启文章留言功能
                </label>

                <p className="muted" style={{ fontSize: 12, lineHeight: 1.6 }}>
                  使用前请在微信公众平台「设置与开发 → 基本配置」获取你的 AppID 与 AppSecret，并将本系统服务器出口 IP 加入「IP 白名单」。
                  未认证订阅号可正常自动推草稿箱（含封面与正文插图）；已认证公众号勾选上方开关后支持定时自动正式发表与自动回填文章链接。
                </p>

                <div className="form-actions start">
                  <button className="primary" disabled={busy}>
                    {busy ? "处理中…" : "保存个人配置"}
                  </button>
                  <button type="button" disabled={busy || !cfg.configured} onClick={checkConnection}>
                    <ShieldCheck size={14} />
                    测试微信连通性
                  </button>
                  {cfg.app_secret_configured && (
                    <button
                      type="button"
                      className="danger action-push"
                      disabled={busy}
                      onClick={clearSecret}
                    >
                      清除我的密钥
                    </button>
                  )}
                </div>

                {checkMsg && (
                  <p role={checkMsg.error ? "alert" : "status"} className={checkMsg.error ? "error-text" : "muted"}>
                    {checkMsg.text}
                  </p>
                )}
                <p className="muted">密钥仅加密保存于服务端且仅绑定当前账号，不会回传浏览器或泄露给其他成员。</p>
              </form>
            ) : (
              <CartoonLoading compact text="正在读取个人微信公众号配置，请稍等…" />
            )}
          </Card>
        ) : tab === "voice" ? (
          <Card
            title="个人声音克隆与音频配置"
            subtitle="支持配置你自己的独立音频服务 API Key 与模型参数（与管理员音频配置项一致，严格按账号隔离）；也可在未配置个人密钥时复用平台音频服务上传录音克隆。"
          >
            {voiceLoadError && <p className="error-text" role="alert">{voiceLoadError}</p>}
            {!voiceState ? (
              <CartoonLoading compact text="正在读取个人声音克隆配置，请稍等…" />
            ) : (() => {
              const pCfg = voiceState.personal_config || {
                base_url: "https://api.minimaxi.com/v1",
                api_key_configured: false,
                group_id: "",
                model: "speech-2.8-hd",
                voice_id: "",
                voice_name: "",
                enabled: false,
              };
              const credLabel =
                voiceState.credential_source === "personal"
                  ? "使用个人独立 API Key"
                  : voiceState.credential_source === "system"
                    ? "复用平台音频服务"
                    : "待配置音频密钥";
              return (
                <div style={{ display: "grid", gap: 18 }}>
                  <div
                    className="schema-preview"
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 10,
                      flexWrap: "wrap",
                    }}
                  >
                    <div>
                      <strong>当前生效音频通道：</strong>
                      <Badge value={credLabel} />
                      <span className="muted" style={{ marginLeft: 10, fontSize: 12 }}>
                        {voiceState.default_voice
                          ? `当前默认声音：${voiceState.default_voice.voice_name}（已保存 ${voiceState.voices.length}/${voiceState.max_voices} 个）`
                          : `暂未配置个人克隆声音（最多可保存 ${voiceState.max_voices} 个）`}
                      </span>
                    </div>
                    {voiceState.voices.length > 0 && c.can("assets") && (
                      <button type="button" className="text-button" onClick={() => c.go("assets")}>
                        <Mic size={13} />
                        前往待发布任务使用
                      </button>
                    )}
                  </div>

                  <form
                    key={JSON.stringify([
                      pCfg.base_url,
                      pCfg.api_key_configured,
                      pCfg.group_id,
                      pCfg.model,
                      pCfg.voice_id,
                      pCfg.voice_name,
                      pCfg.enabled,
                    ])}
                    onSubmit={submitPersonalVoiceSettings}
                    className="settings-form"
                  >
                    <h3 style={{ margin: "0 0 2px" }}>个人音频服务配置（独立密钥，与其他成员完全隔离）</h3>
                    <p className="muted" style={{ fontSize: 12, lineHeight: 1.6, margin: 0 }}>
                      配置项与管理员「音频配置」完全一致。填写并启用你自己的 API Key 后，你的声音克隆、试听与视频配音将优先走你的个人密钥；若暂不填写个人密钥，系统将自动复用平台音频服务（你的克隆声音依然严格隔离，仅本人可用）。
                    </p>
                    <Field label="音频服务地址">
                      <input
                        name="base_url"
                        maxLength={500}
                        autoComplete="off"
                        defaultValue={pCfg.base_url || "https://api.minimaxi.com/v1"}
                        placeholder="https://api.minimaxi.com/v1"
                      />
                    </Field>
                    <Field label={`API Key · ${pCfg.api_key_configured ? "已配置" : "未配置"}`}>
                      <input
                        name="api_key"
                        type="password"
                        maxLength={2000}
                        autoComplete="new-password"
                        defaultValue=""
                        placeholder="留空保留原值，输入新值替换"
                      />
                    </Field>
                    <Field label="分组 ID（可选，新版密钥请留空）">
                      <input
                        name="group_id"
                        maxLength={64}
                        autoComplete="off"
                        defaultValue={pCfg.group_id || ""}
                        placeholder="留空即可（新版 API Key 无需填写）"
                      />
                    </Field>
                    <Field label="音频合成模型">
                      <select name="model" defaultValue={pCfg.model || "speech-2.8-hd"}>
                        {MINIMAX_MODELS.map(([val, label]) => (
                          <option key={val} value={val}>{label}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="默认克隆音色 ID（可选，也可下方上传音频克隆）">
                      <input
                        name="voice_id"
                        maxLength={256}
                        autoComplete="off"
                        defaultValue={pCfg.voice_id || ""}
                        placeholder="填入你云端已有的音色 ID，或留空在下方上传录音自动生成"
                      />
                    </Field>
                    <Field label="默认音色名称（可选）">
                      <input
                        name="voice_name"
                        maxLength={80}
                        autoComplete="off"
                        defaultValue={pCfg.voice_name || ""}
                        placeholder={`例如：${c.me.name}口播声音`}
                      />
                    </Field>
                    <label className="check-row">
                      <input
                        name="enabled"
                        type="checkbox"
                        defaultChecked={pCfg.api_key_configured ? pCfg.enabled : true}
                      />
                      启用我的个人音频服务配置（优先使用个人 API Key，与其他成员完全隔离）
                    </label>
                    <div className="form-actions start">
                      <button type="submit" className="primary" disabled={voiceCfgBusy}>
                        {voiceCfgBusy ? "保存中…" : "保存个人音频配置"}
                      </button>
                      <button
                        type="button"
                        disabled={voiceCfgBusy || voiceCheckBusy || !pCfg.api_key_configured}
                        onClick={() => void checkPersonalVoiceConnection()}
                      >
                        <ShieldCheck size={14} />
                        {voiceCheckBusy ? "正在验证…" : "测试连接并读取我的云端音色"}
                      </button>
                      {pCfg.api_key_configured && (
                        <button
                          type="button"
                          className="danger action-push"
                          disabled={voiceCfgBusy}
                          onClick={() => void clearPersonalVoiceSecret()}
                        >
                          清除我的 API Key
                        </button>
                      )}
                    </div>
                    {voiceCheckMsg && (
                      <p role={voiceCheckMsg.error ? "alert" : "status"} className={voiceCheckMsg.error ? "error-text" : "muted"}>
                        {voiceCheckMsg.text}
                      </p>
                    )}
                    {cloudVoices.length > 0 && (
                      <div className="schema-preview" style={{ marginTop: 4 }}>
                        <p className="muted" style={{ marginTop: 0 }}>点击可将你个人账号下的云端音色一键绑定为默认声音：</p>
                        <div className="button-row">
                          {cloudVoices.map((item) => (
                            <button
                              key={item.voice_id}
                              type="button"
                              disabled={voiceCfgBusy}
                              onClick={() => void bindCloudVoice(item)}
                            >
                              使用：{item.voice_name}（{item.voice_id}）
                            </button>
                          ))}
                        </div>
                      </div>
                    )}
                    <p className="muted" style={{ fontSize: 12, margin: 0 }}>
                      API Key 仅加密保存于服务端且严格绑定当前账号，不会回传浏览器或泄露给其他成员。
                    </p>
                  </form>

                  {!voiceState.service_ready && (
                    <p className="error-text" role="status">
                      当前尚未配置个人 API Key，且平台音频服务未开启；请在上方保存你的个人 API Key 并勾选启用，或联系管理员开启平台音频服务后再上传克隆。
                    </p>
                  )}

                  {voiceState.voices.length > 0 && (
                    <div className="schema-preview">
                      <h3 style={{ marginTop: 0, marginBottom: 10 }}>我的专属克隆声音（仅本人可用）</h3>
                      <div style={{ display: "grid", gap: 10 }}>
                        {voiceState.voices.map((item) => {
                          const rowBusy = voiceActionBusyId === item.id;
                          const isAuditioning = auditioningId === item.id;
                          const isEditingName = renamingId === item.id;
                          return (
                            <div
                              key={item.id}
                              style={{
                                display: "flex",
                                alignItems: "center",
                                justifyContent: "space-between",
                                gap: 12,
                                flexWrap: "wrap",
                                padding: "10px 12px",
                                borderRadius: 10,
                                border: item.is_default ? "1px solid #bfdbfe" : "1px solid #e2e8f0",
                                background: item.is_default ? "#f8fbff" : "#ffffff",
                              }}
                            >
                              <div style={{ display: "grid", gap: 4, minWidth: 200 }}>
                                {isEditingName ? (
                                  <div className="button-row" style={{ gap: 6 }}>
                                    <input
                                      aria-label="修改音色名称"
                                      value={renameDraft}
                                      maxLength={80}
                                      disabled={rowBusy}
                                      onChange={(e) => setRenameDraft(e.target.value)}
                                      style={{ maxWidth: 220 }}
                                    />
                                    <button type="button" className="primary" disabled={rowBusy} onClick={() => void saveRenameVoice(item)}>
                                      保存
                                    </button>
                                    <button type="button" disabled={rowBusy} onClick={() => { setRenamingId(""); setRenameDraft(""); }}>
                                      取消
                                    </button>
                                  </div>
                                ) : (
                                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                                    <strong>{item.voice_name}</strong>
                                    {item.is_default && <span className="badge good">默认声音</span>}
                                    <span className="badge">
                                      {item.credential_scope === "personal" ? "个人密钥" : "平台服务"}
                                    </span>
                                  </div>
                                )}
                                <small className="muted">
                                  音色 ID：<code>{item.voice_id}</code>
                                  {item.created_at ? ` · 创建于 ${fmt(item.created_at)}` : ""}
                                </small>
                              </div>
                              <div className="button-row" style={{ gap: 6 }}>
                                <button
                                  type="button"
                                  disabled={!voiceState.service_ready || Boolean(auditioningId) || rowBusy}
                                  onClick={() => void auditionVoice(item)}
                                >
                                  {isAuditioning ? <Loader2 size={13} className="spin" /> : <Volume2 size={13} />}
                                  {isAuditioning ? "生成试听…" : "试听"}
                                </button>
                                {!item.is_default && (
                                  <button
                                    type="button"
                                    disabled={rowBusy}
                                    onClick={() => void setDefaultVoice(item)}
                                  >
                                    <Check size={13} />
                                    设为默认
                                  </button>
                                )}
                                {!isEditingName && (
                                  <button
                                    type="button"
                                    disabled={rowBusy}
                                    onClick={() => {
                                      setRenamingId(item.id);
                                      setRenameDraft(item.voice_name);
                                    }}
                                  >
                                    <Pencil size={13} />
                                    重命名
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="danger"
                                  disabled={rowBusy}
                                  onClick={() => void deleteVoice(item)}
                                >
                                  <Trash2 size={13} />
                                  删除
                                </button>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                      {auditionAudio && (
                        <div style={{ marginTop: 12, display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                          <small className="muted">试听「{auditionAudio.name}」：</small>
                          <audio key={auditionAudio.url} controls autoPlay preload="auto" src={auditionAudio.url} />
                        </div>
                      )}
                    </div>
                  )}

                  <form onSubmit={submitVoiceClone} className="settings-form">
                    <h3 style={{ margin: "4px 0 0" }}>上传录音一键克隆新音色</h3>
                    <p className="muted" style={{ fontSize: 12, lineHeight: 1.6, margin: 0 }}>
                      支持 MP3、M4A、WAV 格式，建议录制 10 秒–5 分钟安静环境下的清晰人声（不超过 20 MB）。克隆完成后会自动设为你的默认个人配音；复刻音色需在 7 天内至少使用一次配音以长期保留。
                    </p>
                    <Field label="选择参考音频文件（MP3 / M4A / WAV，≤ 20 MB）">
                      <input
                        ref={voiceFileInputRef}
                        type="file"
                        accept=".mp3,.m4a,.wav"
                        disabled={voiceCloning || !voiceState.service_ready}
                        onChange={(event) => {
                          setVoiceMsg(null);
                          const file = event.target.files?.[0];
                          if (file && (!file.size || file.size > MAX_CLONE_BYTES)) {
                            setVoiceMsg({ text: "参考音频须大于 0 且不超过 20 MB", error: true });
                            setVoiceSample(undefined);
                            if (voiceFileInputRef.current) voiceFileInputRef.current.value = "";
                            return;
                          }
                          setVoiceSample(file);
                        }}
                      />
                    </Field>
                    {voiceLocalPreview && (
                      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                        <small className="muted">待上传录音试听：</small>
                        <audio key={voiceLocalPreview} controls preload="metadata" src={voiceLocalPreview} />
                      </div>
                    )}
                    <Field label="声音名称（可选，便于区分）">
                      <input
                        value={voiceName}
                        maxLength={80}
                        disabled={voiceCloning || !voiceState.service_ready}
                        placeholder={`例如：${c.me.name}口播声音`}
                        onChange={(e) => setVoiceName(e.target.value)}
                      />
                    </Field>
                    <Field label="自定义音色 ID（可选，留空自动生成）">
                      <input
                        value={customVoiceId}
                        maxLength={256}
                        disabled={voiceCloning || !voiceState.service_ready}
                        placeholder="8–256位，字母开头，仅含字母数字与 - _"
                        onChange={(e) => setCustomVoiceId(e.target.value)}
                      />
                    </Field>
                    <label className="check-row">
                      <input
                        type="checkbox"
                        checked={voiceAuthorized}
                        disabled={voiceCloning || !voiceState.service_ready}
                        onChange={(e) => setVoiceAuthorized(e.target.checked)}
                      />
                      我确认这是本人录音或已获得声音权利人授权，同意上传用于个人专属声音复刻。
                    </label>
                    <div className="form-actions start">
                      <button
                        type="submit"
                        className="primary"
                        disabled={voiceCloning || !voiceSample || !voiceAuthorized || !voiceState.service_ready}
                      >
                        {voiceCloning ? <Loader2 size={14} className="spin" /> : <Mic size={14} />}
                        {voiceCloning ? "正在克隆个人声音…" : "上传并克隆为我的声音"}
                      </button>
                    </div>
                    {voiceMsg && (
                      <p
                        role={voiceMsg.error ? "alert" : "status"}
                        className={voiceMsg.error ? "error-text" : "muted"}
                        style={!voiceMsg.error ? { color: "#15803d", fontWeight: 500 } : undefined}
                      >
                        {voiceMsg.text}
                      </p>
                    )}
                  </form>
                </div>
              );
            })()}
          </Card>
        ) : tab === "chanjing" ? (
          <Card
            title="个人禅境数字人配置"
            subtitle="配置你自己的禅境开放平台 App ID 与 Secret Key 并绑定本人数字人形象；启用后仅当前账号生效，与其他成员严格隔离。"
          >
            {chanjingLoadError && <p className="error-text" role="alert">{chanjingLoadError}</p>}
            {!chanjingState ? (
              <CartoonLoading compact text="正在读取个人禅境数字人配置，请稍等…" />
            ) : (() => {
              const pCfg = chanjingState.personal_config || {
                app_id: "",
                secret_key_configured: false,
                enabled: false,
              };
              const credLabel =
                chanjingState.credential_source === "personal"
                  ? "使用个人独立禅境凭证"
                  : chanjingState.credential_source === "system"
                    ? "复用平台数字人服务"
                    : "待配置禅境凭证";
              return (
                <div style={{ display: "grid", gap: 18 }}>
                  <div
                    className="schema-preview"
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 10,
                      flexWrap: "wrap",
                    }}
                  >
                    <div>
                      <strong>当前生效数字人通道：</strong>
                      <Badge value={credLabel} />
                      <span className="muted" style={{ marginLeft: 10, fontSize: 12 }}>
                        {chanjingState.person
                          ? `已绑定本人形象：${chanjingState.person.name}`
                          : "尚未绑定本人数字人形象"}
                      </span>
                    </div>
                    {chanjingState.credential_source !== "none" && c.can("assets") && (
                      <button type="button" className="text-button" onClick={() => c.go("assets")}>
                        <Video size={13} />
                        前往待发布任务使用
                      </button>
                    )}
                  </div>

                  <div
                    className="schema-preview"
                    style={{ display: "grid", gap: 8 }}
                  >
                    <div className="topic-field-label-row">
                      <strong style={{ fontSize: 13.5, color: "#0f172a" }}>禅境 API 获取入口</strong>
                      <span
                        className="topic-field-tip-wrap"
                        tabIndex={0}
                        data-tip-for="chanjing_api_portal"
                        aria-label="查看禅境 API 入口位置说明"
                      >
                        <HelpCircle size={15} className="topic-field-tip-icon" />
                        <span className="topic-field-tip-pop tip-align-left tip-wide" role="tooltip">
                          禅境 API 入口位置：登录蝉镜官网（https://www.chanjing.cc）→ 点击右上角进入「个人中心 → 个人资料」或导航栏「开放平台 / API 控制台」→ 开通 API 权限后即可创建并复制专属的 App ID 与 Secret Key（OpenAPI 网关：https://open-api.chanjing.cc/open/v1）。
                        </span>
                      </span>
                    </div>
                    <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.6 }}>
                      将鼠标移至右侧「?」可查看详细获取路径；开通后把你的 App ID 与 Secret Key 填入下方保存即可使用。
                    </p>
                    <div className="button-row" style={{ gap: 12 }}>
                      <a
                        href="https://www.chanjing.cc/"
                        target="_blank"
                        rel="noreferrer"
                        style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 13 }}
                      >
                        前往禅境官网 / 开放平台获取密钥
                        <ExternalLink size={13} />
                      </a>
                      <a
                        href="https://doc.chanjing.cc/"
                        target="_blank"
                        rel="noreferrer"
                        style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 13 }}
                      >
                        开放平台开发文档
                        <ExternalLink size={13} />
                      </a>
                      <a
                        href="https://doc.chanjing.cc/help-center/digital-human-video/select-and-customize-avatar.html"
                        target="_blank"
                        rel="noreferrer"
                        style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 13 }}
                      >
                        查阅授权认证说明
                        <ExternalLink size={13} />
                      </a>
                    </div>
                  </div>

                  <form
                    key={JSON.stringify([
                      pCfg.app_id,
                      pCfg.secret_key_configured,
                      pCfg.enabled,
                    ])}
                    onSubmit={submitPersonalChanjingSettings}
                    className="settings-form"
                  >
                    <h3 style={{ margin: "0 0 2px" }}>个人禅境开放平台凭证（独立隔离）</h3>
                    <p className="muted" style={{ fontSize: 12, lineHeight: 1.6, margin: 0 }}>
                      启用个人凭证后，你在待发布任务生成数字人口播视频、查询并绑定本人数字人形象时，将优先使用你自己的禅境账号额度；留空或不启用时将自动复用平台数字人服务（若管理员已开通）。
                    </p>
                    <Field label="App ID">
                      <input
                        name="app_id"
                        maxLength={120}
                        autoComplete="off"
                        defaultValue={pCfg.app_id || ""}
                        placeholder="在蝉镜开放平台 / 个人中心 API 控制台获取"
                      />
                    </Field>
                    <Field label={`Secret Key · ${pCfg.secret_key_configured ? "已配置" : "未配置"}`}>
                      <input
                        name="secret_key"
                        type="password"
                        maxLength={256}
                        autoComplete="new-password"
                        defaultValue=""
                        placeholder="留空保留原值，输入新值替换"
                      />
                    </Field>
                    <label className="check-row">
                      <input
                        name="enabled"
                        type="checkbox"
                        defaultChecked={pCfg.secret_key_configured ? pCfg.enabled : true}
                      />
                      启用我的个人禅境数字人配置（优先使用个人凭证，与其他成员完全隔离）
                    </label>
                    <div className="form-actions start">
                      <button type="submit" className="primary" disabled={chanjingBusy}>
                        {chanjingBusy ? "保存中…" : "保存个人禅境配置"}
                      </button>
                      <button
                        type="button"
                        disabled={chanjingBusy || chanjingCheckBusy || !pCfg.app_id || !pCfg.secret_key_configured}
                        onClick={() => void checkPersonalChanjingConnection()}
                      >
                        <ShieldCheck size={14} />
                        {chanjingCheckBusy ? "正在测试…" : "测试禅境连通性"}
                      </button>
                      {pCfg.secret_key_configured && (
                        <button
                          type="button"
                          className="danger action-push"
                          disabled={chanjingBusy}
                          onClick={() => void clearPersonalChanjingSecret()}
                        >
                          清除我的密钥
                        </button>
                      )}
                    </div>
                    {chanjingCheckMsg && (
                      <p
                        role={chanjingCheckMsg.error ? "alert" : "status"}
                        className={chanjingCheckMsg.error ? "error-text" : "muted"}
                        style={!chanjingCheckMsg.error ? { color: "#15803d", fontWeight: 500 } : undefined}
                      >
                        {chanjingCheckMsg.text}
                      </p>
                    )}
                    <p className="muted" style={{ fontSize: 12, margin: 0 }}>
                      Secret Key 仅加密保存于服务端且严格绑定当前账号，不会回传浏览器或泄露给其他成员。
                    </p>
                  </form>

                  <section className="schema-preview">
                    <h3 style={{ marginTop: 0 }}>本人数字人形象绑定（仅本人可用）</h3>
                    <p className="muted" style={{ fontSize: 12, lineHeight: 1.6 }}>
                      在与上述开放平台应用关联的禅境账号中，上传本人形象素材并完成官方授权认证；认证制作完成后，在此查询并绑定为你自己的数字人分身。
                    </p>
                    <p role="status">
                      {chanjingState.person ? `已绑定本人形象：${chanjingState.person.name}` : "尚未绑定本人形象"}
                    </p>
                    <div className="button-row">
                      <button
                        type="button"
                        disabled={chanjingPersonBusy || chanjingState.credential_source === "none"}
                        onClick={() => void loadMyChanjingPeople(1)}
                      >
                        {chanjingPersonBusy ? "查询中…" : "查询认证状态"}
                      </button>
                      {chanjingState.person && (
                        <button
                          type="button"
                          className="danger"
                          disabled={chanjingPersonBusy}
                          onClick={() => void saveMyChanjingPerson("DELETE")}
                        >
                          解除绑定
                        </button>
                      )}
                    </div>
                    {chanjingPeople && (
                      <div style={{ marginTop: 12, display: "grid", gap: 10 }}>
                        {chanjingPeople.length ? (
                          <Field label="定制数字人形象">
                            <select
                              value={chanjingSelected}
                              disabled={chanjingPersonBusy}
                              onChange={(event) => {
                                setChanjingSelected(event.target.value);
                                setChanjingConfirmed(false);
                              }}
                            >
                              <option value="">请选择审核通过的本人形象</option>
                              {chanjingPeople.map((person) => (
                                <option key={person.id} value={person.id} disabled={!person.ready}>
                                  {person.name} · {person.ready ? "可用" : person.reason || (person.status === 1 ? "制作中" : "暂不可用")}
                                </option>
                              ))}
                            </select>
                          </Field>
                        ) : (
                          <p className="muted" style={{ margin: 0 }}>当前禅境账号未返回定制数字人形象。</p>
                        )}
                        {(chanjingPage > 1 || chanjingHasMore) && (
                          <div className="button-row">
                            <button
                              type="button"
                              disabled={chanjingPersonBusy || chanjingPage === 1}
                              onClick={() => void loadMyChanjingPeople(chanjingPage - 1)}
                            >
                              上一页
                            </button>
                            <button
                              type="button"
                              disabled={chanjingPersonBusy || !chanjingHasMore}
                              onClick={() => void loadMyChanjingPeople(chanjingPage + 1)}
                            >
                              下一页
                            </button>
                          </div>
                        )}
                        {chanjingSelected && (
                          <div className="settings-form" style={{ paddingTop: 0 }}>
                            <label className="check-row">
                              <input
                                type="checkbox"
                                checked={chanjingConfirmed}
                                disabled={chanjingPersonBusy}
                                onChange={(event) => setChanjingConfirmed(event.target.checked)}
                              />
                              我确认这是本人已完成授权的数字人形象
                            </label>
                            <div className="form-actions start">
                              <button
                                className="primary"
                                type="button"
                                disabled={chanjingPersonBusy || !chanjingConfirmed}
                                onClick={() => void saveMyChanjingPerson("PUT")}
                              >
                                绑定本人形象
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                    {chanjingPersonMsg && (
                      <p
                        role={chanjingPersonMsg.error ? "alert" : "status"}
                        className={chanjingPersonMsg.error ? "error-text" : "muted"}
                        style={!chanjingPersonMsg.error ? { color: "#15803d", fontWeight: 500, marginTop: 8 } : { marginTop: 8 }}
                      >
                        {chanjingPersonMsg.text}
                      </p>
                    )}
                  </section>
                </div>
              );
            })()}
          </Card>
        ) : (
          <Card
            title="修改登录密码"
            subtitle="修改当前登录账号的密码；新密码长度需为 10 至 256 位，保存后其他设备会话将自动下线。"
          >
            <form onSubmit={submitPassword} className="settings-form">
              <div
                className="schema-preview"
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 10,
                  flexWrap: "wrap",
                  marginBottom: 16,
                }}
              >
                <div>
                  <strong>当前登录账号：</strong>
                  <span>{c.me.name}</span>
                  <span className="muted" style={{ marginLeft: 8, fontSize: 12 }}>
                    登录名：{c.me.username}
                  </span>
                </div>
              </div>

              <Field label="当前密码（必填）">
                <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
                  <input
                    name="current_password"
                    type={showCurrent ? "text" : "password"}
                    required
                    maxLength={256}
                    autoComplete="current-password"
                    value={currentPassword}
                    onChange={(e) => setCurrentPassword(e.target.value)}
                    placeholder="请输入当前正在使用的登录密码"
                    style={{ width: "100%", paddingRight: 38 }}
                  />
                  <button
                    type="button"
                    aria-label={showCurrent ? "隐藏当前密码" : "显示当前密码"}
                    style={eyeBtnStyle}
                    onClick={() => setShowCurrent((v) => !v)}
                  >
                    {showCurrent ? <EyeOff size={15} /> : <Eye size={15} />}
                  </button>
                </div>
              </Field>

              <Field label="新密码（至少 10 位）">
                <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
                  <input
                    name="new_password"
                    type={showNew ? "text" : "password"}
                    required
                    minLength={10}
                    maxLength={256}
                    autoComplete="new-password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder="请输入 10 至 256 位新密码，建议包含字母与数字"
                    style={{ width: "100%", paddingRight: 38 }}
                  />
                  <button
                    type="button"
                    aria-label={showNew ? "隐藏新密码" : "显示新密码"}
                    style={eyeBtnStyle}
                    onClick={() => setShowNew((v) => !v)}
                  >
                    {showNew ? <EyeOff size={15} /> : <Eye size={15} />}
                  </button>
                </div>
                {newPassword && newPassword.length < 10 && (
                  <span className="muted" style={{ fontSize: 12, color: "#d97706" }}>
                    还差 {10 - newPassword.length} 位（当前 {newPassword.length}/10 位）
                  </span>
                )}
              </Field>

              <Field label="确认新密码">
                <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
                  <input
                    name="confirm_password"
                    type={showConfirm ? "text" : "password"}
                    required
                    minLength={10}
                    maxLength={256}
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    placeholder="请再次输入新密码"
                    style={{ width: "100%", paddingRight: 38 }}
                  />
                  <button
                    type="button"
                    aria-label={showConfirm ? "隐藏确认密码" : "显示确认密码"}
                    style={eyeBtnStyle}
                    onClick={() => setShowConfirm((v) => !v)}
                  >
                    {showConfirm ? <EyeOff size={15} /> : <Eye size={15} />}
                  </button>
                </div>
                {passwordMismatch && (
                  <span className="error-text" style={{ fontSize: 12 }}>
                    两次输入的新密码不一致
                  </span>
                )}
              </Field>

              <div className="form-actions start">
                <button
                  type="submit"
                  className="primary"
                  disabled={pwBusy || passwordMismatch || (Boolean(newPassword) && newPassword.length < 10)}
                >
                  <KeyRound size={14} />
                  {pwBusy ? "修改中…" : "确认修改密码"}
                </button>
              </div>

              {pwMsg && (
                <p
                  role={pwMsg.error ? "alert" : "status"}
                  className={pwMsg.error ? "error-text" : "muted"}
                  style={!pwMsg.error ? { color: "#15803d", fontWeight: 500 } : undefined}
                >
                  {pwMsg.text}
                </p>
              )}
              <p className="muted" style={{ fontSize: 12 }}>
                密码采用 scrypt 加盐哈希存储，任何人都无法查看明文密码；若遗忘当前密码，请联系管理员在「用户管理」中重置。
              </p>
            </form>
          </Card>
        )}
      </div>
    </>
  );
}
