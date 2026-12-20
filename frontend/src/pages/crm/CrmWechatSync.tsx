import { useEffect, useRef, useState } from "react";
import {
  Download,
  FolderSearch,
  KeyRound,
  Upload,
  Copy,
  CheckCircle2,
  Sparkles,
  Play,
  BookOpen,
  MessageSquarePlus,
  RefreshCw,
} from "lucide-react";
import { api, post, put, type Row } from "../../api";
import { Badge, Card, Empty, Field, Notice, fmt, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import type { Ctx } from "../../context";

const CHANNEL_LABEL: Record<string, string> = {
  workbuddy_skill: "WorkBuddy Skill 定时推送",
  local_dir_scan: "本机固定目录扫描",
  manual_upload: "手动上传文件/ZIP",
  manual_paste: "手动粘贴聊天记录",
};

export default function CrmWechatSync(c: Ctx) {
  const [cfg, setCfg] = useState<Row | null>(null);
  const [runs, setRuns] = useState<Row[]>([]);
  const [newToken, setNewToken] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [lastResult, setLastResult] = useState<Row | null>(null);

  // Form states for config
  const [localDir, setLocalDir] = useState("");
  const [filterMode, setFilterMode] = useState("ai_business");
  const [whitelistText, setWhitelistText] = useState("");
  const [autoApprove, setAutoApprove] = useState(false);
  const [includeGroups, setIncludeGroups] = useState(false);
  const [skillPrompt, setSkillPrompt] = useState("");

  // Quick paste test
  const [pasteName, setPasteName] = useState("");
  const [pasteRemark, setPasteRemark] = useState("");
  const [pasteTags, setPasteTags] = useState("");
  const [pasteText, setPasteText] = useState("");

  const fileInputRef = useRef<HTMLInputElement>(null);
  const dirInputRef = useRef<HTMLInputElement>(null);

  function loadAll() {
    Promise.all([api<Row>("/crm/wechat-sync/config"), api<Row[]>("/crm/wechat-sync/runs")])
      .then(([configData, runList]) => {
        setCfg(configData);
        setLocalDir(configData.local_export_dir || "");
        setFilterMode(configData.filter_mode || "ai_business");
        setWhitelistText((configData.whitelist_tags || []).join("，"));
        setAutoApprove(Boolean(configData.auto_approve));
        setIncludeGroups(Boolean(configData.include_groups));
        setSkillPrompt(configData.summary_skill_prompt || "");
        setRuns(Array.isArray(runList) ? runList : []);
      })
      .catch((e) => c.notify(getError(e)));
  }

  useEffect(() => {
    loadAll();
  }, [c.version]);

  async function saveConfig() {
    setBusy(true);
    try {
      const updated = await c.run(
        () =>
          put("/crm/wechat-sync/config", {
            local_export_dir: localDir.trim(),
            filter_mode: filterMode,
            whitelist_tags: whitelistText,
            auto_approve: autoApprove,
            include_groups: includeGroups,
            summary_skill_prompt: skillPrompt,
          }),
        "已保存微信与 WorkBuddy 同步配置",
      );
      if (updated) setCfg(updated);
    } finally {
      setBusy(false);
    }
  }

  async function generateToken() {
    setBusy(true);
    try {
      const res = await c.run(() => post("/crm/wechat-sync/token", {}), "已生成新的个人同步密钥，请立即复制保存");
      if (res?.sync_token) {
        setNewToken(res.sync_token);
        loadAll();
      }
    } finally {
      setBusy(false);
    }
  }

  async function runLocalScan(force = false) {
    if (!localDir.trim()) {
      c.notify("请先填写本地 wx4-chat-reader 导出目录路径");
      return;
    }
    setBusy(true);
    try {
      // Save dir first if changed
      await put("/crm/wechat-sync/config", { local_export_dir: localDir.trim(), include_groups: includeGroups });
      const res = await c.run(
        () => post("/crm/wechat-sync/scan-local", { dir_path: localDir.trim(), include_groups: includeGroups, force }),
        "本机微信导出目录扫描完成",
      );
      if (res) {
        setLastResult(res);
        loadAll();
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleFileUpload(fileList: FileList | null) {
    if (!fileList || !fileList.length) return;
    setBusy(true);
    try {
      const fd = new FormData();
      for (const file of Array.from(fileList)) {
        const rel = (file as any).webkitRelativePath || file.name;
        fd.append("files", file, rel);
      }
      fd.append("include_groups", String(includeGroups));
      fd.append("force", "false");
      const res = await c.run(
        () => api("/crm/wechat-sync/import-files", { method: "POST", body: fd }),
        "微信聊天记录已导入并完成 AI 归纳归档",
      );
      if (res) {
        setLastResult(res);
        loadAll();
      }
    } finally {
      setBusy(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
      if (dirInputRef.current) dirInputRef.current.value = "";
    }
  }

  async function handlePasteImport() {
    if (!pasteName.trim() || !pasteText.trim()) {
      c.notify("请填写客户微信名称并粘贴聊天内容");
      return;
    }
    setBusy(true);
    try {
      const res = await c.run(
        () =>
          post("/crm/wechat-sync/import-text", {
            wechat_name: pasteName.trim(),
            wechat_remark: pasteRemark.trim(),
            wechat_tags: pasteTags,
            raw_text: pasteText.trim(),
            force: true,
          }),
        `已归纳「${pasteName.trim()}」并写入知识库 7-客户档案`,
      );
      if (res) {
        setLastResult(res);
        setPasteName("");
        setPasteRemark("");
        setPasteTags("");
        setPasteText("");
        loadAll();
      }
    } finally {
      setBusy(false);
    }
  }

  const workbuddySchedulePrompt = `先使用 wx4-chat-reader 技能仅导出最近 2 天的个人微信聊天到 ${localDir || "D:\\wx_archive"}（加 --only-person --skip-db），再运行 crm-wechat-sync 技能中的 scripts/sync_to_crm.py 将增量记录推送至 CRM 共享知识库，并向我汇报本次命中客户数和待检阅条数。`;

  return (
    <>
      <Card
        title="WorkBuddy 客户端集成与本地微信聊天归档架构"
        subtitle="支持三种互补接入通道，全部统一走「业务筛选 → 按微信名称写入共享知识库 7-客户档案 → AI 归纳进检阅队列」三步加工流水线"
        action={
          <div style={{ display: "flex", gap: 8 }}>
            {c.can("knowledge") && (
              <button onClick={() => c.go("knowledge", "customers")}>
                <BookOpen size={14} /> 查看 7-客户档案目录
              </button>
            )}
            {c.can("crm-inbox") && (
              <button className="primary" onClick={() => c.go("crm-inbox")}>
                <CheckCircle2 size={14} /> 前往 AI 检阅审批
              </button>
            )}
          </div>
        }
      >
        <Notice>
          <strong>技术说明：</strong>腾讯 WorkBuddy 客户端本身是本地 Skill/MCP 执行端，不对外开放入站 MCP Server；
          因此本系统采用最稳定的<strong>「反向 WorkBuddy Skill 定时推送 + 本地固定目录扫描 + 手动导入」</strong>三通道方案：
          客户本地 WorkBuddy 配合 <code>wx4-chat-reader</code> 定时导出微信 4.x 聊天记录后自动推送到本系统，
          服务端按微信名称自动在共享知识库末尾 <strong>7-客户档案 / &lt;微信名称&gt;</strong> 建目录归档，并自动提炼 CRM 跟进摘要。
        </Notice>

        {lastResult && (
          <div className="crm-sync-result-banner">
            <div>
              <strong>本次同步结果：</strong>
              扫描 <strong>{lastResult.scanned ?? 0}</strong> 位联系人 · 业务命中{" "}
              <strong>{lastResult.business_matched ?? 0}</strong> 位 · 写入知识库{" "}
              <strong>{lastResult.kb_docs_written ?? 0}</strong> 份文档 · 新建客户目录{" "}
              <strong>{lastResult.kb_dirs_created ?? 0}</strong> 个 · 新增检阅{" "}
              <strong>{lastResult.review_items_created ?? 0}</strong> 条（跳过重复 {lastResult.skipped_duplicate ?? 0} / 非业务{" "}
              {lastResult.skipped_irrelevant ?? 0}）
            </div>
            {Array.isArray(lastResult.details) && lastResult.details.length > 0 && (
              <div className="crm-sync-detail-chips">
                {lastResult.details.slice(0, 12).map((d: Row, idx: number) => (
                  <span
                    key={idx}
                    className={
                      "crm-chip " +
                      (d.result === "queued_for_review" || d.result === "auto_approved" ? "teal" : "neutral")
                    }
                  >
                    {d.wechat_name}：{d.kb_category_path || d.reason}
                  </span>
                ))}
              </div>
            )}
          </div>
        )}
      </Card>

      {!cfg && <CartoonLoading compact text="正在加载同步配置…" />}

      <div className="crm-sync-channels-grid">
        {/* Channel 1: WorkBuddy Skill Package */}
        <Card
          title="通道 1：WorkBuddy 客户端定时推送（推荐）"
          subtitle="适合 Windows + 微信 4.x + WorkBuddy 客户，配置后每日自动运行 1~3 次"
        >
          <div style={{ display: "grid", gap: 12 }}>
            <div className="status-row">
              <span>个人同步密钥状态</span>
              {cfg?.has_sync_token ? (
                <Badge value={`已启用 (${cfg.sync_token_prefix}...)`} />
              ) : (
                <Badge value="未生成" />
              )}
            </div>
            <div className="status-row">
              <span>已跟踪增量联系人数</span>
              <strong>{cfg?.tracked_contacts_count ?? 0} 位</strong>
            </div>

            {newToken && (
              <div className="crm-token-box">
                <div style={{ fontSize: 12, color: "#0f766e", fontWeight: 600 }}>
                  新密钥仅展示这一次，请立即复制并填入 Skill 的 config.json：
                </div>
                <code>{newToken}</code>
                <button
                  onClick={() => {
                    void navigator.clipboard?.writeText(newToken);
                    c.notify("已复制个人同步密钥");
                  }}
                >
                  <Copy size={13} /> 复制密钥
                </button>
              </div>
            )}

            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button className="primary" onClick={() => void generateToken()} disabled={busy}>
                <KeyRound size={14} /> {cfg?.has_sync_token ? "重置同步密钥" : "生成个人同步密钥"}
              </button>
              <a
                className="crm-btn-link"
                href="/api/crm/wechat-sync/skill-package"
                download="crm-wechat-sync-workbuddy-skill.zip"
              >
                <Download size={14} /> 下载 WorkBuddy Skill 包 (.zip)
              </a>
            </div>

            <div className="crm-step-guide">
              <strong>3 步接入客户本地 WorkBuddy：</strong>
              <ol>
                <li>确保客户本机 WorkBuddy 已安装 <code>wx4-chat-reader</code> 技能（支持微信 4.x 解密导出）；</li>
                <li>下载上方 Skill 包，解压至 <code>~/.workbuddy/skills/crm-wechat-sync/</code>，将 <code>config.example.json</code> 改名为 <code>config.json</code> 并粘贴同步密钥；</li>
                <li>在 WorkBuddy「定时/自动化任务」中新建每日任务，复制下方指令即可自动同步：</li>
              </ol>
              <div className="crm-copyable-prompt">
                <code>{workbuddySchedulePrompt}</code>
                <button
                  onClick={() => {
                    void navigator.clipboard?.writeText(workbuddySchedulePrompt);
                    c.notify("已复制 WorkBuddy 定时任务指令");
                  }}
                >
                  <Copy size={12} /> 复制指令
                </button>
              </div>
            </div>
          </div>
        </Card>

        {/* Channel 2: Local Directory Scan */}
        <Card
          title="通道 2：本机固定目录定时/一键扫描"
          subtitle="直接读取 wx4-chat-reader 或 WorkBuddy 导出到本机固定目录的聊天归档"
        >
          <div style={{ display: "grid", gap: 12 }}>
            <Field label="本机微信聊天导出目录（支持 wx4-chat-reader 根目录或 个人/ 目录）">
              <input
                value={localDir}
                onChange={(e) => setLocalDir(e.target.value)}
                placeholder="例如：D:\wx_archive 或 /Users/你的用户名/wx_archive"
              />
            </Field>
            <p className="crm-row-sub">
              自动识别 <code>&lt;目录&gt;/个人/&lt;微信名称&gt;/&lt;微信名称&gt;.md|.csv</code> 结构，跳过 <code>index.html</code> 与群聊，
              按内容 SHA-256 哈希增量去重，绝不修改或删除原目录文件。
            </p>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button className="primary" onClick={() => void runLocalScan(false)} disabled={busy}>
                <FolderSearch size={14} /> 立即扫描并 AI 归纳
              </button>
              <button onClick={() => void runLocalScan(true)} disabled={busy}>
                <RefreshCw size={14} /> 强制全量重扫
              </button>
            </div>
          </div>
        </Card>
      </div>

      {/* Channel 3: Manual Upload or Direct Text Paste */}
      <Card
        title="通道 3：手动导入聊天文件 / 粘贴单聊测试"
        subtitle="支持 macOS 或未安装 WorkBuddy 的顾问，直接上传 wx4-chat-reader 导出的目录/ZIP、单个 MD/CSV/TXT，或粘贴文本立即体验"
      >
        <div className="two-columns">
          <div style={{ display: "grid", gap: 12, alignContent: "start" }}>
            <strong style={{ fontSize: 13 }}>上传聊天记录文件或整个导出目录</strong>
            <p className="crm-row-sub">
              支持 <code>.zip</code>、<code>.md</code>、<code>.txt</code>、<code>.csv</code>、<code>.json</code>；系统将按文件夹名或文件名自动识别微信名称，
              归档至 <code>7-客户档案 / &lt;微信名称&gt;</code>。
            </p>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".zip,.md,.txt,.csv,.json"
              style={{ display: "none" }}
              onChange={(e) => void handleFileUpload(e.target.files)}
            />
            <input
              ref={dirInputRef}
              type="file"
              multiple
              {...({ webkitdirectory: "", directory: "" } as any)}
              style={{ display: "none" }}
              onChange={(e) => void handleFileUpload(e.target.files)}
            />
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button className="primary" onClick={() => fileInputRef.current?.click()} disabled={busy}>
                <Upload size={14} /> 上传文件 / ZIP 归档
              </button>
              <button onClick={() => dirInputRef.current?.click()} disabled={busy}>
                <FolderSearch size={14} /> 选择本地整个聊天目录
              </button>
            </div>
          </div>

          <div style={{ display: "grid", gap: 10 }}>
            <strong style={{ fontSize: 13 }}>
              <MessageSquarePlus size={14} style={{ verticalAlign: "-2px", marginRight: 5 }} />
              快速粘贴单段微信聊天记录（立即归档至 7-客户档案）
            </strong>
            <div className="crm-form-row-3">
              <input
                placeholder="客户微信名称（必填，如：张敏）"
                value={pasteName}
                onChange={(e) => setPasteName(e.target.value)}
              />
              <input
                placeholder="微信备注（可选）"
                value={pasteRemark}
                onChange={(e) => setPasteRemark(e.target.value)}
              />
              <input
                placeholder="微信标签（如：抖音,重疾）"
                value={pasteTags}
                onChange={(e) => setPasteTags(e.target.value)}
              />
            </div>
            <textarea
              rows={4}
              placeholder="粘贴微信聊天记录正文（系统将自动执行业务筛选、写入知识库 7-客户档案/<微信名称> 并生成 AI 跟进归纳）…"
              value={pasteText}
              onChange={(e) => setPasteText(e.target.value)}
            />
            <div style={{ display: "flex", justifyContent: "flex-end" }}>
              <button className="primary" onClick={() => void handlePasteImport()} disabled={busy}>
                <Sparkles size={14} /> 立即归纳并写入知识库
              </button>
            </div>
          </div>
        </div>
      </Card>

      {/* 3-Step Processing Rules & Custom Summary Skill */}
      <Card
        title="三步 AI 加工规则与专属总结 Skill 配置"
        subtitle="自定义聊天筛选方式、微信标签来源规则以及大模型沟通归纳风格（支持按你的历史语料沉淀专属 Skill）"
      >
        <div style={{ display: "grid", gap: 14 }}>
          <div className="crm-form-row-2">
            <Field label="第一步：业务相关性筛选策略">
              <select value={filterMode} onChange={(e) => setFilterMode(e.target.value)}>
                <option value="ai_business">结合「1-老板说明书」AI 自动识别业务相关聊天（推荐，无需逐个打标签）</option>
                <option value="label_whitelist">仅同步命中下方微信标签/备注白名单的联系人</option>
                <option value="all">全量导入全部单聊（适合纯工作微信专用号）</option>
              </select>
            </Field>
            <Field label="微信标签 / 备注白名单关键词（逗号分隔，同时用于来源自动识别）">
              <input
                value={whitelistText}
                onChange={(e) => setWhitelistText(e.target.value)}
                placeholder="保险，咨询，客户，抖音，小红书，视频号"
              />
            </Field>
          </div>

          <Field label="第三步：微信沟通总结 Skill 提示词（可按你的历史跟进习惯随时调优）">
            <textarea
              rows={3}
              value={skillPrompt}
              onChange={(e) => setSkillPrompt(e.target.value)}
            />
          </Field>

          <div style={{ display: "flex", gap: 20, flexWrap: "wrap", alignItems: "center" }}>
            <label className="crm-checkbox-label">
              <input
                type="checkbox"
                checked={autoApprove}
                onChange={(e) => setAutoApprove(e.target.checked)}
              />
              <span>开启自动采纳（跳过「AI 检阅审批」队列，归纳后直接建档并写入跟进记录）</span>
            </label>
            <label className="crm-checkbox-label">
              <input
                type="checkbox"
                checked={includeGroups}
                onChange={(e) => setIncludeGroups(e.target.checked)}
              />
              <span>包含微信群聊目录（默认仅导入个人单聊）</span>
            </label>
          </div>

          <div>
            <button className="primary" onClick={() => void saveConfig()} disabled={busy}>
              <Play size={14} /> 保存同步与 AI 加工配置
            </button>
          </div>
        </div>
      </Card>

      {/* Run History */}
      <Card title="同步执行历史" subtitle="保留最近 30 次 WorkBuddy / 本机扫描 / 手动导入的审计日志">
        {runs.length ? (
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>通道</th>
                <th>扫描</th>
                <th>业务命中</th>
                <th>写入知识库</th>
                <th>新建客户目录</th>
                <th>跳过（重复/非业务）</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td>{fmt(r.synced_at || r.created_at)}</td>
                  <td>
                    <Badge value={CHANNEL_LABEL[r.channel] || r.channel} />
                  </td>
                  <td>{r.scanned ?? 0}</td>
                  <td>
                    <strong>{r.business_matched ?? 0}</strong>
                  </td>
                  <td>{r.kb_docs_written ?? 0} 份</td>
                  <td>{r.kb_dirs_created ?? 0} 个</td>
                  <td>
                    {r.skipped_duplicate ?? 0} / {r.skipped_irrelevant ?? 0}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty title="暂无同步记录" body="执行任意通道的微信聊天同步后，这里会展示完整统计明细。" />
        )}
      </Card>
    </>
  );
}
