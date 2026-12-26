import { useEffect, useRef, useState } from "react";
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
  MessageSquareText,
  Brain,
  Image as ImageIcon,
  FolderOpen,
  AlertTriangle,
  FileSpreadsheet,
} from "lucide-react";
import {
  api,
  del,
  patch,
  pickLocalDirectoryForKbSync,
  post,
  syncLocalCustomerFilesToKb,
  syncLocalWechatFolderDaily,
  type Row,
  type WechatDailySyncProgress,
} from "../../api";
import { Badge, Card, Empty, Field, Modal, Notice, fmt, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import WechatSyncProgressBar from "../../components/WechatSyncProgressBar";
import type { Ctx } from "../../context";

const SOURCES = ["抖音", "小红书", "视频号", "公众号", "转介绍", "缘故", "老客复购", "微信私域", "其他"];
const CUSTOMER_TYPES = ["新客户", "老客户", "转介绍客户", "潜在客户", "同行/合作"];
const FOLLOW_GRADES = ["A", "B", "C", "D"];
const PROPOSAL_NEEDS = ["没聊到方案", "需要做方案", "方案制作中", "已出方案", "暂不需要"];
const DEAL_STATUSES = ["未成交", "跟进中", "已出方案", "核保中", "已成交", "已流失"];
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

function normalizeFollowGradeValue(raw?: string | null): string {
  const s = String(raw || "").trim().toUpperCase();
  if (s.startsWith("A")) return "A";
  if (s.startsWith("B")) return "B";
  if (s.startsWith("C")) return "C";
  if (s.startsWith("D")) return "D";
  return "C";
}

function buildEmptyCustomerForm(): Row {
  return {
    name: "",
    source: "",
    customer_type: "新客户",
    follow_level: "C",
    last_contact_at: "",
    next_follow_up_at: "",
    proposal_need: "没聊到方案",
    deal_status: "未成交",
    summary: "",
    communication_notes: "",
  };
}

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
  const [typeFilter, setTypeFilter] = useState("");
  const [levelFilter, setLevelFilter] = useState(c.initialLevelFilter || "");
  const [dealFilter, setDealFilter] = useState("");

  // Popup 360 Detail Modal target ID (empty = list view only)
  const [selectedId, setSelectedId] = useState<string>(c.initialCustomerId || "");
  const [detail, setDetail] = useState<Row | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [tab, setTab] = useState<DetailTab>("followups");

  // Create/Edit customer modal (Screenshot 4 layout) + duplicate name warning
  const [custModal, setCustModal] = useState<{ mode: "create" | "edit"; data: Row } | null>(null);
  const [custDupConflict, setCustDupConflict] = useState<{ message: string; existingId?: string } | null>(null);
  const [savingCustomer, setSavingCustomer] = useState(false);

  // Template import modal
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importStrategy, setImportStrategy] = useState<"skip_warn" | "update_existing" | "create_anyway">("skip_warn");
  const [importingTemplate, setImportingTemplate] = useState(false);
  const [importResult, setImportResult] = useState<Row | null>(null);

  // Local folder smart-match sync -> customer KB
  const [localSyncDir, setLocalSyncDir] = useState<string>("");
  const [localBrowserFiles, setLocalBrowserFiles] = useState<File[]>([]);
  const [syncingLocalKb, setSyncingLocalKb] = useState(false);
  const [localSyncResult, setLocalSyncResult] = useState<Row | null>(null);
  const listLocalDirInputRef = useRef<HTMLInputElement>(null);
  const custLocalDirInputRef = useRef<HTMLInputElement>(null);
  const [custLocalSyncDir, setCustLocalSyncDir] = useState<string>("");
  const [custLocalBrowserFiles, setCustLocalBrowserFiles] = useState<File[]>([]);
  const [syncingCustLocalKb, setSyncingCustLocalKb] = useState(false);

  // Duplicate name warnings returned from WorkBuddy chat sync
  const [syncDupWarnings, setSyncDupWarnings] = useState<string[]>([]);

  // Followup form
  const [fuType, setFuType] = useState("manual");
  const [fuSummary, setFuSummary] = useState("");
  const [fuRaw, setFuRaw] = useState("");
  const [fuNextDate, setFuNextDate] = useState("");
  const [fuSyncKb, setFuSyncKb] = useState(false);
  const [editingFu, setEditingFu] = useState<Row | null>(null);

  // Family member modal
  const [memberModal, setMemberModal] = useState<Row | null>(null);

  // Medical report form (Batch upload, no date input per Screenshot 3)
  const [medMemberId, setMedMemberId] = useState("");
  const [medText, setMedText] = useState("");
  const [medFiles, setMedFiles] = useState<File[]>([]);
  const [medUploading, setMedUploading] = useState(false);
  const medFileInputRef = useRef<HTMLInputElement>(null);
  const [refreshMedModal, setRefreshMedModal] = useState<{ id: string; appendText: string } | null>(null);

  // Policy modal (Batch upload supported)
  const [policyModal, setPolicyModal] = useState<Row | null>(null);
  const [policyFiles, setPolicyFiles] = useState<File[]>([]);

  // Proposal AI & Batch Upload
  const [proposalDemand, setProposalDemand] = useState("");
  const [proposalBusy, setProposalBusy] = useState(false);
  const [uploadPropTitle, setUploadPropTitle] = useState("");
  const [uploadPropFiles, setUploadPropFiles] = useState<File[]>([]);
  const [uploadPropBusy, setUploadPropBusy] = useState(false);
  const propFileInputRef = useRef<HTMLInputElement>(null);

  // Customer KB tab
  const [kbPreview, setKbPreview] = useState<Row | null>(null);
  const [kbFilter, setKbFilter] = useState<string>("all");
  const [kbSenderRole, setKbSenderRole] = useState<"customer" | "self">("customer");
  const [kbUploadCategory, setKbUploadCategory] = useState<string>("auto");
  const [kbUploadNote, setKbUploadNote] = useState("");
  const [kbUploading, setKbUploading] = useState(false);

  // WeChat daily sync & intent analysis
  const [syncingFolder, setSyncingFolder] = useState(false);
  const [syncProgress, setSyncProgress] = useState<WechatDailySyncProgress | null>(null);
  const [syncScope, setSyncScope] = useState<"list" | "customer">("list");
  const [analyzingIntent, setAnalyzingIntent] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Row | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [lastListSyncAt, setLastListSyncAt] = useState<string>("");

  function loadList() {
    setLoading(true);
    const params = new URLSearchParams();
    if (q.trim()) params.set("q", q.trim());
    if (sourceFilter) params.set("source", sourceFilter);
    if (typeFilter) params.set("customer_type", typeFilter);
    if (levelFilter) params.set("follow_level", levelFilter);
    if (dealFilter) params.set("deal_status", dealFilter);
    const qs = params.toString() ? `?${params.toString()}` : "";
    api<Row[]>(`/crm/customers${qs}`)
      .then((list) => {
        const rows = Array.isArray(list) ? list : [];
        setCustomers(rows);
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
      .then((d) => {
        setDetail(d);
        const savedCustDir = String(d?.customer?.local_files_dir || "").trim();
        setCustLocalSyncDir(savedCustDir || localSyncDir);
        setCustLocalBrowserFiles([]);
      })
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
  }, [q, sourceFilter, typeFilter, levelFilter, dealFilter, c.version]);

  useEffect(() => {
    api<Row>("/crm/wechat-sync/config")
      .then((cfg) => {
        setLastListSyncAt(String(cfg?.last_sync_local_at || ""));
        if (cfg?.local_kb_sync_dir) setLocalSyncDir(String(cfg.local_kb_sync_dir));
      })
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

  function openCustomerDetailModal(customerId: string, initialTab: DetailTab = "followups") {
    setTab(initialTab);
    setSelectedId(customerId);
  }

  async function saveCustomerModal(forceDuplicate = false) {
    if (!custModal || savingCustomer) return;
    const d = custModal.data;
    const cleanName = String(d.name || "").trim();
    if (!cleanName) {
      c.notify("请填写客户名");
      return;
    }
    setSavingCustomer(true);
    setCustDupConflict(null);
    const payload: Row = {
      ...d,
      name: cleanName,
      wechat_name: String(d.wechat_name || cleanName).trim(),
      source: String(d.source || "").trim() || "微信私域",
      allow_duplicate: forceDuplicate || Boolean(d.allow_duplicate),
    };
    try {
      if (custModal.mode === "create") {
        const created = await post("/crm/customers", payload);
        if (created?.id) {
          c.notify("已保存客户并在共享知识库「7-客户档案」建立专属目录");
          setCustModal(null);
          setCustDupConflict(null);
          loadList();
          openCustomerDetailModal(created.id);
        }
      } else {
        await patch(`/crm/customers/${encodeURIComponent(d.id)}`, payload);
        c.notify("已更新客户信息");
        setCustModal(null);
        setCustDupConflict(null);
        loadList();
        if (selectedId === d.id) loadDetail(d.id);
      }
    } catch (err: any) {
      const msg = getError(err);
      if (Number(err?.status) === 409 || msg.includes("同名客户")) {
        const existingMatch = customers.find(
          (r) =>
            r.id !== d.id &&
            (String(r.name || "").trim().toLowerCase() === cleanName.toLowerCase() ||
              String(r.wechat_name || "").trim().toLowerCase() === cleanName.toLowerCase()),
        );
        setCustDupConflict({
          message: msg,
          existingId: existingMatch?.id,
        });
        c.notify(msg);
      } else {
        c.notify(msg);
      }
    } finally {
      setSavingCustomer(false);
    }
  }

  async function handleSubmitImportTemplate() {
    if (!importFile || importingTemplate) {
      c.notify("请先选择填写好的客户导入模板文件（.xlsx 或 .csv）");
      return;
    }
    setImportingTemplate(true);
    try {
      const fd = new FormData();
      fd.append("file", importFile);
      fd.append("duplicate_strategy", importStrategy);
      const res = await api<Row>("/crm/customers/import-template", { method: "POST", body: fd });
      setImportResult(res);
      c.notify(res?.message || "客户资料导入完成");
      loadList();
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setImportingTemplate(false);
    }
  }

  async function handlePickLocalDir(forSingleCustomer: boolean) {
    try {
      const res = await pickLocalDirectoryForKbSync({
        prompt: forSingleCustomer
          ? `请选择「${customer?.name || "当前客户"}」本地资料所在文件夹`
          : "请选择客户本地资料文件夹（支持按客户名智能匹配到对应客户知识库）",
        initial_dir: forSingleCustomer ? custLocalSyncDir : localSyncDir,
        save_to_config: !forSingleCustomer,
      });
      if (res.fallback_browser) {
        if (forSingleCustomer) custLocalDirInputRef.current?.click();
        else listLocalDirInputRef.current?.click();
        return;
      }
      if (!res.cancelled && res.path) {
        if (forSingleCustomer) {
          setCustLocalSyncDir(res.path);
          setCustLocalBrowserFiles([]);
        } else {
          setLocalSyncDir(res.path);
          setLocalBrowserFiles([]);
        }
        c.notify(`已选定本地目录：${res.path}，点击「同步」即可智能匹配拉取到知识库`);
      }
    } catch (e) {
      c.notify(getError(e));
    }
  }

  async function handleRunLocalSmartSync(forSingleCustomer: boolean) {
    const dirVal = forSingleCustomer ? custLocalSyncDir.trim() : localSyncDir.trim();
    const bFiles = forSingleCustomer ? custLocalBrowserFiles : localBrowserFiles;
    if (!dirVal && bFiles.length === 0) {
      c.notify("请先选择本地文件所在位置");
      return;
    }
    if (forSingleCustomer) setSyncingCustLocalKb(true);
    else setSyncingLocalKb(true);
    try {
      const res = await syncLocalCustomerFilesToKb({
        dir_path: dirVal,
        customer_id: forSingleCustomer && customer ? String(customer.id) : "",
        browser_files: bFiles.length > 0 ? bFiles : null,
        dir_label: dirVal || "本地所选文件夹",
      });
      if (!forSingleCustomer) setLocalSyncResult(res);
      c.notify(res?.message || "本地文件智能同步完成");
      loadList();
      if (customer?.id) loadDetail(customer.id);
    } catch (e) {
      c.notify(getError(e));
    } finally {
      if (forSingleCustomer) setSyncingCustLocalKb(false);
      else setSyncingLocalKb(false);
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
        if (selectedId === id) {
          setSelectedId("");
          setDetail(null);
        }
        loadList();
      }
    } finally {
      setDeleting(false);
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
    if (!customer || medUploading) return;
    if (!medText.trim() && medFiles.length === 0) {
      c.notify("请选择体检报告文件（支持多选批量上传）或粘贴体检异常内容");
      return;
    }
    setMedUploading(true);
    try {
      const chosenMember = familyMembers.find((m) => m.id === medMemberId) || familyMembers[0];
      const fd = new FormData();
      fd.append("member_id", chosenMember?.id || "");
      fd.append("member_name", chosenMember?.name || customer.name || "本人");
      fd.append("relation", chosenMember?.relation || "本人");
      fd.append("report_text", medText.trim());
      for (const f of medFiles) {
        fd.append("files", f);
      }
      await c.run(
        () => api(`/crm/customers/${encodeURIComponent(customer.id)}/medical-reports`, { method: "POST", body: fd }),
        medFiles.length > 1
          ? `已批量识别 ${medFiles.length} 份体检报告原件并生成综合异常总结（已同步至知识库）`
          : "已上传体检报告并生成结构化异常总结（已同步至知识库）",
      );
      setMedText("");
      setMedFiles([]);
      if (medFileInputRef.current) medFileInputRef.current.value = "";
      loadList();
      loadDetail(customer.id);
    } finally {
      setMedUploading(false);
    }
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
    if (!String(policyModal.product_name || "").trim() && policyFiles.length === 0) {
      c.notify("请填写保单产品名称或上传电子保单文件");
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
    for (const f of policyFiles) {
      fd.append("files", f);
    }
    await c.run(
      () => api(`/crm/customers/${encodeURIComponent(customer.id)}/policies`, { method: "POST", body: fd }),
      policyFiles.length > 1 ? `已批量导入 ${policyFiles.length} 份家庭保单` : "已添加家庭保单",
    );
    setPolicyModal(null);
    setPolicyFiles([]);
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
    if (!customer || uploadPropBusy || uploadPropFiles.length === 0) {
      c.notify("请选择要上传的方案文件（支持多选批量上传 Excel / Word / PDF / 图片）");
      return;
    }
    setUploadPropBusy(true);
    try {
      const fd = new FormData();
      fd.append("title", uploadPropTitle.trim());
      for (const f of uploadPropFiles) {
        fd.append("files", f);
      }
      await c.run(
        () => api(`/crm/customers/${encodeURIComponent(customer.id)}/proposals/upload`, { method: "POST", body: fd }),
        uploadPropFiles.length > 1 ? `已批量上传 ${uploadPropFiles.length} 份沟通方案文件` : "已上传沟通方案文件",
      );
      setUploadPropTitle("");
      setUploadPropFiles([]);
      if (propFileInputRef.current) propFileInputRef.current.value = "";
      loadList();
      loadDetail(customer.id);
    } finally {
      setUploadPropBusy(false);
    }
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
        `已自动分类并批量归档 ${res.uploaded || fileList.length} 份往来文件/图片至共享知识库 ${customer.kb_category_path || "7-客户档案"}${extraText}`,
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
      message: "正在扫描本地导出文件夹并从标签+备注匹配读取客户聊天文件…",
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
      const dupWarns = Array.isArray(res?.duplicate_name_warnings) ? res.duplicate_name_warnings.map(String) : [];
      if (dupWarns.length > 0) {
        setSyncDupWarnings(dupWarns);
      }
      if ((res?.customers_synced || 0) > 0) {
        const dispatchBits: string[] = [];
        if (Number(res.zip_unpacked_files || 0) > 0) dispatchBits.push(`解压拆解 ${res.zip_unpacked_files} 份压缩包文件`);
        if (Number(res.policies_imported || 0) > 0) dispatchBits.push(`归入保单 ${res.policies_imported} 条`);
        if (Number(res.medical_reports_imported || 0) > 0) dispatchBits.push(`归入体检报告 ${res.medical_reports_imported} 份`);
        if (Number(res.proposals_imported || 0) > 0) dispatchBits.push(`归入方案 ${res.proposals_imported} 份`);
        const dispatchSuffix = dispatchBits.length ? `；${dispatchBits.join("、")}` : "";
        c.notify(
          `同步成功（${res.sync_started_at || ""}）：已增量分析 ${res.customers_synced} 位客户，按天导入 ${res.days_created || 0} 天新记录（追加更新 ${res.days_updated || 0} 天）${dispatchSuffix}${dupWarns.length ? `；检测到 ${dupWarns.length} 条重名提示` : ""}！`,
        );
        loadList();
        if (selectedId) loadDetail(selectedId);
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
      c.notify(`已根据全部按天聊天与往来文件刷新「${customer.name || customer.wechat_name}」的想法思路与意图分析`);
      loadDetail(customer.id);
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setAnalyzingIntent(false);
    }
  }

  // Live duplicate check while typing in Create/Edit Customer modal
  const liveDuplicateCustomer = (() => {
    if (!custModal) return null;
    const typed = String(custModal.data.name || "").trim().toLowerCase();
    if (!typed) return null;
    return (
      customers.find(
        (r) =>
          r.id !== custModal.data.id &&
          (String(r.name || "").trim().toLowerCase() === typed ||
            String(r.wechat_name || "").trim().toLowerCase() === typed),
      ) || null
    );
  })();

  return (
    <>
      {/* FULL-PAGE CUSTOMER DIRECTORY LIST */}
      <Card className="crm-full-directory-card">
        <div className="crm-directory-toolbar">
          <div>
            <strong style={{ fontSize: 16 }}>客户档案列表（共 {customers.length} 位）</strong>
            <div className="crm-row-sub" style={{ marginTop: 3 }} data-testid="crm-last-sync-at">
              点击客户名即可弹出 360° 客户明细档案 ·{" "}
              {lastListSyncAt
                ? `上次同步聊天：${lastListSyncAt}（增量拉取标签 + 备注匹配客户）`
                : "支持手动录入、Excel 模板批量导入、WorkBuddy 标签+备注模糊匹配同步"}
            </div>
          </div>

          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <a
              className="crm-btn-link"
              href="/api/crm/customers/import-template"
              download
              data-testid="crm-download-template-btn"
              title="下载与当前客户结构一致的 Excel 导入模板"
            >
              <FileSpreadsheet size={14} /> 下载导入模板 (.xlsx)
            </a>
            <button
              type="button"
              onClick={() => {
                setImportFile(null);
                setImportResult(null);
                setImportStrategy("skip_warn");
                setImportModalOpen(true);
              }}
              data-testid="crm-open-import-modal-btn"
            >
              <Upload size={14} /> 导入客户资料
            </button>
            <button
              type="button"
              onClick={() => void handleSyncWechatFolder(false)}
              disabled={syncingFolder}
              title={`从微信通讯录「标签 + 备注」模糊匹配增量读取约定文件夹中的客户聊天${lastListSyncAt ? `（上次同步：${lastListSyncAt}）` : ""}`}
              data-testid="crm-sync-folder-btn"
            >
              <RefreshCw size={14} />{" "}
              {syncingFolder ? `同步中 ${Math.round(syncProgress?.percent ?? 4)}%` : "同步本地聊天"}
            </button>
            <button
              type="button"
              className="primary"
              data-testid="crm-create-customer-btn"
              onClick={() => {
                setCustDupConflict(null);
                setCustModal({
                  mode: "create",
                  data: buildEmptyCustomerForm(),
                });
              }}
            >
              <Plus size={14} /> 录入新客户
            </button>
          </div>
        </div>

        {/* Local Files Smart-Match Sync Strip */}
        <div className="crm-local-sync-strip">
          <div style={{ display: "flex", alignItems: "center", gap: 8, flex: "1 1 320px", flexWrap: "wrap" }}>
            <FolderOpen size={16} style={{ color: "#1d4ed8", flexShrink: 0 }} />
            <span style={{ fontSize: 12.5, fontWeight: 600, color: "#1e3a8a" }}>本地文件智能同步到客户知识库：</span>
            <input
              value={localSyncDir}
              onChange={(e) => {
                setLocalSyncDir(e.target.value);
                setLocalBrowserFiles([]);
              }}
              placeholder="选择本地客户资料文件夹，自动按客户名智能匹配并归档至对应客户知识库…"
              style={{ flex: "1 1 240px", minWidth: 200 }}
            />
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <button type="button" onClick={() => void handlePickLocalDir(false)} disabled={syncingLocalKb}>
              <FolderOpen size={13} /> 选择本地文件位置
            </button>
            <button
              type="button"
              className="primary"
              onClick={() => void handleRunLocalSmartSync(false)}
              disabled={syncingLocalKb || (!localSyncDir.trim() && localBrowserFiles.length === 0)}
              data-testid="crm-smart-sync-local-files-btn"
            >
              <RefreshCw size={13} /> {syncingLocalKb ? "智能匹配同步中…" : "同步到客户知识库"}
            </button>
            {c.can("knowledge") && (
              <a
                className="crm-btn-link"
                href="/api/knowledge/export-zip?category_id=customers"
                download
                title="打包下载 7-客户档案 全部客户文件夹与原文件"
              >
                <Download size={13} /> 打包下载客户知识库 (.zip)
              </a>
            )}
            <input
              hidden
              multiple
              ref={listLocalDirInputRef}
              type="file"
              {...({ webkitdirectory: "", directory: "" } as any)}
              onChange={(e) => {
                const arr = e.target.files ? Array.from(e.target.files) : [];
                if (arr.length > 0) {
                  const firstRel = String((arr[0] as any).webkitRelativePath || arr[0].name);
                  const folderName = firstRel.includes("/") ? firstRel.split("/")[0] : "本地所选文件夹";
                  setLocalSyncDir(`${folderName}（已选 ${arr.length} 个文件）`);
                  setLocalBrowserFiles(arr);
                }
                e.target.value = "";
              }}
            />
          </div>
        </div>

        {localSyncResult && (
          <div className="crm-dup-warning-banner" style={{ background: "#f0fdf4", borderColor: "#bbf7d0", color: "#166534" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <span>{localSyncResult.message}</span>
              <button type="button" className="text-button" onClick={() => setLocalSyncResult(null)}>
                收起
              </button>
            </div>
          </div>
        )}

        {syncDupWarnings.length > 0 && (
          <div className="crm-dup-warning-banner" role="alert" data-testid="crm-sync-dup-warnings">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
              <div>
                <strong>
                  <AlertTriangle size={14} style={{ verticalAlign: "text-bottom", marginRight: 4 }} />
                  同名客户提醒（WorkBuddy 标签+备注拉取检测）：
                </strong>
                <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
                  {syncDupWarnings.map((w, i) => (
                    <li key={i}>{w}</li>
                  ))}
                </ul>
              </div>
              <button type="button" className="text-button" onClick={() => setSyncDupWarnings([])}>
                知道了
              </button>
            </div>
          </div>
        )}

        {/* Filter Row */}
        <div className="crm-directory-filters">
          <div className="crm-search-box">
            <Search size={14} />
            <input
              placeholder="搜客户名 / 微信名 / 备注 / 标签 / 情况描述…"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <select value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value)} aria-label="按客户来源筛选">
            <option value="">全部客户来源</option>
            {SOURCES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <select value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)} aria-label="按客户属性筛选">
            <option value="">全部客户属性</option>
            {CUSTOMER_TYPES.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
          <select value={levelFilter} onChange={(e) => setLevelFilter(e.target.value)} aria-label="按跟进等级筛选">
            <option value="">全部跟进等级</option>
            {FOLLOW_GRADES.map((g) => (
              <option key={g} value={g}>
                {g} 级
              </option>
            ))}
          </select>
          <select value={dealFilter} onChange={(e) => setDealFilter(e.target.value)} aria-label="按成交状态筛选">
            <option value="">全部成交状态</option>
            {DEAL_STATUSES.map((ds) => (
              <option key={ds} value={ds}>
                {ds}
              </option>
            ))}
          </select>
        </div>

        {syncScope === "list" && syncProgress && <WechatSyncProgressBar progress={syncProgress} />}

        {loading ? (
          <CartoonLoading compact text="正在加载客户列表…" />
        ) : !customers.length ? (
          <Empty
            title="暂无客户档案"
            body="可点击右上角「录入新客户」、「导入客户资料」上传 Excel 模板，或通过「微信与 WorkBuddy 同步」从标签+备注自动导入。"
          />
        ) : (
          <div className="table-scroll">
            <table data-testid="crm-customers-table">
              <thead>
                <tr>
                  <th>客户名（点击弹出明细）</th>
                  <th>来源 / 属性</th>
                  <th>跟进等级</th>
                  <th>方案与成交状态</th>
                  <th>最近沟通 / 下次跟进</th>
                  <th>客户情况描述与沉淀</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {customers.map((row) => {
                  const pNeed = String(row.proposal_need || (row.has_proposal ? "已出方案" : "没聊到方案"));
                  const dStatus = String(row.deal_status || "未成交");
                  return (
                    <tr key={row.id}>
                      <td style={{ minWidth: 180 }}>
                        <button
                          type="button"
                          className="crm-customer-name-link"
                          data-testid={`crm-customer-link-${row.id}`}
                          onClick={() => openCustomerDetailModal(row.id)}
                        >
                          {row.name || row.wechat_name}
                        </button>
                        <div className="crm-row-sub" style={{ marginTop: 3 }}>
                          微信：{row.wechat_name || row.name}
                          {row.wechat_remark ? `（备注：${row.wechat_remark}）` : ""}
                        </div>
                        {Array.isArray(row.wechat_tags) && row.wechat_tags.length > 0 && (
                          <div style={{ display: "flex", gap: 4, flexWrap: "wrap", marginTop: 4 }}>
                            {row.wechat_tags.slice(0, 4).map((t: string) => (
                              <span key={t} className="crm-chip neutral">
                                {t}
                              </span>
                            ))}
                          </div>
                        )}
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <span className="crm-chip teal">{row.source || "微信私域"}</span>
                        <div className="crm-row-sub" style={{ marginTop: 4 }}>
                          {row.customer_type || "新客户"}
                        </div>
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <span
                          className={
                            "crm-chip " +
                            (normalizeFollowGradeValue(row.follow_level) === "A"
                              ? "danger"
                              : normalizeFollowGradeValue(row.follow_level) === "B"
                                ? "teal"
                                : "neutral")
                          }
                        >
                          {row.follow_level || "C"}
                        </span>
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap", alignItems: "center" }}>
                          <Badge value={dStatus} />
                          {pNeed && pNeed !== dStatus && <span className="crm-chip neutral">{pNeed}</span>}
                        </div>
                      </td>
                      <td style={{ whiteSpace: "nowrap", fontSize: 12.5 }}>
                        <div>最近：{row.last_contact_at || "—"}</div>
                        <div style={{ color: row.next_follow_up_at ? "#b45309" : "#64748b", fontWeight: row.next_follow_up_at ? 600 : 400 }}>
                          下次：{row.next_follow_up_at || "未设置"}
                        </div>
                      </td>
                      <td style={{ maxWidth: 300 }}>
                        {row.summary ? (
                          <div
                            style={{
                              fontSize: 12.5,
                              color: "#334155",
                              display: "-webkit-box",
                              WebkitLineClamp: 2,
                              WebkitBoxOrient: "vertical",
                              overflow: "hidden",
                            }}
                            title={row.summary}
                          >
                            {row.summary}
                          </div>
                        ) : (
                          <span className="crm-row-sub">暂无描述</span>
                        )}
                        <div className="crm-customer-mini-meta" style={{ marginTop: 4 }}>
                          <span>跟进 {row.followup_count || 0}</span>
                          <span>家庭 {row.family_count || 0}</span>
                          <span>体检 {row.medical_report_count || 0}</span>
                          <span>保单 {row.policy_count || 0}</span>
                          <span>方案 {row.proposal_count || 0}</span>
                        </div>
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                          <button
                            type="button"
                            className="primary"
                            onClick={() => openCustomerDetailModal(row.id)}
                          >
                            查看明细
                          </button>
                          {row.kb_category_id && c.can("knowledge") && (
                            <button
                              type="button"
                              onClick={() => c.go("knowledge", row.kb_category_id)}
                              title="打开该客户在 7-客户档案 中的专属知识库目录"
                            >
                              <BookOpen size={13} />
                            </button>
                          )}
                          {!row.read_only && (
                            <>
                              <button
                                type="button"
                                title="编辑客户档案"
                                onClick={() => {
                                  setCustDupConflict(null);
                                  setCustModal({
                                    mode: "edit",
                                    data: {
                                      ...row,
                                      customer_type: row.customer_type || "新客户",
                                      follow_level: normalizeFollowGradeValue(row.follow_level),
                                      proposal_need: row.proposal_need || (row.has_proposal ? "已出方案" : "没聊到方案"),
                                      deal_status: row.deal_status || "未成交",
                                      wechat_tags: Array.isArray(row.wechat_tags) ? row.wechat_tags.join("，") : row.wechat_tags || "",
                                    },
                                  });
                                }}
                              >
                                <Pencil size={13} />
                              </button>
                              <button
                                type="button"
                                title="删除客户"
                                onClick={() => handleDeleteCustomer(row.id)}
                              >
                                <Trash2 size={13} />
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {/* POPUP MODAL: Customer 360° Detail View (Opens when clicking customer name) */}
      {selectedId && (
        <Modal
          title={customer ? `客户 360° 档案明细 — ${customer.name || customer.wechat_name}` : "客户 360° 档案明细"}
          onClose={() => {
            setSelectedId("");
            setDetail(null);
          }}
          closeOnBackdrop={true}
          className="crm-customer-detail-modal"
        >
          {detailLoading && !customer ? (
            <CartoonLoading compact text="正在加载客户 360° 档案…" />
          ) : !customer ? (
            <Empty title="未找到该客户档案" body="该客户可能已被删除，请关闭弹窗后刷新列表。" />
          ) : (
            <div style={{ display: "grid", gap: 16 }}>
              <Card>
                <div className="crm-profile-header">
                  <div>
                    <div className="crm-row-title">
                      <h2 style={{ margin: 0, fontSize: 20 }}>{customer.name}</h2>
                      <span className="crm-chip teal">{customer.source || "微信私域"}</span>
                      <span className="crm-chip neutral">{customer.customer_type || "新客户"}</span>
                      <span className="crm-chip neutral">等级：{customer.follow_level || "C"}</span>
                      <Badge value={customer.deal_status || "未成交"} />
                      {customer.proposal_need &&
                        customer.proposal_need !== customer.deal_status && (
                          <span className="crm-chip good">{customer.proposal_need}</span>
                        )}
                      {customer.has_proposal &&
                        customer.deal_status !== "已出方案" &&
                        customer.proposal_need !== "已出方案" && (
                          <span className="crm-chip good">已出方案</span>
                        )}
                      {customer.is_own === false && customer.owner_name && (
                        <span className="crm-chip neutral">所属账号：{customer.owner_name}</span>
                      )}
                    </div>
                    <p className="crm-row-sub" style={{ marginTop: 6 }}>
                      微信名称：<strong>{customer.wechat_name}</strong>
                      {customer.wechat_remark ? `（备注：${customer.wechat_remark}）` : ""} · 最近沟通：
                      <strong>{customer.last_contact_at || "未记录"}</strong> · 下次跟进：
                      <strong>{customer.next_follow_up_at || "未设置"}</strong>
                      {customer.phone ? ` · 手机：${customer.phone}` : ""}
                      {customer.budget ? ` · 预算：${customer.budget}` : ""}
                    </p>
                    <p className="crm-row-sub">
                      共享知识库专属目录：<code>{customer.kb_category_path || "7-客户档案"}</code>
                      {customer.last_chat_sync_at && <> · 上次同步：{customer.last_chat_sync_at}</>}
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
                    {customer.communication_notes && (
                      <p className="crm-row-sub" style={{ marginTop: 4, color: "#0f766e" }}>
                        <strong>沟通备注：</strong>
                        {customer.communication_notes}
                      </p>
                    )}
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "flex-start" }}>
                    {customer.kb_category_id && (
                      <a
                        className="crm-btn-link"
                        href={`/api/knowledge/export-zip?category_id=${encodeURIComponent(customer.kb_category_id)}`}
                        download
                        title="打包下载该客户名下知识库文件夹与全部原件"
                      >
                        <Download size={14} /> 打包下载知识库 (.zip)
                      </a>
                    )}
                    {customer.kb_category_id && c.can("knowledge") && (
                      <button onClick={() => c.go("knowledge", customer.kb_category_id)}>
                        <BookOpen size={14} /> 知识库档案
                      </button>
                    )}
                    {!customer.read_only && (
                      <>
                        <button
                          onClick={() => {
                            setCustDupConflict(null);
                            setCustModal({
                              mode: "edit",
                              data: {
                                ...customer,
                                customer_type: customer.customer_type || "新客户",
                                follow_level: normalizeFollowGradeValue(customer.follow_level),
                                proposal_need:
                                  customer.proposal_need || (customer.has_proposal ? "已出方案" : "没聊到方案"),
                                deal_status: customer.deal_status || "未成交",
                                wechat_tags: (customer.wechat_tags || []).join("，"),
                              },
                            });
                          }}
                        >
                          <Pencil size={14} /> 编辑档案
                        </button>
                        <button onClick={() => handleDeleteCustomer(customer.id)} title="删除客户">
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
              {tab === "family_medical" &&
                (() => {
                  const medicalKbDocs = kbDocs.filter((d) => String(d.file_category || "") === "medical");
                  const medicalZipDocs = medicalKbDocs.filter((d) => String(d.file_ext || "").toLowerCase() === ".zip");
                  const medicalItemDocs = medicalKbDocs.filter(
                    (d) => String(d.file_ext || "").toLowerCase() !== ".zip" && d.crm_doc_type !== "medical_report",
                  );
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
                        title={`体检报告 AI 异常总结与归类原件（${reports.length} 份总结 · ${medicalItemDocs.length} 份归类原件）`}
                        subtitle="支持多张体检长截图 / 多份 PDF / ZIP 压缩包一次性批量上传，系统自动矫正旋转、分片高清识别文字并提炼异常项"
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
                        ) : !medicalItemDocs.length ? (
                          <Empty
                            title="暂无体检报告"
                            body="同步微信含体检报告压缩包或下方批量上传家庭成员体检照片/PDF后，AI 将自动识别文字并沉淀结构化异常总结。"
                          />
                        ) : null}

                        {/* Categorized Medical Original Files & Images */}
                        {(medicalItemDocs.length > 0 || medicalZipDocs.length > 0) && (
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
                                  已归类体检与病历原件（共 {medicalItemDocs.length} 份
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
                              手动补充上传体检报告（支持多选批量上传 PDF / Word / Excel / ZIP 压缩包 / 多张体检照片）
                            </div>
                            <div className="crm-form-row-2">
                              <select
                                value={medMemberId}
                                onChange={(e) => setMedMemberId(e.target.value)}
                                aria-label="受检家庭成员"
                              >
                                {familyMembers.map((m) => (
                                  <option key={m.id} value={m.id}>
                                    {m.name}（{m.relation}）
                                  </option>
                                ))}
                              </select>
                              <input
                                ref={medFileInputRef}
                                type="file"
                                multiple
                                data-testid="crm-medical-batch-input"
                                accept=".pdf,.docx,.doc,.xlsx,.xls,.zip,.md,.txt,.rtf,.png,.jpg,.jpeg,.webp,.gif,.bmp"
                                onChange={(e) => setMedFiles(e.target.files ? Array.from(e.target.files) : [])}
                              />
                            </div>
                            {medFiles.length > 0 && (
                              <div className="crm-row-sub" style={{ color: "#1d4ed8", fontWeight: 600 }}>
                                已选择 {medFiles.length} 个文件：{medFiles.map((f) => f.name).join("、")}
                              </div>
                            )}
                            <textarea
                              rows={3}
                              placeholder="粘贴体检报告异常结论（可选，如：甲状腺右叶见4mm结节 TI-RADS 3级，轻度脂肪肝，甘油三酯偏高…）"
                              value={medText}
                              onChange={(e) => setMedText(e.target.value)}
                            />
                            <div style={{ display: "flex", justifyContent: "flex-end" }}>
                              <button className="primary" onClick={() => void submitMedicalReport()} disabled={medUploading}>
                                <HeartPulse size={14} />{" "}
                                {medUploading ? "正在识别报告并生成总结…" : "上传并生成体检异常总结"}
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
                          setPolicyFiles([]);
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
                        <Plus size={14} /> 录入 / 批量上传家庭保单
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
                      body="记录父母、配偶及子女的已有保单，支持多选电子保单文件批量上传。"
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
                        <strong>或批量上传已有沟通方案文件（支持多选 Excel / Word / PDF / 图片）：</strong>
                        <input
                          placeholder="方案标题（可选，如：一家四口1.0配置表）"
                          value={uploadPropTitle}
                          onChange={(e) => setUploadPropTitle(e.target.value)}
                        />
                        <input
                          ref={propFileInputRef}
                          type="file"
                          multiple
                          accept=".xlsx,.xls,.csv,.docx,.doc,.pdf,.png,.jpg,.jpeg,.webp,.bmp,.md"
                          onChange={(e) => setUploadPropFiles(e.target.files ? Array.from(e.target.files) : [])}
                        />
                        <button onClick={() => void submitUploadProposal()} disabled={uploadPropBusy}>
                          <Upload size={14} />{" "}
                          {uploadPropBusy
                            ? "上传中…"
                            : uploadPropFiles.length > 1
                              ? `批量上传 (${uploadPropFiles.length})`
                              : "上传留存"}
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
                      <Empty title="暂无方案记录" body="点击上方按钮让 AI 联动产品库一键生成对比方案，或批量上传您的家庭保障表。" />
                    )}
                  </Card>
                </>
              )}

              {/* TAB 5: Shared Knowledge Base Archive */}
              {tab === "kb" &&
                (() => {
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
                      subtitle="支持多文件批量上传、本地文件夹智能匹配同步，以及连同当前目录结构一键打包下载"
                      action={
                        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                          {customer.kb_category_id && (
                            <a
                              className="crm-btn-link"
                              href={`/api/knowledge/export-zip?category_id=${encodeURIComponent(customer.kb_category_id)}`}
                              download
                            >
                              <Download size={14} /> 打包下载此客户目录 (.zip)
                            </a>
                          )}
                          {customer.kb_category_id && c.can("knowledge") && (
                            <button className="primary" onClick={() => c.go("knowledge", customer.kb_category_id)}>
                              <BookOpen size={14} /> 在共享知识库中管理
                            </button>
                          )}
                        </div>
                      }
                    >
                      {!customer.read_only && (
                        <div className="crm-local-sync-strip" style={{ marginBottom: 12 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 8, flex: "1 1 280px", flexWrap: "wrap" }}>
                            <FolderOpen size={15} style={{ color: "#1d4ed8" }} />
                            <span style={{ fontSize: 12.5, fontWeight: 600, color: "#1e3a8a" }}>
                              同步本地资料到「{customer.name}」名下知识库：
                            </span>
                            <input
                              value={custLocalSyncDir}
                              onChange={(e) => {
                                setCustLocalSyncDir(e.target.value);
                                setCustLocalBrowserFiles([]);
                              }}
                              placeholder="选择本地文件夹路径，自动拉取并分类归入当前客户知识库…"
                              style={{ flex: "1 1 220px" }}
                            />
                          </div>
                          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                            <button type="button" onClick={() => void handlePickLocalDir(true)} disabled={syncingCustLocalKb}>
                              <FolderOpen size={13} /> 选择本地位置
                            </button>
                            <button
                              type="button"
                              className="primary"
                              onClick={() => void handleRunLocalSmartSync(true)}
                              disabled={syncingCustLocalKb || (!custLocalSyncDir.trim() && custLocalBrowserFiles.length === 0)}
                            >
                              <RefreshCw size={13} /> {syncingCustLocalKb ? "同步归档中…" : "同步到当前客户知识库"}
                            </button>
                            <input
                              hidden
                              multiple
                              ref={custLocalDirInputRef}
                              type="file"
                              {...({ webkitdirectory: "", directory: "" } as any)}
                              onChange={(e) => {
                                const arr = e.target.files ? Array.from(e.target.files) : [];
                                if (arr.length > 0) {
                                  const firstRel = String((arr[0] as any).webkitRelativePath || arr[0].name);
                                  const folderName = firstRel.includes("/") ? firstRel.split("/")[0] : "本地所选文件夹";
                                  setCustLocalSyncDir(`${folderName}（已选 ${arr.length} 个文件）`);
                                  setCustLocalBrowserFiles(arr);
                                }
                                e.target.value = "";
                              }}
                            />
                          </div>
                        </div>
                      )}

                      <div
                        style={{
                          display: "grid",
                          gap: 10,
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
                              <Upload size={13} /> {kbUploading ? "批量上传并分类中…" : "批量上传往来文件 / 图片"}
                              <input
                                type="file"
                                multiple
                                hidden
                                disabled={kbUploading}
                                accept=".png,.jpg,.jpeg,.webp,.gif,.bmp,.pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt,.csv,.txt,.md,.rtf,.ofd,.mp4,.mov,.mp3,.m4a,.wav,.zip,.rar,.7z"
                                onChange={(e) => void handleUploadExchangeFiles(e.target.files, e.target)}
                              />
                            </label>
                          </div>
                        )}
                      </div>

                      {!totalShownCount ? (
                        <Empty
                          title="当前分类下暂无往来文件或图片"
                          body="可点击上方「选择本地位置 → 同步到当前客户知识库」或「批量上传往来文件 / 图片」智能分类归档。"
                        />
                      ) : (
                        <div style={{ display: "grid", gap: 18 }}>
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
            </div>
          )}
        </Modal>
      )}

      {/* Modal: Screenshot 4 Revamped Create / Edit Customer ("录入新客户") */}
      {custModal && (
        <Modal
          title={custModal.mode === "create" ? "录入新客户" : "编辑客户档案"}
          onClose={() => {
            setCustModal(null);
            setCustDupConflict(null);
          }}
          className="crm-entry-modal"
        >
          <div style={{ display: "grid", gap: 14 }}>
            <div className="crm-entry-grid-2">
              <Field label="客户名">
                <input
                  placeholder="如：张女士"
                  value={custModal.data.name || ""}
                  onChange={(e) => {
                    setCustDupConflict(null);
                    setCustModal({ ...custModal, data: { ...custModal.data, name: e.target.value } });
                  }}
                />
              </Field>
              <Field label="客户来源">
                <select
                  value={custModal.data.source || ""}
                  onChange={(e) => setCustModal({ ...custModal, data: { ...custModal.data, source: e.target.value } })}
                >
                  <option value="">请选择客户来源</option>
                  {SOURCES.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </Field>
            </div>

            {(liveDuplicateCustomer || custDupConflict) && (
              <div className="crm-dup-warning-banner" role="alert" data-testid="crm-dup-name-alert">
                <div>
                  <AlertTriangle size={14} style={{ verticalAlign: "text-bottom", marginRight: 5 }} />
                  {custDupConflict?.message ||
                    `提示：系统中已存在完全同名客户「${liveDuplicateCustomer?.name || liveDuplicateCustomer?.wechat_name}」（来源：${liveDuplicateCustomer?.source || "微信私域"}）。`}
                </div>
                <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
                  {(custDupConflict?.existingId || liveDuplicateCustomer?.id) && (
                    <button
                      type="button"
                      onClick={() => {
                        const targetId = String(custDupConflict?.existingId || liveDuplicateCustomer?.id || "");
                        setCustModal(null);
                        setCustDupConflict(null);
                        openCustomerDetailModal(targetId);
                      }}
                    >
                      打开已有同名客户
                    </button>
                  )}
                  {custDupConflict && (
                    <button
                      type="button"
                      className="primary"
                      onClick={() => void saveCustomerModal(true)}
                      disabled={savingCustomer}
                      data-testid="crm-confirm-duplicate-save-btn"
                    >
                      确认仍要重复添加
                    </button>
                  )}
                </div>
              </div>
            )}

            <div className="crm-entry-grid-2">
              <Field label="客户属性">
                <select
                  value={custModal.data.customer_type || "新客户"}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, customer_type: e.target.value } })
                  }
                >
                  {CUSTOMER_TYPES.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="跟进等级">
                <select
                  value={normalizeFollowGradeValue(custModal.data.follow_level)}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, follow_level: e.target.value } })
                  }
                >
                  {FOLLOW_GRADES.map((g) => (
                    <option key={g} value={g}>
                      {g}
                    </option>
                  ))}
                </select>
              </Field>
            </div>

            <div className="crm-entry-grid-2">
              <Field label="最近沟通">
                <input
                  type="date"
                  value={custModal.data.last_contact_at || ""}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, last_contact_at: e.target.value } })
                  }
                />
              </Field>
              <Field label="下次跟进">
                <input
                  type="date"
                  value={custModal.data.next_follow_up_at || ""}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, next_follow_up_at: e.target.value } })
                  }
                />
              </Field>
            </div>

            <div className="crm-entry-grid-2">
              <Field label="是否需要做方案">
                <select
                  value={custModal.data.proposal_need || "没聊到方案"}
                  onChange={(e) =>
                    setCustModal({ ...custModal, data: { ...custModal.data, proposal_need: e.target.value } })
                  }
                >
                  {PROPOSAL_NEEDS.map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="成交状态">
                <select
                  value={custModal.data.deal_status || "未成交"}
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

            <Field label="客户情况描述">
              <textarea
                rows={3}
                placeholder="例如：家庭成员、健康情况、已有保障、预算与重点需求..."
                value={custModal.data.summary || ""}
                onChange={(e) => setCustModal({ ...custModal, data: { ...custModal.data, summary: e.target.value } })}
              />
            </Field>

            <Field label="沟通备注">
              <textarea
                rows={3}
                placeholder="记录需求、健康情况、方案与下一步约定..."
                value={custModal.data.communication_notes || ""}
                onChange={(e) =>
                  setCustModal({ ...custModal, data: { ...custModal.data, communication_notes: e.target.value } })
                }
              />
            </Field>

            {custModal.mode === "edit" && (
              <details>
                <summary className="crm-details-summary">展开更多微信与联系方式字段（微信名 / 微信备注 / 标签 / 手机）</summary>
                <div className="crm-entry-grid-2" style={{ marginTop: 10 }}>
                  <Field label="微信名称">
                    <input
                      value={custModal.data.wechat_name || ""}
                      onChange={(e) =>
                        setCustModal({ ...custModal, data: { ...custModal.data, wechat_name: e.target.value } })
                      }
                    />
                  </Field>
                  <Field label="微信备注">
                    <input
                      value={custModal.data.wechat_remark || ""}
                      onChange={(e) =>
                        setCustModal({ ...custModal, data: { ...custModal.data, wechat_remark: e.target.value } })
                      }
                    />
                  </Field>
                  <Field label="微信标签（逗号分隔）">
                    <input
                      value={custModal.data.wechat_tags || ""}
                      onChange={(e) =>
                        setCustModal({ ...custModal, data: { ...custModal.data, wechat_tags: e.target.value } })
                      }
                    />
                  </Field>
                  <Field label="手机号">
                    <input
                      value={custModal.data.phone || ""}
                      onChange={(e) =>
                        setCustModal({ ...custModal, data: { ...custModal.data, phone: e.target.value } })
                      }
                    />
                  </Field>
                </div>
              </details>
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, paddingTop: 4 }}>
              <button
                type="button"
                onClick={() => {
                  setCustModal(null);
                  setCustDupConflict(null);
                }}
              >
                取消
              </button>
              <button
                type="button"
                className="primary"
                onClick={() => void saveCustomerModal(false)}
                disabled={savingCustomer}
              >
                {savingCustomer ? "正在保存…" : "保存客户"}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Modal: Import Customers from Excel/CSV Template */}
      {importModalOpen && (
        <Modal title="批量导入客户资料（Excel / CSV 模板）" onClose={() => setImportModalOpen(false)}>
          <div style={{ display: "grid", gap: 12 }}>
            <Notice>
              请先下载系统生成的最新 <strong>CRM客户资料导入模板 (.xlsx)</strong>（与「录入新客户」字段结构完全一致，自带下拉选项与示例行），填写后上传即可批量建立客户档案及知识库专属目录。
            </Notice>
            <div style={{ display: "flex", gap: 8 }}>
              <a className="crm-btn-link" href="/api/crm/customers/import-template" download>
                <Download size={14} /> 下载客户导入模板 (.xlsx)
              </a>
            </div>
            <Field label="选择填写好的模板文件（.xlsx 或 .csv）">
              <input
                type="file"
                accept=".xlsx,.csv"
                onChange={(e) => {
                  setImportFile(e.target.files?.[0] || null);
                  setImportResult(null);
                }}
              />
            </Field>
            <Field label="遇到完全重名客户时的处理方式">
              <select
                value={importStrategy}
                onChange={(e) => setImportStrategy(e.target.value as "skip_warn" | "update_existing" | "create_anyway")}
              >
                <option value="skip_warn">跳过重名客户并给予明确提示（推荐）</option>
                <option value="update_existing">覆盖更新系统中已有的同名客户资料</option>
                <option value="create_anyway">允许重名，仍新增为独立客户档案</option>
              </select>
            </Field>

            {importResult && (
              <div
                className="crm-dup-warning-banner"
                style={
                  Number(importResult.duplicate_count || 0) > 0
                    ? undefined
                    : { background: "#f0fdf4", borderColor: "#bbf7d0", color: "#166534" }
                }
              >
                <div>
                  <strong>{importResult.message}</strong>
                </div>
                {Array.isArray(importResult.duplicates) && importResult.duplicates.length > 0 && (
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                    {importResult.duplicates.slice(0, 10).map((dup: Row, idx: number) => (
                      <li key={idx}>
                        第 {dup.row} 行「{dup.name}」：{dup.reason}
                      </li>
                    ))}
                  </ul>
                )}
                {Array.isArray(importResult.errors) && importResult.errors.length > 0 && (
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18, color: "#b91c1c" }}>
                    {importResult.errors.slice(0, 8).map((er: Row, idx: number) => (
                      <li key={idx}>
                        第 {er.row} 行：{er.reason}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" onClick={() => setImportModalOpen(false)}>
                关闭
              </button>
              <button
                type="button"
                className="primary"
                disabled={!importFile || importingTemplate}
                onClick={() => void handleSubmitImportTemplate()}
                data-testid="crm-submit-import-template-btn"
              >
                <Upload size={14} /> {importingTemplate ? "正在导入…" : "开始导入客户资料"}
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

      {/* Modal: Add Family Policy (Batch file upload supported) */}
      {policyModal && (
        <Modal title="录入 / 批量上传客户家庭保单" onClose={() => setPolicyModal(null)}>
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
              <Field label="产品名称（批量上传文件时可留空，自动按文件名识别）">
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
            <Field label="保单附件（支持多选批量上传 PDF / 图片 / ZIP，可选）">
              <input
                type="file"
                multiple
                accept=".pdf,.png,.jpg,.jpeg,.webp,.bmp,.docx,.zip"
                onChange={(e) => setPolicyFiles(e.target.files ? Array.from(e.target.files) : [])}
              />
            </Field>
            {policyFiles.length > 0 && (
              <div className="crm-row-sub" style={{ color: "#1d4ed8" }}>
                已选 {policyFiles.length} 份文件：{policyFiles.map((f) => f.name).join("、")}
              </div>
            )}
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
