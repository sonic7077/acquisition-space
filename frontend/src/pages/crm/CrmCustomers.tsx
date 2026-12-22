import { useEffect, useState } from "react";
import {
  Plus,
  Search,
  UserPlus,
  HeartPulse,
  Shield,
  Sparkles,
  BookOpen,
  FileText,
  Upload,
  Trash2,
  Pencil,
  Download,
  Printer,
  Copy,
  RefreshCw,
  CheckCircle2,
  MessageSquareText,
  Brain,
  Image as ImageIcon,
} from "lucide-react";
import { api, del, patch, post, syncLocalWechatFolderDaily, type Row, type WechatDailySyncProgress } from "../../api";
import { Badge, Card, Empty, Field, Modal, Notice, fmt, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import WechatSyncProgressBar from "../../components/WechatSyncProgressBar";
import type { Ctx } from "../../context";

const SOURCES = ["抖音", "小红书", "视频号", "公众号", "转介绍", "缘故", "老客复购", "微信私域", "其他"];
const LEVELS = ["A-高意向", "B-持续跟进", "C-潜在培育", "D-已成交老客", "E-暂缓"];
const DEAL_STATUSES = ["潜在沟通", "需求调研", "已出方案", "核保中", "已成交", "已流失"];
const POLICY_CATS = ["医疗险", "重疾险", "意外险", "定期寿险", "终身寿险", "年金险", "护理险", "财产险", "其他"];

const EXCHANGE_FILE_CATEGORIES: Array<{ key: string; label: string; bg: string; fg: string; border: string }> = [
  { key: "image", label: "往来图片", bg: "#ecfeff", fg: "#0f766e", border: "#99f6e4" },
  { key: "medical", label: "体检与医疗", bg: "#fef2f2", fg: "#b91c1c", border: "#fecaca" },
  { key: "policy", label: "保单与核保理赔", bg: "#ecfdf5", fg: "#047857", border: "#a7f3d0" },
  { key: "proposal", label: "方案与计划书", bg: "#eff6ff", fg: "#1d4ed8", border: "#bfdbfe" },
  { key: "identity_cert", label: "身份与资质证件", bg: "#fffbeb", fg: "#b45309", border: "#fde68a" },
  { key: "contract_finance", label: "合同与财务票据", bg: "#eef2ff", fg: "#4338ca", border: "#c7d2fe" },
  { key: "spreadsheet", label: "表格与数据", bg: "#f0fdf4", fg: "#15803d", border: "#bbf7d0" },
  { key: "presentation", label: "演示与讲义", bg: "#fff7ed", fg: "#c2410c", border: "#fed7aa" },
  { key: "document", label: "文档与资料", bg: "#f1f5f9", fg: "#334155", border: "#cbd5e1" },
  { key: "media_av", label: "音视频与媒体", bg: "#faf5ff", fg: "#7e22ce", border: "#e9d5ff" },
  { key: "archive_other", label: "压缩包与附件", bg: "#f8fafc", fg: "#475569", border: "#e2e8f0" },
];
const EXCHANGE_CAT_STYLE_BY_KEY = Object.fromEntries(EXCHANGE_FILE_CATEGORIES.map((x) => [x.key, x]));

type DetailTab = "followups" | "family_medical" | "policies" | "proposals" | "kb";

export default function CrmCustomers(
  c: Ctx & {
    initialCustomerId?: string;
    onConsumeInitialCustomer?: () => void;
    initialLevelFilter?: string;
    onConsumeInitialLevel?: () => void;
  },
) {
  const [customers, setCustomers] = useState<Row[]>([]);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [levelFilter, setLevelFilter] = useState(c.initialLevelFilter || "");
  const [selectedId, setSelectedId] = useState<string>(c.initialCustomerId || "");
  const [detail, setDetail] = useState<Row | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [tab, setTab] = useState<DetailTab>("followups");

  // Create/Edit customer modal
  const [custModal, setCustModal] = useState<{ mode: "create" | "edit"; data: Row } | null>(null);

  // Followup form
  const [fuType, setFuType] = useState("manual");
  const [fuSummary, setFuSummary] = useState("");
  const [fuRaw, setFuRaw] = useState("");
  const [fuNextDate, setFuNextDate] = useState("");
  const [fuSyncKb, setFuSyncKb] = useState(false);
  const [editingFu, setEditingFu] = useState<Row | null>(null);

  // Family member modal
  const [memberModal, setMemberModal] = useState<Row | null>(null);

  // Medical report form
  const [medMemberId, setMedMemberId] = useState("");
  const [medDate, setMedDate] = useState("");
  const [medText, setMedText] = useState("");
  const [medFile, setMedFile] = useState<File | null>(null);
  const [refreshMedModal, setRefreshMedModal] = useState<{ id: string; appendText: string } | null>(null);

  // Policy modal
  const [policyModal, setPolicyModal] = useState<Row | null>(null);
  const [policyFile, setPolicyFile] = useState<File | null>(null);

  // Proposal AI & Upload
  const [proposalDemand, setProposalDemand] = useState("");
  const [proposalBusy, setProposalBusy] = useState(false);
  const [uploadPropTitle, setUploadPropTitle] = useState("");
  const [uploadPropFile, setUploadPropFile] = useState<File | null>(null);
  const [kbPreview, setKbPreview] = useState<Row | null>(null);
  const [kbFilter, setKbFilter] = useState<string>("all");
  const [kbSenderRole, setKbSenderRole] = useState<"customer" | "self">("customer");
  const [kbUploadCategory, setKbUploadCategory] = useState<string>("auto");
  const [kbUploadNote, setKbUploadNote] = useState("");
  const [kbUploading, setKbUploading] = useState(false);
  const [syncingFolder, setSyncingFolder] = useState(false);
  const [syncProgress, setSyncProgress] = useState<WechatDailySyncProgress | null>(null);
  const [syncScope, setSyncScope] = useState<"list" | "customer">("list");
  const [analyzingIntent, setAnalyzingIntent] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Row | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [lastListSyncAt, setLastListSyncAt] = useState<string>("");

  function loadList(keepSelection = true) {
    setLoading(true);
    const params = new URLSearchParams();
    if (q.trim()) params.set("q", q.trim());
    if (sourceFilter) params.set("source", sourceFilter);
    if (levelFilter) params.set("follow_level", levelFilter);
    const qs = params.toString() ? `?${params.toString()}` : "";
    api<Row[]>(`/crm/customers${qs}`)
      .then((list) => {
        const rows = Array.isArray(list) ? list : [];
        setCustomers(rows);
        if (!keepSelection || !selectedId || !rows.some((r) => r.id === selectedId)) {
          if (c.initialCustomerId && rows.some((r) => r.id === c.initialCustomerId)) {
            setSelectedId(c.initialCustomerId);
          } else if (rows.length && !selectedId) {
            setSelectedId(rows[0].id);
          }
        }
      })
      .catch((e) => c.notify(getError(e)))
      .finally(() => setLoading(false));
  }

  function loadDetail(id: string) {
    if (!id) {
      setDetail(null);
      return;
    }
    setDetailLoading(true);
    api<Row>(`/crm/customers/${encodeURIComponent(id)}`)
      .then(setDetail)
      .catch((e) => {
        setDetail(null);
        c.notify(getError(e));
      })
      .finally(() => setDetailLoading(false));
  }

  useEffect(() => {
    if (c.initialCustomerId) {
      setSelectedId(c.initialCustomerId);
      c.onConsumeInitialCustomer?.();
    }
  }, [c.initialCustomerId]);

  useEffect(() => {
    if (c.initialLevelFilter) {
      setLevelFilter(c.initialLevelFilter);
      c.onConsumeInitialLevel?.();
    }
  }, [c.initialLevelFilter]);

  useEffect(() => {
    loadList();
  }, [q, sourceFilter, levelFilter, c.version]);

  useEffect(() => {
    api<Row>("/crm/wechat-sync/config")
      .then((cfg) => setLastListSyncAt(String(cfg?.last_sync_local_at || "")))
      .catch(() => {});
  }, [c.version]);

  useEffect(() => {
    setKbFilter("all");
    if (selectedId) loadDetail(selectedId);
    else setDetail(null);
  }, [selectedId, c.version]);

  const customer: Row | null = detail?.customer || null;
  const followups: Row[] = detail?.followups || [];
  const reports: Row[] = detail?.medical_reports || [];
  const policies: Row[] = detail?.policies || [];
  const proposals: Row[] = detail?.proposals || [];
  const kbDocs: Row[] = detail?.kb_docs || [];
  const familyMembers: Row[] = customer?.family_members || [];
  const totalPremium = policies.reduce((acc, p) => acc + Number(p.annual_premium || 0), 0);

  async function saveCustomerModal() {
    if (!custModal) return;
    const d = custModal.data;
    if (!String(d.name || d.wechat_name || "").trim()) {
      c.notify("请填写客户姓名或微信名称");
      return;
    }
    if (custModal.mode === "create") {
      const created = await c.run(() => post("/crm/customers", d), "已新建客户档案并在共享知识库建立专属目录");
      if (created?.id) {
        setCustModal(null);
        setSelectedId(created.id);
        loadList(false);
        loadDetail(created.id);
      }
    } else {
      await c.run(() => patch(`/crm/customers/${encodeURIComponent(d.id)}`, d), "已更新客户信息");
      setCustModal(null);
      loadList();
      loadDetail(d.id);
    }
  }

  function handleDeleteCustomer(id: string) {
    const target = customers.find((r) => r.id === id) || (customer && customer.id === id ? customer : null);
    setDeleteTarget(target || { id });
  }

  async function confirmDeleteCustomer() {
    if (!deleteTarget?.id) return;
    setDeleting(true);
    try {
      const id = String(deleteTarget.id);
      let ok = false;
      await c.run(async () => {
        await del(`/crm/customers/${encodeURIComponent(id)}`);
        ok = true;
      }, "已彻底删除该客户及关联文件夹、文件与沟通记录");
      if (ok) {
        setDeleteTarget(null);
        setSelectedId("");
        setDetail(null);
        loadList(false);
      }
    } finally {
      setDeleting(false);
    }
  }

  async function handlePurgeUntaggedCustomers() {
    if (!confirm("确定一键清理所有来源为非微信标签的客户（含群聊与无标签联系人），以及与之关联的知识库文件夹、往来文件、跟进沟通文字和本地导出目录吗？")) {
      return;
    }
    const res = await c.run(
      () => post("/crm/customers/purge-untagged", { remove_local_export_dir: true }),
      "已彻底清理所有非微信标签客户及关联文件夹与文字记录",
    );
    if (res) {
      setSelectedId("");
      setDetail(null);
      loadList(false);
    }
  }

  async function submitFollowup() {
    if (!customer || (!fuSummary.trim() && !fuRaw.trim())) {
      c.notify("请填写跟进总结或沟通纪要内容");
      return;
    }
    await c.run(
      () =>
        post(`/crm/customers/${encodeURIComponent(customer.id)}/followups`, {
          record_type: fuType,
          summary: fuSummary.trim(),
          raw_content: fuRaw.trim(),
          next_follow_up_at: fuNextDate || undefined,
          sync_to_kb: fuSyncKb || fuType === "meeting_minutes",
        }),
      "已保存跟进记录",
    );
    setFuSummary("");
    setFuRaw("");
    setFuNextDate("");
    loadList();
    loadDetail(customer.id);
  }

  async function submitEditFollowup() {
    if (!editingFu || !customer) return;
    await c.run(
      () =>
        patch(`/crm/followups/${encodeURIComponent(editingFu.id)}`, {
          summary: editingFu.summary,
          raw_content: editingFu.raw_content,
          next_follow_up_at: editingFu.next_follow_up_at || null,
        }),
      "已更新该条跟进记录",
    );
    setEditingFu(null);
    loadDetail(customer.id);
  }

  async function saveFamilyMember() {
    if (!memberModal || !customer) return;
    if (!String(memberModal.name || "").trim()) {
      c.notify("请填写家庭成员姓名或称呼");
      return;
    }
    if (memberModal.id) {
      await c.run(
        () => patch(`/crm/customers/${encodeURIComponent(customer.id)}/family-members/${encodeURIComponent(memberModal.id)}`, memberModal),
        "已更新家庭成员",
      );
    } else {
      await c.run(
        () => post(`/crm/customers/${encodeURIComponent(customer.id)}/family-members`, memberModal),
        "已新增家庭成员",
      );
    }
    setMemberModal(null);
    loadDetail(customer.id);
  }

  async function submitMedicalReport() {
    if (!customer) return;
    if (!medText.trim() && !medFile) {
      c.notify("请上传体检报告文件或粘贴体检异常内容");
      return;
    }
    const chosenMember = familyMembers.find((m) => m.id === medMemberId) || familyMembers[0];
    const fd = new FormData();
    fd.append("member_id", chosenMember?.id || "");
    fd.append("member_name", chosenMember?.name || customer.name || "本人");
    fd.append("relation", chosenMember?.relation || "本人");
    fd.append("report_date", medDate);
    fd.append("report_text", medText.trim());
    if (medFile) fd.append("file", medFile);
    await c.run(
      () => api(`/crm/customers/${encodeURIComponent(customer.id)}/medical-reports`, { method: "POST", body: fd }),
      "已上传体检报告并生成结构化异常总结（已同步至知识库）",
    );
    setMedText("");
    setMedFile(null);
    loadList();
    loadDetail(customer.id);
  }

  async function submitRefreshMedical() {
    if (!refreshMedModal || !customer) return;
    await c.run(
      () =>
        post(`/crm/medical-reports/${encodeURIComponent(refreshMedModal.id)}/refresh-summary`, {
          append_text: refreshMedModal.appendText,
        }),
      "已结合补充记录刷新最新体检异常总结并更新知识库",
    );
    setRefreshMedModal(null);
    loadDetail(customer.id);
  }

  async function submitPolicy() {
    if (!policyModal || !customer) return;
    if (!String(policyModal.product_name || "").trim()) {
      c.notify("请填写保单产品名称");
      return;
    }
    const fd = new FormData();
    for (const k of [
      "member_name",
      "relation",
      "category",
      "product_name",
      "insurer",
      "policy_no",
      "coverage_amount",
      "annual_premium",
      "payment_years",
      "effective_date",
      "renewal_date",
      "status",
      "notes",
    ]) {
      fd.append(k, String(policyModal[k] ?? ""));
    }
    if (policyFile) fd.append("file", policyFile);
    await c.run(
      () => api(`/crm/customers/${encodeURIComponent(customer.id)}/policies`, { method: "POST", body: fd }),
      "已添加家庭保单",
    );
    setPolicyModal(null);
    setPolicyFile(null);
    loadList();
    loadDetail(customer.id);
  }

  async function runProductRecommendation() {
    if (!customer) return;
    setProposalBusy(true);
    try {
      await c.run(
        () =>
          post(`/crm/customers/${encodeURIComponent(customer.id)}/proposals/recommend`, {
            demand_notes: proposalDemand.trim(),
          }),
        "已联动共享知识库 2-产品库生成智能保障配置方案",
      );
      setProposalDemand("");
      loadList();
      loadDetail(customer.id);
    } finally {
      setProposalBusy(false);
    }
  }

  async function submitUploadProposal() {
    if (!customer || !uploadPropFile) {
      c.notify("请选择要上传的方案文件（Excel / Word / PDF / 图片）");
      return;
    }
    const fd = new FormData();
    fd.append("title", uploadPropTitle.trim() || uploadPropFile.name);
    fd.append("file", uploadPropFile);
    await c.run(
      () => api(`/crm/customers/${encodeURIComponent(customer.id)}/proposals/upload`, { method: "POST", body: fd }),
      "已上传沟通方案文件",
    );
    setUploadPropTitle("");
    setUploadPropFile(null);
    loadList();
    loadDetail(customer.id);
  }

  function printProposal(prop: Row) {
    const win = window.open("", "_blank", "width=900,height=720");
    if (!win) {
      c.notify("浏览器拦截了打印窗口，请允许弹窗或复制 Markdown");
      return;
    }
    const escaped = String(prop.content_md || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/\n/g, "<br/>");
    win.document.write(
      `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>${prop.title}</title>` +
        `<style>body{font-family:"PingFang SC","Noto Sans SC",sans-serif;max-width:780px;margin:32px auto;line-height:1.75;color:#1e293b;padding:0 20px}h1{font-size:20px;border-bottom:2px solid #0f766e;padding-bottom:8px}.content{white-space:pre-wrap;font-size:14px}</style>` +
        `</head><body><h1>${prop.title}</h1><div class="content">${escaped}</div><script>window.print();</script></body></html>`,
    );
    win.document.close();
  }

  async function openKbDocPreview(docId: string) {
    try {
      const full = await api<Row>(`/knowledge/${encodeURIComponent(docId)}`);
      setKbPreview(full);
    } catch (e) {
      c.notify(getError(e));
    }
  }

  async function handleUploadExchangeFiles(fileList: FileList | null, inputEl?: HTMLInputElement | null) {
    if (!customer || !fileList || !fileList.length) return;
    setKbUploading(true);
    try {
      const fd = new FormData();
      for (const f of Array.from(fileList)) {
        fd.append("files", f);
      }
      fd.append("sender_role", kbSenderRole);
      fd.append("file_category", kbUploadCategory);
      fd.append("note", kbUploadNote.trim());
      const res = await api<Row>(`/crm/customers/${encodeURIComponent(customer.id)}/kb-files`, {
        method: "POST",
        body: fd,
      });
      const extraBits: string[] = [];
      if (Number(res.unpacked_files || 0) > 0) extraBits.push(`自动解压 ${res.unpacked_files} 份压缩包文件`);
      if (Number(res.policies_created || 0) > 0) extraBits.push(`归入家庭保单 ${res.policies_created} 条`);
      if (Number(res.medical_reports_created || 0) > 0) extraBits.push(`归入体检报告 ${res.medical_reports_created} 份`);
      if (Number(res.proposals_created || 0) > 0) extraBits.push(`归入方案 ${res.proposals_created} 份`);
      const extraText = extraBits.length ? `（${extraBits.join("、")}）` : "";
      c.notify(
        `已自动分类并归档 ${res.uploaded || fileList.length} 份往来文件/图片至共享知识库 ${customer.kb_category_path || "7-客户档案"}${extraText}`,
      );
      setKbUploadNote("");
      loadList();
      loadDetail(customer.id);
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setKbUploading(false);
      if (inputEl) inputEl.value = "";
    }
  }

  async function handleSyncWechatFolder(onlyCurrentCustomer = false) {
    setSyncScope(onlyCurrentCustomer ? "customer" : "list");
    setSyncingFolder(true);
    setSyncProgress({
      percent: 4,
      stage: "reading_folder",
      message: "正在扫描本地导出文件夹并读取客户聊天文件…",
    });
    try {
      const res = await syncLocalWechatFolderDaily(
        {
          contact_filter: onlyCurrentCustomer && customer?.wechat_name ? String(customer.wechat_name) : "",
          strict_tag_only: true,
        },
        (p) => setSyncProgress(p),
      );
      if (res?.sync_started_at) setLastListSyncAt(String(res.sync_started_at));
      if ((res?.customers_synced || 0) > 0) {
        const dispatchBits: string[] = [];
        if (Number(res.zip_unpacked_files || 0) > 0) dispatchBits.push(`解压拆解 ${res.zip_unpacked_files} 份压缩包文件`);
        if (Number(res.policies_imported || 0) > 0) dispatchBits.push(`归入保单 ${res.policies_imported} 条`);
        if (Number(res.medical_reports_imported || 0) > 0) dispatchBits.push(`归入体检报告 ${res.medical_reports_imported} 份`);
        if (Number(res.proposals_imported || 0) > 0) dispatchBits.push(`归入方案 ${res.proposals_imported} 份`);
        const dispatchSuffix = dispatchBits.length ? `；${dispatchBits.join("、")}` : "";
        c.notify(
          `同步成功（${res.sync_started_at || ""}）：已增量分析 ${res.customers_synced} 位有新聊天的客户，按天导入 ${res.days_created || 0} 天新记录（追加更新 ${res.days_updated || 0} 天${Number(res.customers_unchanged || 0) > 0 ? `，${res.customers_unchanged} 位无新内容已跳过` : ""}）${dispatchSuffix}！`,
        );
        loadList();
        const nextId = selectedId || res.customers?.[0]?.customer_id || "";
        if (nextId) {
          setSelectedId(nextId);
          loadDetail(nextId);
        }
      } else {
        c.notify(res?.message || "保存目录中暂未发现新的聊天记录，可先前往「微信与 WorkBuddy 同步」选择目录");
      }
      window.setTimeout(() => {
        setSyncProgress((cur) => (cur?.done ? null : cur));
      }, 3500);
    } catch (e) {
      setSyncProgress(null);
      c.notify(getError(e));
    } finally {
      setSyncingFolder(false);
    }
  }

  async function handleReanalyzeCustomerIntent() {
    if (!customer) return;
    setAnalyzingIntent(true);
    try {
      await post(`/crm/customers/${encodeURIComponent(customer.id)}/analyze-intent`, {});
      c.notify(`已根据全部按天聊天与跟进记录刷新「${customer.name || customer.wechat_name}」的想法思路与意图分析`);
      loadDetail(customer.id);
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setAnalyzingIntent(false);
    }
  }

  const untaggedCount = customers.filter(
    (r) =>
      String(r.wechat_id || "").toLowerCase().endsWith("@chatroom") ||
      !Array.isArray(r.wechat_tags) ||
      r.wechat_tags.length === 0,
  ).length;

  return (
    <>
      <div className="crm-master-detail">
        {/* Left pane: Customer Directory List */}
        <div className="card crm-list-pane">
          <div className="crm-list-pane-head">
            <strong style={{ fontSize: 15 }}>客户列表（{customers.length}）</strong>
            <div className="crm-list-pane-actions">
              {untaggedCount > 0 && (
                <button
                  type="button"
                  onClick={() => void handlePurgeUntaggedCustomers()}
                  title="一键清理非微信标签来源的客户（含群聊与未打标签会话）及关联文件夹、文件与沟通记录"
                  style={{ color: "#b91c1c", borderColor: "#fecaca", background: "#fef2f2" }}
                >
                  <Trash2 size={13} /> 清理非标签 ({untaggedCount})
                </button>
              )}
              <button
                onClick={() => void handleSyncWechatFolder(false)}
                disabled={syncingFolder}
                title={`仅按微信通讯录标签增量读取约定文件夹中的客户聊天：只导入上次同步之后的新内容${lastListSyncAt ? `（上次同步：${lastListSyncAt}）` : ""}`}
                data-testid="crm-sync-folder-btn"
              >
                <RefreshCw size={13} />{" "}
                {syncingFolder ? `同步中 ${Math.round(syncProgress?.percent ?? 4)}%` : "同步本地聊天"}
              </button>
              <button
                className="primary"
                onClick={() =>
                  setCustModal({
                    mode: "create",
                    data: {
                      name: "",
                      wechat_name: "",
                      wechat_remark: "",
                      source: "微信私域",
                      follow_level: "B-持续跟进",
                      deal_status: "潜在沟通",
                      next_follow_up_at: "",
                      wechat_tags: "",
                      budget: "",
                      summary: "",
                      initial_followup: "",
                    },
                  })
                }
              >
                <Plus size={14} /> 新建客户
              </button>
            </div>
          </div>

          <div className="crm-filter-stack">
            <div className="crm-search-box">
              <Search size={14} />
              <input
                placeholder="搜姓名 / 微信名 / 备注 / 标签…"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </div>
            <div className="crm-form-row-2">
              <select value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value)}>
                <option value="">全部来源</option>
                {SOURCES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
              <select value={levelFilter} onChange={(e) => setLevelFilter(e.target.value)}>
                <option value="">全部等级</option>
                {LEVELS.map((l) => (
                  <option key={l} value={l}>
                    {l}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {syncScope === "list" && syncProgress && <WechatSyncProgressBar progress={syncProgress} />}

          <div className="crm-row-sub" style={{ margin: "0 0 8px", fontSize: 12 }} data-testid="crm-last-sync-at">
            {lastListSyncAt
              ? `上次同步：${lastListSyncAt}（下次同步只导入该时间之后的新聊天）`
              : "尚未同步：首次同步将导入文件夹中全部已打标签客户的聊天"}
          </div>

          {loading ? (
            <CartoonLoading compact text="加载客户中…" />
          ) : !customers.length ? (
            <Empty
              title="暂无客户档案"
              body="可点击上方「新建客户」，或通过「微信与 WorkBuddy 同步」自动从本地微信聊天记录导入。"
            />
          ) : (
            <div className="crm-customer-items">
              {customers.map((row) => (
                <button
                  type="button"
                  key={row.id}
                  className={"crm-customer-item " + (selectedId === row.id ? "active" : "")}
                  onClick={() => setSelectedId(row.id)}
                  title={`${row.name || row.wechat_name}（微信：${row.wechat_name} · ${row.follow_level} · ${row.deal_status}）`}
                >
                  <div className="crm-row-title">
                    <strong>{row.name || row.wechat_name}</strong>
                    <span className="crm-chip teal">
                      {Array.isArray(row.wechat_tags) && row.wechat_tags.length > 0
                        ? row.wechat_tags[0]
                        : row.source || "微信私域"}
                    </span>
                    {row.is_own === false && row.owner_name && (
                      <span className="crm-chip neutral" title="该客户档案属于其他账号（各账号分别同步与分析，数据互相独立）">
                        账号：{row.owner_name}
                      </span>
                    )}
                  </div>
                  <div className="crm-row-sub">
                    微信：{row.wechat_name} · {row.follow_level} · {row.deal_status}
                  </div>
                  <div className="crm-customer-mini-meta">
                    <span>跟进 {row.followup_count || 0}</span>
                    <span>家庭 {row.family_count || 0}</span>
                    <span>保单 {row.policy_count || 0}</span>
                    {row.next_follow_up_at && <span className="due">下次 {row.next_follow_up_at}</span>}
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Right pane: Customer 360 Detail */}
        <div className="crm-detail-pane">
          {!selectedId ? (
            <Card>
              <Empty
                title="请选择左侧客户查看 360° 档案"
                body="支持跟进记录、腾讯会议/录音豆纪要、家庭成员与体检报告 AI 总结、家庭保单续保、产品库智能推荐及共享知识库直达。"
              />
            </Card>
          ) : detailLoading && !customer ? (
            <Card>
              <CartoonLoading compact text="正在加载客户 360° 档案…" />
            </Card>
          ) : !customer ? (
            <Card>
              <Empty title="未找到该客户档案" body="请选择其他客户。" />
            </Card>
          ) : (
            <>
              <Card>
                <div className="crm-profile-header">
                  <div>
                    <div className="crm-row-title">
                      <h2 style={{ margin: 0, fontSize: 20 }}>{customer.name}</h2>
                      <span className="crm-chip teal">{customer.source || "微信私域"}</span>
                      <span className="crm-chip neutral">{customer.follow_level}</span>
                      <Badge value={customer.deal_status || "潜在沟通"} />
                      {customer.has_proposal && customer.deal_status !== "已出方案" && (
                        <span className="crm-chip good">已生成方案</span>
                      )}
                      {customer.is_own === false && customer.owner_name && (
                        <span className="crm-chip neutral" title="该档案属于其他账号，跟进、家庭成员与 AI 分析由该账号独立同步生成">
                          所属账号：{customer.owner_name}
                        </span>
                      )}
                    </div>
                    <p className="crm-row-sub" style={{ marginTop: 6 }}>
                      微信名称：<strong>{customer.wechat_name}</strong>
                      {customer.wechat_remark ? `（备注：${customer.wechat_remark}）` : ""} · 手机：
                      {customer.phone || "未登记"} · 预算：{customer.budget || "待确认"} · 下次跟进：
                      <strong>{customer.next_follow_up_at || "未设置"}</strong>
                    </p>
                    <p className="crm-row-sub">
                      共享知识库专属目录：<code>{customer.kb_category_path || "7-客户档案"}</code>
                      {customer.last_chat_sync_at && <> · 上次同步：{customer.last_chat_sync_at}</>}
                      {customer.last_chat_msg_at && <> · 已导入至：{customer.last_chat_msg_at}</>}
                      {Array.isArray(customer.wechat_tags) && customer.wechat_tags.length > 0 && (
                        <>
                          {" "}
                          · 标签：
                          {customer.wechat_tags.map((t: string) => (
                            <span key={t} className="crm-chip neutral" style={{ marginLeft: 4 }}>
                              {t}
                            </span>
                          ))}
                        </>
                      )}
                    </p>
                    {customer.summary && <p className="crm-profile-summary">{customer.summary}</p>}
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "flex-start" }}>
                    {customer.kb_category_id && c.can("knowledge") && (
                      <button onClick={() => c.go("knowledge", customer.kb_category_id)}>
                        <BookOpen size={14} /> 知识库档案
                      </button>
                    )}
                    {!customer.read_only && (
                      <>
                        <button
                          onClick={() =>
                            setCustModal({
                              mode: "edit",
                              data: {
                                ...customer,
                                wechat_tags: (customer.wechat_tags || []).join("，"),
                              },
                            })
                          }
                        >
                          <Pencil size={14} /> 编辑档案
                        </button>
                        <button onClick={() => void handleDeleteCustomer(customer.id)} title="删除客户">
                          <Trash2 size={14} />
                        </button>
                      </>
                    )}
                  </div>
                </div>

                <div className="crm-tabs">
                  {[
                    ["followups", `跟进与沟通纪要 (${followups.length})`, MessageSquareText],
                    ["family_medical", `家庭成员与体检报告 (${familyMembers.length}/${reports.length})`, HeartPulse],
                    ["policies", `家庭保单 (${policies.length})`, Shield],
                    ["proposals", `产品智能推荐与方案 (${proposals.length})`, Sparkles],
                    ["kb", `往来文件与图片库 (${kbDocs.length})`, BookOpen],
                  ].map(([key, label, Icon]: any) => (
                    <button
                      key={key}
                      className={"crm-tab " + (tab === key ? "active" : "")}
                      onClick={() => setTab(key)}
                    >
                      <Icon size={14} /> {label}
                    </button>
                  ))}
                </div>
              </Card>

              {/* TAB 1: Follow-ups & Meeting Minutes */}
              {tab === "followups" && (
                <>
                  <Card
                    title="AI 客户想法思路与沟通意图洞察"
                    subtitle="基于本地微信按天沟通记录（含语音转写）、往来文件正文（PDF/Word/Excel/PPT/ZIP）与图片 OCR 识别，实时剖析客户决策思路、真实意图与核心顾虑"
                    action={
                      !customer.read_only ? (
                        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                          <button onClick={() => void handleSyncWechatFolder(true)} disabled={syncingFolder}>
                            <RefreshCw size={13} />{" "}
                            {syncingFolder
                              ? `正在同步 ${Math.round(syncProgress?.percent ?? 4)}%`
                              : "实时同步该客户聊天"}
                          </button>
                          <button
                            className="primary"
                            onClick={() => void handleReanalyzeCustomerIntent()}
                            disabled={analyzingIntent || followups.length === 0}
                            data-testid="crm-analyze-intent-btn"
                          >
                            <Brain size={13} /> {analyzingIntent ? "正在深度分析…" : "重新分析想法与意图"}
                          </button>
                        </div>
                      ) : null
                    }
                  >
                    {syncScope === "customer" && syncProgress && (
                      <div style={{ marginBottom: 12 }}>
                        <WechatSyncProgressBar progress={syncProgress} />
                      </div>
                    )}
                    {customer.ai_insight ? (
                      <div
                        style={{
                          display: "grid",
                          gap: 10,
                          padding: "12px 14px",
                          borderRadius: 10,
                          background: "#f0fdfa",
                          border: "1px solid #99f6e4",
                          fontSize: 13.5,
                          lineHeight: 1.7,
                        }}
                      >
                        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                          <span className="crm-chip teal" style={{ fontWeight: 600 }}>
                            {customer.ai_insight.intent_level || "意图持续跟进"}
                          </span>
                          {customer.ai_insight.date_range && (
                            <span className="crm-row-sub">
                              涵盖日期：{customer.ai_insight.date_range}（共 {customer.ai_insight.total_days || 1} 天 /{" "}
                              {customer.ai_insight.total_messages || 0} 条消息）
                            </span>
                          )}
                          {Number(customer.ai_insight.analyzed_media_count || 0) > 0 && (
                            <span className="crm-chip good">
                              已融合 {customer.ai_insight.analyzed_media_count} 份文件/图片内容
                            </span>
                          )}
                        </div>
                        <div>
                          <strong>客户想法与决策思路：</strong>
                          {customer.ai_insight.thought_process}
                        </div>
                        <div>
                          <strong>真实沟通意图与信号：</strong>
                          {customer.ai_insight.intent_signals}
                        </div>
                        {Array.isArray(customer.ai_insight.key_concerns) && customer.ai_insight.key_concerns.length > 0 && (
                          <div>
                            <strong>核心顾虑 / 卡点：</strong>
                            {customer.ai_insight.key_concerns.map((kc: string, idx: number) => (
                              <span key={idx} className="crm-chip neutral" style={{ marginRight: 6 }}>
                                {kc}
                              </span>
                            ))}
                          </div>
                        )}
                        {customer.ai_insight.recommended_strategy && (
                          <div style={{ color: "#0f766e" }}>
                            <strong>下一步沟通切入策略：</strong>
                            {customer.ai_insight.recommended_strategy}
                          </div>
                        )}
                      </div>
                    ) : (
                      <div className="crm-row-sub">
                        暂未生成客户意图洞察。点击右上角「实时同步该客户聊天」从约定导出目录按天导入聊天记录，或在已有跟进记录后点击「重新分析想法与意图」即可一键生成。
                      </div>
                    )}
                  </Card>

                  <Card title="按天跟进时间轴与沟通纪要" subtitle="微信聊天记录按日期（YYYY-MM-DD）自动分天归档于此，同时支持手工跟进与会议纪要">
                  {!customer.read_only && (
                    <div className="crm-subform">
                      <div className="crm-form-row-3">
                        <select value={fuType} onChange={(e) => setFuType(e.target.value)}>
                          <option value="manual">日常人工跟进</option>
                          <option value="meeting_minutes">腾讯会议 / 飞书录音豆沟通纪要</option>
                          <option value="proposal_comm">产品方案沟通记录</option>
                        </select>
                        <input
                          type="date"
                          value={fuNextDate}
                          onChange={(e) => setFuNextDate(e.target.value)}
                          title="下次跟进日期（可选）"
                        />
                        <label className="crm-checkbox-label">
                          <input
                            type="checkbox"
                            checked={fuSyncKb || fuType === "meeting_minutes"}
                            onChange={(e) => setFuSyncKb(e.target.checked)}
                          />
                          <span>同步归档至知识库 7-客户档案</span>
                        </label>
                      </div>
                      <input
                        placeholder="一句话结论性总结（例如：1.0方案已沟通，客户重点关注配偶甲状腺结节核保）"
                        value={fuSummary}
                        onChange={(e) => setFuSummary(e.target.value)}
                      />
                      <textarea
                        rows={3}
                        placeholder="详细沟通记录 / 粘贴腾讯会议或飞书录音豆 Markdown 纪要（可选）…"
                        value={fuRaw}
                        onChange={(e) => setFuRaw(e.target.value)}
                      />
                      <div style={{ display: "flex", justifyContent: "flex-end" }}>
                        <button className="primary" onClick={() => void submitFollowup()}>
                          <Plus size={14} /> 保存跟进 / 纪要
                        </button>
                      </div>
                    </div>
                  )}

                  {followups.length ? (
                    <div className="crm-timeline">
                      {followups.map((fu) => (
                        <div className="crm-timeline-item" key={fu.id}>
                          <div className="crm-timeline-head">
                            <div className="crm-row-title">
                              <strong>{fu.contact_date || fmt(fu.created_at)}</strong>
                              <span className="crm-chip teal">
                                {fu.record_type === "wechat_daily"
                                  ? `微信按天记录${fu.message_count ? ` · ${fu.message_count}条` : ""}`
                                  : fu.record_type === "wechat_ai"
                                    ? "微信AI归纳"
                                    : fu.record_type === "meeting_minutes"
                                      ? "会议/录音纪要"
                                      : fu.record_type === "proposal_comm"
                                        ? "方案沟通"
                                        : "人工跟进"}
                              </span>
                              {fu.source_ref && <span className="crm-row-sub">{fu.source_ref}</span>}
                            </div>
                            <div style={{ display: "flex", gap: 6 }}>
                              {fu.kb_doc_id && (
                                <button className="text-button" onClick={() => void openKbDocPreview(fu.kb_doc_id)}>
                                  查看知识库归档
                                </button>
                              )}
                              {!customer.read_only && (
                                <>
                                  <button
                                    className="text-button"
                                    onClick={() => setEditingFu({ ...fu })}
                                    title="当日跟进多次可直接编辑追加"
                                  >
                                    编辑/追加
                                  </button>
                                  <button
                                    className="text-button"
                                    onClick={async () => {
                                      await c.run(() => del(`/crm/followups/${encodeURIComponent(fu.id)}`), "已删除跟进记录");
                                      loadDetail(customer.id);
                                    }}
                                  >
                                    删除
                                  </button>
                                </>
                              )}
                            </div>
                          </div>
                          <p className="crm-timeline-summary">{fu.summary}</p>
                          {(fu.thought_analysis || fu.intent_analysis) && (
                            <div
                              style={{
                                fontSize: 12.5,
                                background: "#f8fafc",
                                border: "1px solid #e2e8f0",
                                borderRadius: 8,
                                padding: "8px 10px",
                                marginBottom: 6,
                                display: "grid",
                                gap: 4,
                              }}
                            >
                              {fu.thought_analysis && (
                                <div>
                                  <strong>当日客户想法：</strong>
                                  {fu.thought_analysis}
                                </div>
                              )}
                              {fu.intent_analysis && (
                                <div>
                                  <strong>当日客户意图：</strong>
                                  {fu.intent_analysis}
                                </div>
                              )}
                            </div>
                          )}
                          {fu.next_action && <p className="crm-row-sub">下一步建议：{fu.next_action}</p>}
                          {fu.raw_content && (
                            <details>
                              <summary className="crm-details-summary">
                                {fu.record_type === "wechat_daily"
                                  ? `展开 ${fu.contact_date || "当日"} 完整微信聊天记录（含语音转写）`
                                  : "展开原始纪要 / 聊天节选"}
                              </summary>
                              <pre className="crm-code-pre">{fu.raw_content}</pre>
                            </details>
                          )}
                        </div>
                      ))}
                    </div>
                  ) : (
                    <Empty title="暂无跟进记录" body="点击上方「实时同步该客户聊天」按天导入微信聊天记录，或在表单录入沟通跟进。" />
                  )}
                </Card>
                </>
              )}

              {/* TAB 2: Family Members & Medical Reports */}
              {tab === "family_medical" && (() => {
                const medicalKbDocs = kbDocs.filter((d) => String(d.file_category || "") === "medical");
                const medicalZipDocs = medicalKbDocs.filter((d) => String(d.file_ext || "").toLowerCase() === ".zip");
                const medicalItemDocs = medicalKbDocs.filter((d) => String(d.file_ext || "").toLowerCase() !== ".zip");
                const medicalImgDocs = medicalItemDocs.filter((d) => d.media_kind === "image");
                const medicalFileDocs = medicalItemDocs.filter((d) => d.media_kind !== "image");
                return (
                <>
                  <Card
                    title="家庭成员档案"
                    subtitle="按家庭成员维护年龄、职业与基础体况，体检异常会自动同步回填至成员体况备注"
                    action={
                      !customer.read_only ? (
                        <button
                          className="primary"
                          onClick={() =>
                            setMemberModal({ name: "", relation: "配偶", age: "", occupation: "", health_notes: "" })
                          }
                        >
                          <UserPlus size={14} /> 添加家庭成员
                        </button>
                      ) : null
                    }
                  >
                    <div className="crm-member-grid">
                      {familyMembers.map((m) => (
                        <div className="crm-member-card" key={m.id}>
                          <div className="crm-row-title">
                            <strong>{m.name}</strong>
                            <span className="crm-chip neutral">{m.relation || "家人"}</span>
                            {m.age && <span className="crm-row-sub">{m.age}岁</span>}
                          </div>
                          <p className="crm-row-sub">职业：{m.occupation || "未填写"}</p>
                          <p className="crm-row-sub">
                            体况备注：
                            {m.health_notes ? (
                              <strong style={{ color: "#b45309", fontWeight: 600 }}>{m.health_notes}</strong>
                            ) : (
                              "暂无异常备注"
                            )}
                          </p>
                          {!customer.read_only && (
                            <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                              <button className="text-button" onClick={() => setMemberModal({ ...m })}>
                                编辑
                              </button>
                              <button
                                className="text-button"
                                onClick={async () => {
                                  await c.run(
                                    () =>
                                      del(
                                        `/crm/customers/${encodeURIComponent(customer.id)}/family-members/${encodeURIComponent(m.id)}`,
                                      ),
                                    "已移除家庭成员",
                                  );
                                  loadDetail(customer.id);
                                }}
                              >
                                移除
                              </button>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </Card>

                  <Card
                    title={`体检报告 AI 异常总结与归类原件（${reports.length} 份总结 · ${medicalKbDocs.length} 份归类文件）`}
                    subtitle="微信同步及压缩包解压出的体检报告、病理单、复查影像自动归类于此，支持直接预览大图、查看 OCR 文字与下载原件"
                  >
                    {reports.length ? (
                      <div className="crm-timeline" style={{ marginBottom: 16 }}>
                        {reports.map((rep) => (
                          <div className="crm-timeline-item" key={rep.id}>
                            <div className="crm-timeline-head">
                              <div className="crm-row-title">
                                <strong>{rep.title}</strong>
                                <span className="crm-chip neutral">
                                  {rep.member_name}（{rep.relation}）
                                </span>
                                <span className="crm-row-sub">
                                  已更新 {rep.updated_count || 1} 版 · {rep.report_date}
                                </span>
                              </div>
                              <div style={{ display: "flex", gap: 6, flexWrap: "nowrap", alignItems: "center" }}>
                                {rep.file_id && (
                                  <a className="crm-btn-link small" href={`/api/crm/files/${rep.file_id}`} download>
                                    <Download size={12} /> 下载原件
                                  </a>
                                )}
                                {!customer.read_only && (
                                  <>
                                    <button
                                      onClick={() => setRefreshMedModal({ id: rep.id, appendText: "" })}
                                      title="补充新复查报告并一键刷新合并最新异常总结"
                                    >
                                      <RefreshCw size={12} /> 增量更新总结
                                    </button>
                                    <button
                                      onClick={async () => {
                                        await c.run(
                                          () => del(`/crm/medical-reports/${encodeURIComponent(rep.id)}`),
                                          "已删除体检报告",
                                        );
                                        loadDetail(customer.id);
                                      }}
                                    >
                                      <Trash2 size={12} />
                                    </button>
                                  </>
                                )}
                              </div>
                            </div>

                            {Array.isArray(rep.abnormal_items) && rep.abnormal_items.length > 0 && (
                              <div className="crm-sync-detail-chips" style={{ margin: "8px 0" }}>
                                {rep.abnormal_items.map((ab: Row, i: number) => (
                                  <span
                                    key={i}
                                    className={
                                      "crm-chip " +
                                      (ab.severity === "高关注"
                                        ? "danger"
                                        : ab.severity === "中度观察"
                                          ? "warn"
                                          : "neutral")
                                    }
                                  >
                                    {ab.item}（{ab.severity}）
                                  </span>
                                ))}
                              </div>
                            )}

                            <pre className="crm-code-pre">{rep.ai_summary}</pre>
                          </div>
                        ))}
                      </div>
                    ) : !medicalKbDocs.length ? (
                      <Empty title="暂无体检报告" body="同步微信含体检报告压缩包或手动上传家庭成员体检报告后，AI 将自动解压归类并沉淀结构化异常总结。" />
                    ) : null}

                    {/* Categorized Medical Original Files & Images right inside Medical Reports Tab */}
                    {medicalKbDocs.length > 0 && (
                      <div
                        style={{
                          border: "1px solid #fecaca",
                          borderRadius: 10,
                          background: "#fff",
                          overflow: "hidden",
                          marginBottom: 16,
                        }}
                      >
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            flexWrap: "wrap",
                            gap: 8,
                            padding: "10px 14px",
                            background: "#fef2f2",
                            borderBottom: "1px solid #fecaca",
                          }}
                        >
                          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                            <HeartPulse size={15} style={{ color: "#b91c1c" }} />
                            <strong style={{ fontSize: 13.5, color: "#b91c1c" }}>
                              已归类体检与病历原件（共 {medicalItemDocs.length || medicalKbDocs.length} 份
                              {medicalZipDocs.length > 0 ? ` · 含 ${medicalZipDocs.length} 个原始压缩包` : ""}）
                            </strong>
                          </div>
                          {medicalZipDocs.length > 0 && (
                            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                              {medicalZipDocs.map((z) =>
                                z.crm_file_id ? (
                                  <a
                                    key={z.id}
                                    className="crm-btn-link small"
                                    href={`/api/crm/files/${encodeURIComponent(z.crm_file_id)}`}
                                    download
                                  >
                                    <Download size={12} /> 打包下载 {z.file_name}
                                  </a>
                                ) : null,
                              )}
                            </div>
                          )}
                        </div>

                        <div style={{ padding: 12, display: "grid", gap: 12 }}>
                          {medicalImgDocs.length > 0 && (
                            <div
                              style={{
                                display: "grid",
                                gridTemplateColumns: "repeat(auto-fill, minmax(168px, 1fr))",
                                gap: 10,
                              }}
                            >
                              {medicalImgDocs.map((img) => (
                                <div
                                  key={img.id}
                                  style={{
                                    border: "1px solid #e2e8f0",
                                    borderRadius: 8,
                                    overflow: "hidden",
                                    background: "#fff",
                                    display: "flex",
                                    flexDirection: "column",
                                  }}
                                >
                                  {img.crm_file_id ? (
                                    <button
                                      type="button"
                                      onClick={() => void openKbDocPreview(img.id)}
                                      style={{
                                        padding: 0,
                                        border: 0,
                                        borderRadius: 0,
                                        background: "#f8fafc",
                                        height: 118,
                                        width: "100%",
                                        overflow: "hidden",
                                      }}
                                      title="点击查看大图与 OCR 识别文字"
                                    >
                                      <img
                                        src={`/api/crm/files/${encodeURIComponent(img.crm_file_id)}?inline=1`}
                                        alt={img.file_name || img.title}
                                        loading="lazy"
                                        style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
                                      />
                                    </button>
                                  ) : null}
                                  <div style={{ padding: "7px 8px", display: "grid", gap: 4, fontSize: 12 }}>
                                    <div
                                      style={{
                                        fontWeight: 600,
                                        color: "#1e293b",
                                        overflow: "hidden",
                                        textOverflow: "ellipsis",
                                        whiteSpace: "nowrap",
                                      }}
                                      title={img.file_name || img.title}
                                    >
                                      {img.file_name || img.title}
                                    </div>
                                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 4 }}>
                                      <button
                                        type="button"
                                        className="text-button"
                                        style={{ padding: 0, fontSize: 11.5 }}
                                        onClick={() => void openKbDocPreview(img.id)}
                                      >
                                        {img.has_extracted_text ? "看图/OCR" : "查看大图"}
                                      </button>
                                      {img.crm_file_id && (
                                        <a
                                          className="crm-btn-link small"
                                          href={`/api/crm/files/${encodeURIComponent(img.crm_file_id)}`}
                                          download
                                        >
                                          <Download size={11} /> 下载
                                        </a>
                                      )}
                                    </div>
                                  </div>
                                </div>
                              ))}
                            </div>
                          )}

                          {medicalFileDocs.length > 0 && (
                            <div className="crm-kb-file-table-wrap">
                              <table className="crm-kb-file-table">
                                <thead>
                                  <tr>
                                    <th className="crm-kb-col-name">体检 / 病历文件</th>
                                    <th className="crm-kb-col-time">时间</th>
                                    <th className="crm-kb-col-actions">操作</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {medicalFileDocs.map((d) => (
                                    <tr key={d.id}>
                                      <td className="crm-kb-col-name">
                                        <strong>{d.file_name || d.title}</strong>
                                        {d.context_note && <div className="crm-row-sub">{d.context_note}</div>}
                                      </td>
                                      <td className="crm-kb-col-time">{d.sent_at || fmt(d.updated_at)}</td>
                                      <td className="crm-kb-col-actions">
                                        <div className="crm-kb-actions-row">
                                          <button
                                            type="button"
                                            className="text-button"
                                            onClick={() => void openKbDocPreview(d.id)}
                                          >
                                            查看详情
                                          </button>
                                          {d.crm_file_id && (
                                            <a
                                              className="crm-btn-link small"
                                              href={`/api/crm/files/${encodeURIComponent(d.crm_file_id)}`}
                                              download
                                            >
                                              <Download size={12} /> 下载原件
                                            </a>
                                          )}
                                        </div>
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          )}
                        </div>
                      </div>
                    )}

                    {!customer.read_only && (
                      <div className="crm-subform">
                        <div style={{ fontWeight: 600, fontSize: 13, color: "#334155" }}>
                          手动补充上传体检报告（支持 PDF / Word / Excel / ZIP 压缩包 / 体检照片）
                        </div>
                        <div className="crm-form-row-3">
                          <select value={medMemberId} onChange={(e) => setMedMemberId(e.target.value)}>
                            {familyMembers.map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.name}（{m.relation}）
                              </option>
                            ))}
                          </select>
                          <input
                            type="date"
                            value={medDate}
                            onChange={(e) => setMedDate(e.target.value)}
                            title="体检日期"
                          />
                          <input
                            type="file"
                            accept=".pdf,.docx,.doc,.xlsx,.xls,.zip,.md,.txt,.rtf,.png,.jpg,.jpeg,.webp"
                            onChange={(e) => setMedFile(e.target.files?.[0] || null)}
                          />
                        </div>
                        <textarea
                          rows={3}
                          placeholder="粘贴体检报告异常结论（如：甲状腺右叶见4mm结节 TI-RADS 3级，轻度脂肪肝，甘油三酯偏高…）"
                          value={medText}
                          onChange={(e) => setMedText(e.target.value)}
                        />
                        <div style={{ display: "flex", justifyContent: "flex-end" }}>
                          <button className="primary" onClick={() => void submitMedicalReport()}>
                            <HeartPulse size={14} /> 上传并生成体检异常总结
                          </button>
                        </div>
                      </div>
                    )}
                  </Card>
                </>
                );
              })()}

              {/* TAB 3: Family Policies */}
              {tab === "policies" && (
                <Card
                  title="家庭保单与续保提醒"
                  subtitle={`在管保单 ${policies.length} 单 · 家庭年缴总保费 ¥${totalPremium.toLocaleString()} · 未来 30 天到期保单自动进入看板预警`}
                  action={
                    !customer.read_only ? (
                      <button
                        className="primary"
                        onClick={() => {
                          setPolicyFile(null);
                          setPolicyModal({
                            member_name: familyMembers[0]?.name || customer.name || "本人",
                            relation: familyMembers[0]?.relation || "本人",
                            category: "医疗险",
                            product_name: "",
                            insurer: "",
                            policy_no: "",
                            coverage_amount: "",
                            annual_premium: "",
                            payment_years: "",
                            effective_date: "",
                            renewal_date: "",
                            status: "生效中",
                            notes: "",
                          });
                        }}
                      >
                        <Plus size={14} /> 录入家庭保单
                      </button>
                    ) : null
                  }
                >
                  {policies.length ? (
                    <table>
                      <thead>
                        <tr>
                          <th>被保人</th>
                          <th>险种 / 产品</th>
                          <th>保险公司</th>
                          <th>保额</th>
                          <th>年交保费</th>
                          <th>下次续保/到期日</th>
                          <th>状态</th>
                          <th>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {policies.map((pol) => (
                          <tr key={pol.id}>
                            <td>
                              <strong>{pol.member_name}</strong>
                              <div className="crm-row-sub">{pol.relation}</div>
                            </td>
                            <td>
                              <span className="crm-chip teal">{pol.category}</span>{" "}
                              <strong>{pol.product_name}</strong>
                              {pol.policy_no && <div className="crm-row-sub">保单号：{pol.policy_no}</div>}
                            </td>
                            <td>{pol.insurer || "—"}</td>
                            <td>{pol.coverage_amount || "—"}</td>
                            <td>¥{Number(pol.annual_premium || 0).toLocaleString()}</td>
                            <td>{pol.renewal_date || "—"}</td>
                            <td>
                              <Badge value={pol.status || "生效中"} />
                            </td>
                            <td>
                              <div style={{ display: "flex", gap: 6 }}>
                                {pol.file_id && (
                                  <a className="crm-btn-link small" href={`/api/crm/files/${pol.file_id}`} download>
                                    <Download size={12} /> 保单
                                  </a>
                                )}
                                {!customer.read_only && (
                                  <button
                                    className="text-button"
                                    onClick={async () => {
                                      await c.run(() => del(`/crm/policies/${encodeURIComponent(pol.id)}`), "已删除保单");
                                      loadDetail(customer.id);
                                    }}
                                  >
                                    删除
                                  </button>
                                )}
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : (
                    <Empty
                      title="暂无家庭保单记录"
                      body="记录父母、配偶及子女的已有保单，方便后续做保单体检、缺口诊断与到期续保提醒。"
                    />
                  )}
                </Card>
              )}

              {/* TAB 4: Product Recommendation & Proposals */}
              {tab === "proposals" && (
                <>
                  <Card
                    title="AI 联动「2-产品库」智能推荐与出方案"
                    subtitle="自动结合该客户家庭成员、体检报告异常、已有保单及共享知识库 2-产品库条款，输出排版清晰的可打印方案"
                  >
                    <div className="crm-subform">
                      <textarea
                        rows={2}
                        placeholder="补充本次方案要求（如：一家三口年预算1.2万，老公甲状腺结节3级，希望优先配齐百万医疗和重疾险对比表）…"
                        value={proposalDemand}
                        onChange={(e) => setProposalDemand(e.target.value)}
                      />
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                        <span className="crm-row-sub">
                          自动检索共享知识库 <code>2-产品库</code> 与 <code>1-老板说明书</code>，方案同步归档至{" "}
                          <code>{customer.kb_category_path}</code>
                        </span>
                        <button
                          className="primary"
                          onClick={() => void runProductRecommendation()}
                          disabled={proposalBusy || customer.read_only}
                        >
                          <Sparkles size={14} /> {proposalBusy ? "正在匹配产品库并生成方案…" : "AI 智能匹配产品并出方案"}
                        </button>
                      </div>
                    </div>

                    {!customer.read_only && (
                      <div className="crm-upload-proposal-row">
                        <strong>或上传已有沟通方案文件（Excel / Word / PDF / 图片）：</strong>
                        <input
                          placeholder="方案标题（可选，如：一家四口1.0配置表）"
                          value={uploadPropTitle}
                          onChange={(e) => setUploadPropTitle(e.target.value)}
                        />
                        <input
                          type="file"
                          accept=".xlsx,.xls,.csv,.docx,.doc,.pdf,.png,.jpg,.jpeg,.md"
                          onChange={(e) => setUploadPropFile(e.target.files?.[0] || null)}
                        />
                        <button onClick={() => void submitUploadProposal()}>
                          <Upload size={14} /> 上传留存
                        </button>
                      </div>
                    )}
                  </Card>

                  <Card title={`已留存方案（${proposals.length}）`}>
                    {proposals.length ? (
                      <div className="crm-timeline">
                        {proposals.map((prop) => (
                          <div className="crm-timeline-item" key={prop.id}>
                            <div className="crm-timeline-head">
                              <div className="crm-row-title">
                                <FileText size={15} />
                                <strong>{prop.title}</strong>
                                <span className="crm-chip teal">
                                  {prop.proposal_type === "ai_recommended" ? "AI产品库推荐方案" : "上传附件方案"}
                                </span>
                                <span className="crm-row-sub">{fmt(prop.created_at)}</span>
                              </div>
                              <div style={{ display: "flex", gap: 6 }}>
                                {prop.content_md && (
                                  <>
                                    <button onClick={() => printProposal(prop)}>
                                      <Printer size={13} /> 打印 / 导出PDF
                                    </button>
                                    <button
                                      onClick={() => {
                                        void navigator.clipboard?.writeText(prop.content_md);
                                        c.notify("已复制方案正文");
                                      }}
                                    >
                                      <Copy size={13} /> 复制
                                    </button>
                                  </>
                                )}
                                {prop.file_id && (
                                  <a className="crm-btn-link small" href={`/api/crm/files/${prop.file_id}`} download>
                                    <Download size={13} /> 下载 {prop.file_name}
                                  </a>
                                )}
                                {!customer.read_only && (
                                  <button
                                    onClick={async () => {
                                      await c.run(
                                        () => del(`/crm/proposals/${encodeURIComponent(prop.id)}`),
                                        "已删除方案",
                                      );
                                      loadDetail(customer.id);
                                    }}
                                  >
                                    <Trash2 size={13} />
                                  </button>
                                )}
                              </div>
                            </div>
                            {Array.isArray(prop.matched_kb_titles) && prop.matched_kb_titles.length > 0 && (
                              <p className="crm-row-sub" style={{ marginTop: 6 }}>
                                引用共享知识库产品资料：{prop.matched_kb_titles.join("、")}
                              </p>
                            )}
                            {prop.content_md && <pre className="crm-code-pre">{prop.content_md}</pre>}
                          </div>
                        ))}
                      </div>
                    ) : (
                      <Empty title="暂无方案记录" body="点击上方按钮让 AI 联动产品库一键生成对比方案，或上传您的 Excel 家庭保障表。" />
                    )}
                  </Card>
                </>
              )}

              {/* TAB 5: Shared Knowledge Base Archive (Exchanged Files & Images with 10-Category Classification) */}
              {tab === "kb" && (() => {
                const getDocCatKey = (d: Row) =>
                  String(d.file_category || (d.media_kind === "image" ? "image" : "document"));
                const getDocCatLabel = (d: Row) =>
                  String(
                    d.file_category_label ||
                      EXCHANGE_CAT_STYLE_BY_KEY[getDocCatKey(d)]?.label ||
                      (d.media_kind === "image" ? "往来图片" : "文档与资料"),
                  );
                const imgDocs = kbDocs.filter((d) => getDocCatKey(d) === "image");
                const fileDocs = kbDocs.filter((d) => getDocCatKey(d) !== "image");

                // Count per non-image file category in canonical order
                const nonImageCatsWithCounts = EXCHANGE_FILE_CATEGORIES.filter((cat) => cat.key !== "image")
                  .map((cat) => ({
                    ...cat,
                    items: fileDocs.filter((d) => getDocCatKey(d) === cat.key),
                  }))
                  .filter((cat) => cat.items.length > 0);

                const shownImgDocs = kbFilter === "all" || kbFilter === "image" ? imgDocs : [];
                const shownFileGroups =
                  kbFilter === "image"
                    ? []
                    : kbFilter === "all" || kbFilter === "file"
                      ? nonImageCatsWithCounts
                      : nonImageCatsWithCounts.filter((g) => g.key === kbFilter);
                const totalShownCount =
                  shownImgDocs.length + shownFileGroups.reduce((acc, g) => acc + g.items.length, 0);

                const formatBytes = (b?: number) => {
                  if (!b || b <= 0) return "";
                  return b >= 1024 * 1024
                    ? `${(b / (1024 * 1024)).toFixed(1)} MB`
                    : `${Math.max(1, Math.round(b / 1024))} KB`;
                };
                const renderCatBadge = (catKey: string, catLabel: string) => {
                  const st = EXCHANGE_CAT_STYLE_BY_KEY[catKey] || EXCHANGE_CAT_STYLE_BY_KEY.document;
                  return (
                    <span
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        padding: "2px 8px",
                        borderRadius: 999,
                        fontSize: 11.5,
                        fontWeight: 600,
                        background: st.bg,
                        color: st.fg,
                        border: `1px solid ${st.border}`,
                        whiteSpace: "nowrap",
                      }}
                    >
                      {catLabel}
                    </span>
                  );
                };
                return (
                  <Card
                    title={`共享知识库往来文件与图片分类库：${customer.kb_category_path || "7-客户档案"}`}
                    subtitle="自动将微信互发图片、文件（PDF / Office / 视频 / 压缩包）及体检报告、保单、方案按业务语义与文件类型十类归档整理；日常聊天文字纪要统一在「跟进与沟通纪要」按天查看，绝不重复"
                    action={
                      customer.kb_category_id && c.can("knowledge") ? (
                        <button className="primary" onClick={() => c.go("knowledge", customer.kb_category_id)}>
                          <BookOpen size={14} /> 在共享知识库中管理此目录
                        </button>
                      ) : null
                    }
                  >
                    <Notice>
                      智能分类归档：除语音自动转文字与图片解密外，所有往来文件均按「体检与医疗 / 保单与核保理赔 / 方案与计划书 / 身份与资质证件 / 合同与财务票据 / 表格与数据 / 演示与讲义 / 文档与资料 / 音视频与媒体 / 压缩包与附件」自动归类至{" "}
                      <code>{customer.kb_category_path || "7-客户档案"}</code>，且启用隐私隔离。
                    </Notice>

                    <div
                      style={{
                        display: "grid",
                        gap: 10,
                        marginTop: 12,
                        marginBottom: 14,
                        padding: "10px 12px",
                        borderRadius: 10,
                        background: "#f8fafc",
                        border: "1px solid #e2e8f0",
                      }}
                    >
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                        {[
                          ["all", `全部资料 (${kbDocs.length})`],
                          ["image", `往来图片 (${imgDocs.length})`],
                          ["file", `往来文件 (${fileDocs.length})`],
                          ...nonImageCatsWithCounts.map((g) => [g.key, `${g.label} (${g.items.length})`]),
                        ].map(([k, label]) => (
                          <button
                            key={k}
                            type="button"
                            className={kbFilter === k ? "primary" : ""}
                            onClick={() => setKbFilter(k)}
                          >
                            {label}
                          </button>
                        ))}
                      </div>
                      <div className="crm-row-sub" style={{ margin: 0, fontSize: 12 }}>
                        全部资料 {kbDocs.length} 份 = 往来图片 {imgDocs.length} 张 + 往来文件 {fileDocs.length} 份
                        {nonImageCatsWithCounts.length > 0 &&
                          `（文件按类别：${nonImageCatsWithCounts.map((g) => `${g.label} ${g.items.length}`).join(" + ")}）`}
                      </div>

                      {!customer.read_only && (
                        <div
                          style={{
                            display: "flex",
                            gap: 8,
                            alignItems: "center",
                            flexWrap: "wrap",
                            paddingTop: 8,
                            borderTop: "1px dashed #cbd5e1",
                          }}
                        >
                          <select
                            value={kbSenderRole}
                            onChange={(e) => setKbSenderRole(e.target.value as "customer" | "self")}
                            aria-label="发送方向"
                            style={{ width: "auto" }}
                          >
                            <option value="customer">客户发送给我</option>
                            <option value="self">我发送给客户</option>
                          </select>
                          <select
                            value={kbUploadCategory}
                            onChange={(e) => setKbUploadCategory(e.target.value)}
                            aria-label="文件归档分类"
                            style={{ width: "auto" }}
                          >
                            <option value="auto">智能自动归类（推荐）</option>
                            {EXCHANGE_FILE_CATEGORIES.map((cat) => (
                              <option key={cat.key} value={cat.key}>
                                归入：{cat.label}
                              </option>
                            ))}
                          </select>
                          <input
                            placeholder="备注说明（可选）"
                            value={kbUploadNote}
                            onChange={(e) => setKbUploadNote(e.target.value)}
                            style={{ width: 170 }}
                          />
                          <label
                            className="crm-btn-link primary"
                            style={{
                              cursor: kbUploading ? "not-allowed" : "pointer",
                              background: "#2563eb",
                              color: "#fff",
                              borderColor: "#1d4ed8",
                              padding: "6px 12px",
                              borderRadius: 7,
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 6,
                              fontSize: 12,
                            }}
                          >
                            <Upload size={13} /> {kbUploading ? "上传并分类中…" : "上传往来文件 / 图片"}
                            <input
                              type="file"
                              multiple
                              hidden
                              disabled={kbUploading}
                              accept=".png,.jpg,.jpeg,.webp,.gif,.pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt,.csv,.txt,.md,.rtf,.ofd,.mp4,.mov,.mp3,.m4a,.wav,.zip,.rar,.7z"
                              onChange={(e) => void handleUploadExchangeFiles(e.target.files, e.target)}
                            />
                          </label>
                        </div>
                      )}
                    </div>

                    {!totalShownCount ? (
                      <Empty
                        title="当前分类下暂无往来文件或图片"
                        body="点击右上角「实时同步该客户聊天」自动采集并按十类归档微信导出目录中的图片（images/）与往来文件（files/<分类目录>/），也可直接点击「上传往来文件 / 图片」智能归类。"
                      />
                    ) : (
                      <div style={{ display: "grid", gap: 18 }}>
                        {/* Image Grid */}
                        {shownImgDocs.length > 0 && (
                          <div>
                            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
                              <ImageIcon size={15} style={{ color: "#0f766e" }} />
                              <strong style={{ fontSize: 13.5 }}>双方互发图片（{shownImgDocs.length} 张）</strong>
                              {renderCatBadge("image", "往来图片")}
                            </div>
                            <div
                              style={{
                                display: "grid",
                                gridTemplateColumns: "repeat(auto-fill, minmax(190px, 1fr))",
                                gap: 12,
                              }}
                            >
                              {shownImgDocs.map((img) => (
                                <div
                                  key={img.id}
                                  style={{
                                    border: "1px solid #e2e8f0",
                                    borderRadius: 10,
                                    overflow: "hidden",
                                    background: "#fff",
                                    display: "flex",
                                    flexDirection: "column",
                                  }}
                                >
                                  {img.crm_file_id ? (
                                    <button
                                      type="button"
                                      onClick={() => void openKbDocPreview(img.id)}
                                      style={{
                                        padding: 0,
                                        border: 0,
                                        borderRadius: 0,
                                        background: "#f1f5f9",
                                        height: 144,
                                        width: "100%",
                                        overflow: "hidden",
                                      }}
                                      title="点击查看大图与上下文"
                                    >
                                      <img
                                        src={`/api/crm/files/${encodeURIComponent(img.crm_file_id)}?inline=1`}
                                        alt={img.file_name || img.title}
                                        loading="lazy"
                                        style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
                                      />
                                    </button>
                                  ) : (
                                    <div
                                      style={{
                                        height: 144,
                                        background: "#f8fafc",
                                        display: "grid",
                                        placeItems: "center",
                                        color: "#94a3b8",
                                      }}
                                    >
                                      <ImageIcon size={28} />
                                    </div>
                                  )}
                                  <div style={{ padding: "9px 10px", display: "grid", gap: 5, fontSize: 12 }}>
                                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 4 }}>
                                      <div style={{ display: "flex", gap: 4, alignItems: "center", flexWrap: "wrap" }}>
                                        <span className={"crm-chip " + (img.sender_role === "self" ? "neutral" : "teal")}>
                                          {img.sender_label || (img.sender_role === "self" ? "我发送" : "客户发送")}
                                        </span>
                                        {img.has_extracted_text && (
                                          <span className="crm-chip good" title="已识别图片文字并纳入 AI 意图分析">
                                            已 OCR
                                          </span>
                                        )}
                                      </div>
                                      {img.file_bytes > 0 && (
                                        <span className="crm-row-sub" style={{ margin: 0 }}>
                                          {formatBytes(img.file_bytes)}
                                        </span>
                                      )}
                                    </div>
                                    <div
                                      style={{
                                        fontWeight: 600,
                                        color: "#1e293b",
                                        overflow: "hidden",
                                        textOverflow: "ellipsis",
                                        whiteSpace: "nowrap",
                                      }}
                                      title={img.file_name || img.title}
                                    >
                                      {img.file_name || img.title}
                                    </div>
                                    {img.sent_at && (
                                      <div className="crm-row-sub" style={{ margin: 0 }}>
                                        {img.sent_at}
                                      </div>
                                    )}
                                    {img.context_note && (
                                      <div
                                        className="crm-row-sub"
                                        style={{
                                          margin: 0,
                                          display: "-webkit-box",
                                          WebkitLineClamp: 2,
                                          WebkitBoxOrient: "vertical",
                                          overflow: "hidden",
                                        }}
                                        title={img.context_note}
                                      >
                                        {img.context_note}
                                      </div>
                                    )}
                                    <div style={{ display: "flex", justifyContent: "space-between", gap: 6, marginTop: 2 }}>
                                      <button
                                        type="button"
                                        className="text-button"
                                        onClick={() => void openKbDocPreview(img.id)}
                                      >
                                        预览大图
                                      </button>
                                      {img.crm_file_id && (
                                        <a
                                          className="crm-btn-link small"
                                          href={`/api/crm/files/${encodeURIComponent(img.crm_file_id)}`}
                                          download
                                        >
                                          <Download size={12} /> 下载
                                        </a>
                                      )}
                                    </div>
                                  </div>
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                        {/* Categorized Files & Attachments Grouped by Category */}
                        {shownFileGroups.map((group) => (
                          <div
                            key={group.key}
                            style={{
                              border: `1px solid ${group.border}`,
                              borderRadius: 10,
                              overflow: "hidden",
                              background: "#fff",
                            }}
                          >
                            <div
                              style={{
                                display: "flex",
                                justifyContent: "space-between",
                                alignItems: "center",
                                padding: "9px 14px",
                                background: group.bg,
                                borderBottom: `1px solid ${group.border}`,
                              }}
                            >
                              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                <FileText size={14} style={{ color: group.fg }} />
                                <strong style={{ fontSize: 13.5, color: group.fg }}>
                                  {group.label}（{group.items.length} 份）
                                </strong>
                              </div>
                              {kbFilter !== group.key && (
                                <button
                                  type="button"
                                  className="text-button"
                                  style={{ fontSize: 12 }}
                                  onClick={() => setKbFilter(group.key)}
                                >
                                  仅看此类
                                </button>
                              )}
                            </div>
                            <div className="crm-kb-file-table-wrap">
                              <table className="crm-kb-file-table">
                                <thead>
                                  <tr>
                                    <th className="crm-kb-col-name">文件 / 资料名称</th>
                                    <th className="crm-kb-col-tags">归类 / 方向</th>
                                    <th className="crm-kb-col-time">时间</th>
                                    <th className="crm-kb-col-size">大小</th>
                                    <th className="crm-kb-col-actions">操作</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {group.items.map((d) => (
                                    <tr key={d.id}>
                                      <td className="crm-kb-col-name">
                                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                          {d.crm_file_id && d.media_kind === "image" && (
                                            <img
                                              src={`/api/crm/files/${encodeURIComponent(d.crm_file_id)}?inline=1`}
                                              alt={d.file_name || d.title}
                                              loading="lazy"
                                              style={{
                                                width: 36,
                                                height: 36,
                                                objectFit: "cover",
                                                borderRadius: 6,
                                                border: "1px solid #e2e8f0",
                                                flexShrink: 0,
                                              }}
                                            />
                                          )}
                                          <div style={{ minWidth: 0 }}>
                                            <strong>{d.file_name || d.title}</strong>
                                            {d.context_note && <div className="crm-row-sub">{d.context_note}</div>}
                                          </div>
                                        </div>
                                      </td>
                                      <td className="crm-kb-col-tags">
                                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap", alignItems: "center" }}>
                                          {renderCatBadge(getDocCatKey(d), getDocCatLabel(d))}
                                          <span className={"crm-chip " + (d.sender_role === "self" ? "neutral" : "teal")}>
                                            {d.sender_label || (d.crm_doc_type === "medical_report" ? "体检报告" : "客户资料")}
                                          </span>
                                          {d.file_ext && (
                                            <span className="crm-chip neutral">
                                              {String(d.file_ext).replace(".", "").toUpperCase()}
                                            </span>
                                          )}
                                          {d.has_extracted_text && (
                                            <span className="crm-chip good" title="已提取文件正文并纳入 AI 意图分析">
                                              已提正文
                                            </span>
                                          )}
                                        </div>
                                      </td>
                                      <td className="crm-kb-col-time">{d.sent_at || fmt(d.updated_at)}</td>
                                      <td className="crm-kb-col-size">
                                        {d.file_bytes ? formatBytes(d.file_bytes) : `${d.characters || 0} 字`}
                                      </td>
                                      <td className="crm-kb-col-actions">
                                        <div className="crm-kb-actions-row">
                                          <button
                                            type="button"
                                            className="text-button"
                                            onClick={() => void openKbDocPreview(d.id)}
                                          >
                                            查看详情
                                          </button>
                                          {d.crm_file_id && (
                                            <a
                                              className="crm-btn-link small"
                                              href={`/api/crm/files/${encodeURIComponent(d.crm_file_id)}`}
                                              download
                                            >
                                              <Download size={12} /> 下载原件
                                            </a>
                                          )}
                                        </div>
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </Card>
                );
              })()}
            </>
          )}
        </div>
      </div>

      {/* Modal: Create / Edit Customer */}
      {custModal && (
        <Modal
          title={custModal.mode === "create" ? "新建 CRM 客户档案" : "编辑客户档案"}
          onClose={() => setCustModal(null)}
        >
          <div style={{ display: "grid", gap: 10 }}>
            <div className="crm-form-row-2">
              <Field label="客户姓名 *">
                <input
                  value={custModal.data.name || ""}
                  onChange={(e) => setCustModal({ ...custModal, data: { ...custModal.data, name: e.target.value } })}
                />
              </Field>
              <Field label="微信名称（用于知识库 7-客户档案 归档）*">
                <input
                  value={custModal.data.wechat_name || ""}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, wechat_name: e.target.value } })
                  }
                />
              </Field>
            </div>
            <div className="crm-form-row-3">
              <Field label="客户来源">
                <select
                  value={custModal.data.source || "微信私域"}
                  onChange={(e) => setCustModal({ ...custModal, data: { ...custModal.data, source: e.target.value } })}
                >
                  {SOURCES.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="跟进等级">
                <select
                  value={custModal.data.follow_level || "B-持续跟进"}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, follow_level: e.target.value } })
                  }
                >
                  {LEVELS.map((l) => (
                    <option key={l} value={l}>
                      {l}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="成交状态">
                <select
                  value={custModal.data.deal_status || "潜在沟通"}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, deal_status: e.target.value } })
                  }
                >
                  {DEAL_STATUSES.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            <div className="crm-form-row-3">
              <Field label="微信备注">
                <input
                  value={custModal.data.wechat_remark || ""}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, wechat_remark: e.target.value } })
                  }
                />
              </Field>
              <Field label="预算区间">
                <input
                  value={custModal.data.budget || ""}
                  placeholder="如：年交1万-1.5万"
                  onChange={(e) => setCustModal({ ...custModal, data: { ...custModal.data, budget: e.target.value } })}
                />
              </Field>
              <Field label="下次跟进日期">
                <input
                  type="date"
                  value={custModal.data.next_follow_up_at || ""}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, next_follow_up_at: e.target.value } })
                  }
                />
              </Field>
            </div>
            <Field label="微信标签（逗号分隔）">
              <input
                value={custModal.data.wechat_tags || ""}
                placeholder="例如：抖音，宝妈，关注重疾"
                onChange={(e) =>
                  setCustModal({ ...custModal, data: { ...custModal.data, wechat_tags: e.target.value } })
                }
              />
            </Field>
            <Field label="客户基本情况与核心需求">
              <textarea
                rows={3}
                value={custModal.data.summary || ""}
                onChange={(e) => setCustModal({ ...custModal, data: { ...custModal.data, summary: e.target.value } })}
              />
            </Field>
            {custModal.mode === "create" && (
              <Field label="首次沟通记录（可选）">
                <input
                  value={custModal.data.initial_followup || ""}
                  placeholder="如：抖音私信加微信，初步了解家庭成员情况"
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, initial_followup: e.target.value } })
                  }
                />
              </Field>
            )}
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button onClick={() => setCustModal(null)}>取消</button>
              <button className="primary" onClick={() => void saveCustomerModal()}>
                保存客户
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Modal: Confirm Delete Customer (二次确认) */}
      {deleteTarget && (
        <Modal title="确认删除客户" onClose={() => (deleting ? undefined : setDeleteTarget(null))}>
          <div style={{ display: "grid", gap: 12 }} data-testid="crm-delete-confirm">
            <div style={{ fontSize: 14, lineHeight: 1.7 }}>
              是否确定删除客户「<strong>{deleteTarget.name || deleteTarget.wechat_name || "该客户"}</strong>」？
            </div>
            <div
              style={{
                fontSize: 12.5,
                lineHeight: 1.7,
                color: "#b91c1c",
                background: "#fef2f2",
                border: "1px solid #fecaca",
                borderRadius: 8,
                padding: "8px 10px",
              }}
            >
              删除后将同步清除该客户的跟进与沟通纪要、家庭成员与体检报告、家庭保单、方案、知识库「7-客户档案」专属文件夹中的往来文件/图片，以及本地导出目录，且无法恢复。
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" onClick={() => setDeleteTarget(null)} disabled={deleting}>
                取消
              </button>
              <button
                type="button"
                className="primary"
                style={{ background: "#dc2626", borderColor: "#dc2626" }}
                onClick={() => void confirmDeleteCustomer()}
                disabled={deleting}
                data-testid="crm-delete-confirm-btn"
              >
                <Trash2 size={14} /> {deleting ? "正在删除…" : "确定删除"}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Modal: Edit Followup */}
      {editingFu && (
        <Modal title="编辑 / 追加跟进记录" onClose={() => setEditingFu(null)}>
          <div style={{ display: "grid", gap: 10 }}>
            <Field label="跟进总结">
              <textarea
                rows={3}
                value={editingFu.summary || ""}
                onChange={(e) => setEditingFu({ ...editingFu, summary: e.target.value })}
              />
            </Field>
            <Field label="原始沟通记录 / 纪要详情">
              <textarea
                rows={4}
                value={editingFu.raw_content || ""}
                onChange={(e) => setEditingFu({ ...editingFu, raw_content: e.target.value })}
              />
            </Field>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button onClick={() => setEditingFu(null)}>取消</button>
              <button className="primary" onClick={() => void submitEditFollowup()}>
                保存修改
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Modal: Family Member */}
      {memberModal && (
        <Modal title={memberModal.id ? "编辑家庭成员" : "新增家庭成员"} onClose={() => setMemberModal(null)}>
          <div style={{ display: "grid", gap: 10 }}>
            <div className="crm-form-row-2">
              <Field label="成员姓名 / 称呼 *">
                <input
                  value={memberModal.name || ""}
                  onChange={(e) => setMemberModal({ ...memberModal, name: e.target.value })}
                />
              </Field>
              <Field label="与客户关系">
                <select
                  value={memberModal.relation || "家人"}
                  onChange={(e) => setMemberModal({ ...memberModal, relation: e.target.value })}
                >
                  {["本人", "配偶", "父亲", "母亲", "儿子", "女儿", "岳父", "岳母", "其他"].map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            <div className="crm-form-row-2">
              <Field label="年龄">
                <input
                  value={memberModal.age || ""}
                  placeholder="如：35"
                  onChange={(e) => setMemberModal({ ...memberModal, age: e.target.value })}
                />
              </Field>
              <Field label="职业类别">
                <input
                  value={memberModal.occupation || ""}
                  placeholder="如：1类 互联网文职"
                  onChange={(e) => setMemberModal({ ...memberModal, occupation: e.target.value })}
                />
              </Field>
            </div>
            <Field label="健康与体况备注">
              <textarea
                rows={2}
                value={memberModal.health_notes || ""}
                placeholder="如：甲状腺结节3级、轻度脂肪肝"
                onChange={(e) => setMemberModal({ ...memberModal, health_notes: e.target.value })}
              />
            </Field>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button onClick={() => setMemberModal(null)}>取消</button>
              <button className="primary" onClick={() => void saveFamilyMember()}>
                保存成员
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Modal: Incremental Refresh Medical Report */}
      {refreshMedModal && (
        <Modal title="补充复查记录并刷新体检异常总结" onClose={() => setRefreshMedModal(null)}>
          <div style={{ display: "grid", gap: 10 }}>
            <Field label="补充最新复查 / 体检变化内容">
              <textarea
                rows={4}
                value={refreshMedModal.appendText}
                placeholder="例如：2026-12 复查 B 超，甲状腺结节大小无变化，TI-RADS 降为 2 级…"
                onChange={(e) => setRefreshMedModal({ ...refreshMedModal, appendText: e.target.value })}
              />
            </Field>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button onClick={() => setRefreshMedModal(null)}>取消</button>
              <button className="primary" onClick={() => void submitRefreshMedical()}>
                重新归纳并更新知识库
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Modal: Add Family Policy */}
      {policyModal && (
        <Modal title="录入客户家庭保单" onClose={() => setPolicyModal(null)}>
          <div style={{ display: "grid", gap: 10 }}>
            <div className="crm-form-row-3">
              <Field label="被保人">
                <input
                  value={policyModal.member_name || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, member_name: e.target.value })}
                />
              </Field>
              <Field label="关系">
                <input
                  value={policyModal.relation || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, relation: e.target.value })}
                />
              </Field>
              <Field label="险种分类">
                <select
                  value={policyModal.category || "医疗险"}
                  onChange={(e) => setPolicyModal({ ...policyModal, category: e.target.value })}
                >
                  {POLICY_CATS.map((cat) => (
                    <option key={cat} value={cat}>
                      {cat}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            <div className="crm-form-row-2">
              <Field label="产品名称 *">
                <input
                  value={policyModal.product_name || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, product_name: e.target.value })}
                />
              </Field>
              <Field label="保险公司">
                <input
                  value={policyModal.insurer || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, insurer: e.target.value })}
                />
              </Field>
            </div>
            <div className="crm-form-row-3">
              <Field label="保额">
                <input
                  value={policyModal.coverage_amount || ""}
                  placeholder="如：50万 / 400万"
                  onChange={(e) => setPolicyModal({ ...policyModal, coverage_amount: e.target.value })}
                />
              </Field>
              <Field label="年交保费（元）">
                <input
                  type="number"
                  value={policyModal.annual_premium || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, annual_premium: e.target.value })}
                />
              </Field>
              <Field label="下次续保/到期日">
                <input
                  type="date"
                  value={policyModal.renewal_date || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, renewal_date: e.target.value })}
                />
              </Field>
            </div>
            <Field label="保单附件（PDF / 图片，可选）">
              <input
                type="file"
                accept=".pdf,.png,.jpg,.jpeg,.docx"
                onChange={(e) => setPolicyFile(e.target.files?.[0] || null)}
              />
            </Field>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button onClick={() => setPolicyModal(null)}>取消</button>
              <button className="primary" onClick={() => void submitPolicy()}>
                保存保单
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Modal: Preview KB Doc / Exchanged Image or File */}
      {kbPreview && (
        <Modal title={kbPreview.title} onClose={() => setKbPreview(null)}>
          <div style={{ display: "grid", gap: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
              <div className="crm-row-sub">
                知识库路径：<code>{kbPreview.category_path}</code>
                {kbPreview.file_category_label ? ` · 分类：${kbPreview.file_category_label}` : ""}
                {kbPreview.sender_label ? ` · ${kbPreview.sender_label}` : ""}
                {kbPreview.sent_at ? ` · ${kbPreview.sent_at}` : ""}
              </div>
              {kbPreview.crm_file_id && (
                <a
                  className="crm-btn-link primary"
                  href={`/api/crm/files/${encodeURIComponent(kbPreview.crm_file_id)}`}
                  download
                  style={{
                    background: "#2563eb",
                    color: "#fff",
                    borderColor: "#1d4ed8",
                    padding: "6px 12px",
                    borderRadius: 7,
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    fontSize: 12,
                  }}
                >
                  <Download size={13} /> 下载原文件（{kbPreview.file_name || "附件"}）
                </a>
              )}
            </div>
            {kbPreview.crm_file_id && kbPreview.media_kind === "image" && (
              <div
                style={{
                  background: "#f8fafc",
                  border: "1px solid #e2e8f0",
                  borderRadius: 10,
                  padding: 10,
                  textAlign: "center",
                }}
              >
                <img
                  src={`/api/crm/files/${encodeURIComponent(kbPreview.crm_file_id)}?inline=1`}
                  alt={kbPreview.file_name || kbPreview.title}
                  style={{ maxWidth: "100%", maxHeight: "62vh", borderRadius: 6, objectFit: "contain" }}
                />
              </div>
            )}
            {kbPreview.crm_file_id && (kbPreview.file_ext === ".mp4" || kbPreview.file_ext === ".mov") && (
              <div
                style={{
                  background: "#0f172a",
                  borderRadius: 10,
                  padding: 8,
                  textAlign: "center",
                }}
              >
                <video
                  src={`/api/crm/files/${encodeURIComponent(kbPreview.crm_file_id)}?inline=1`}
                  controls
                  style={{ maxWidth: "100%", maxHeight: "55vh", borderRadius: 6 }}
                />
              </div>
            )}
            <pre className="crm-code-pre">{kbPreview.text}</pre>
          </div>
        </Modal>
      )}
    </>
  );
}
