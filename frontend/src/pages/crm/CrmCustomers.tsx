import { type ReactNode, useEffect, useRef, useState } from "react";
import {
  Plus,
  Search,
  UserPlus,
  HeartPulse,
  Sparkles,
  FileText,
  Upload,
  Trash2,
  Download,
  ExternalLink,
  Printer,
  Copy,
  RefreshCw,
  FolderOpen,
  AlertTriangle,
  Clock,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  MessageSquare,
  X,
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
import "./crm-customers.css";

const SOURCES = ["抖音", "小红书", "视频号", "公众号", "转介绍", "缘故", "老客复购"];
const CUSTOMER_TYPES = ["新客户", "老客户"];
const FOLLOW_GRADES = ["S", "A", "B", "C"];
const PROPOSAL_NEEDS = ["没聊到方案", "需要做方案", "方案制作中", "已出方案", "暂不需要"];
const POLICY_CATS = ["医疗险", "重疾险", "意外险", "定期寿险", "终身寿险", "年金险", "护理险", "财产险", "其他"];

function normalizeSourceDisplay(raw?: string | null): string {
  const s = String(raw || "").trim();
  if (!s || s === "微信私域" || s === "未标注来源") return SOURCES[0];
  return s;
}

function normalizeCustomerTypeValue(raw?: string | null): string {
  const t = String(raw || "").trim();
  return t === "老客户" ? "老客户" : "新客户";
}

function normalizeFollowGradeValue(raw?: string | null): string {
  const s = String(raw || "").trim().toUpperCase();
  if (s.startsWith("S")) return "S";
  if (s.startsWith("A")) return "A";
  if (s.startsWith("B")) return "B";
  return "C";
}

function sourceHighlightClass(raw?: string | null): string {
  const s = String(raw || "").trim();
  if (s === "抖音") return "crm-source-douyin";
  if (s === "小红书") return "crm-source-xhs";
  if (s === "视频号") return "crm-source-channels";
  if (s === "公众号") return "crm-source-gzh";
  if (s === "转介绍") return "crm-source-referral";
  if (s === "缘故") return "crm-source-acquaintance";
  if (s === "老客复购") return "crm-source-repurchase";
  return "crm-source-default";
}

function customerTypeHighlightClass(raw?: string | null): string {
  const t = String(raw || "新客户").trim();
  if (t === "老客户") return "crm-type-old";
  if (t === "转介绍客户") return "crm-type-referral";
  if (t === "潜在客户") return "crm-type-potential";
  if (t === "同行/合作") return "crm-type-partner";
  return "crm-type-new";
}

function followGradeHighlightClass(raw?: string | null): string {
  const g = normalizeFollowGradeValue(raw);
  if (g === "S") return "crm-grade-s";
  if (g === "A") return "crm-grade-a";
  if (g === "B") return "crm-grade-b";
  return "crm-grade-c";
}

function proposalNeedHighlightClass(raw?: string | null): string {
  const p = String(raw || "没聊到方案").trim();
  if (p === "需要做方案") return "crm-prop-needed";
  if (p === "方案制作中") return "crm-prop-making";
  if (p === "已出方案") return "crm-prop-done";
  return "crm-prop-idle";
}

function parseIsoDayUtc(ymd?: string | null): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(ymd || "").trim());
  if (!m) return null;
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

function getShanghaiTodayUtc(): number {
  const todayStr = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
  return parseIsoDayUtc(todayStr) ?? Date.now();
}

function computeFollowupCountdown(
  lastContactAt?: string | null,
  nextFollowUpAt?: string | null,
  dealStatus?: string | null,
): { text: string; tone: string } | null {
  const todayUtc = getShanghaiTodayUtc();
  const nextUtc = parseIsoDayUtc(nextFollowUpAt);
  if (nextUtc !== null) {
    const diffDays = Math.round((nextUtc - todayUtc) / 86400000);
    if (diffDays < 0) {
      if (dealStatus === "已成交" || dealStatus === "已流失") {
        return { text: `${dealStatus} · 距计划 ${Math.abs(diffDays)} 天`, tone: "is-elapsed" };
      }
      return { text: `已超期 ${Math.abs(diffDays)} 天`, tone: "is-overdue" };
    }
    if (diffDays === 0) {
      return { text: "倒计时 0 天（今日跟进）", tone: "is-today" };
    }
    if (diffDays <= 3) {
      return { text: `倒计时 ${diffDays} 天`, tone: "is-soon" };
    }
    return { text: `倒计时 ${diffDays} 天`, tone: "is-calm" };
  }

  const lastUtc = parseIsoDayUtc(lastContactAt);
  if (lastUtc !== null) {
    const sinceDays = Math.max(0, Math.round((todayUtc - lastUtc) / 86400000));
    const cycleRemain = 7 - sinceDays;
    if (cycleRemain > 0) {
      return { text: `倒计时 ${cycleRemain} 天（7日跟进）`, tone: "is-soon" };
    }
    if (cycleRemain === 0) {
      return { text: "倒计时 0 天（满7日待跟进）", tone: "is-today" };
    }
    return { text: `距上次沟通 ${sinceDays} 天`, tone: dealStatus === "已成交" ? "is-elapsed" : "is-overdue" };
  }
  return null;
}

interface MedicalTimelineRecord {
  date: string;
  finding: string;
  changeInterpretation: string;
  source: string;
}

interface MedicalSourceLinkItem {
  label: string;
  fileName: string;
  fileId: string;
  kbDocId: string;
}

interface MedicalSourceGroup {
  groupTitle: string;
  items: MedicalSourceLinkItem[];
}

interface MedicalIssueSection {
  issueName: string;
  severity: string;
  conclusion: string;
  records: MedicalTimelineRecord[];
  singleNarrative: string;
  singleBullets: string[];
  singleNote: string;
  focusPoints: string[];
  currentFocus: string;
  sources: string[];
}

interface MedicalTimelineView {
  docTitle: string;
  personLabel: string;
  headline: string;
  dateRange: string;
  scopeParagraph: string;
  dedupNote: string;
  dataGaps: string;
  overallJudgments: string[];
  overview: string;
  issueSections: MedicalIssueSection[];
  priorityOrder: string[];
  urgentNotice: string;
  isUrgentAlert: boolean;
  sourceGroups: MedicalSourceGroup[];
  copyMarkdown: string;
}

function stripInlineMd(raw: string): string {
  return String(raw || "")
    .replace(/\*\*\s*(.+?)\s*\*\*/g, "$1")
    .replace(/__\s*(.+?)\s*__/g, "$1")
    .replace(/^#+\s*/, "")
    .trim();
}

function cleanConclusionPrefix(raw: string): string {
  return stripInlineMd(raw).replace(/^(?:项目结论|结论)\s*[：:]\s*/, "").trim();
}

function formatCnDateFront(rawYmd: string): string {
  const s = String(rawYmd || "").trim();
  const m4 = /(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})/.exec(s);
  if (m4) return `${Number(m4[1])}年${Number(m4[2])}月${Number(m4[3])}日`;
  const m2 = /^(\d{2})[-_.](\d{1,2})[-_.](\d{1,2})/.exec(s);
  if (m2) return `20${String(Number(m2[1])).padStart(2, "0")}年${Number(m2[2])}月${Number(m2[3])}日`;
  return s;
}

function formatCnDateRangeFront(dateRange: string): { text: string; isMulti: boolean } {
  const raw = String(dateRange || "").trim();
  if (!raw || raw === "未注明日期") return { text: "未注明具体日期", isMulti: false };
  const parts = raw
    .split(/\s*(?:~|～|至|—|--)\s*/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length >= 2 && parts[0] !== parts[parts.length - 1]) {
    return { text: `${formatCnDateFront(parts[0])}至${formatCnDateFront(parts[parts.length - 1])}`, isMulti: true };
  }
  return { text: formatCnDateFront(parts[0]), isMulti: false };
}

function cleanPriorityItemFront(raw: string): string {
  let s = String(raw || "").trim();
  for (let i = 0; i < 3; i += 1) {
    const prev = s;
    s = s.replace(/^\s*(?:\d+\s*[.、)）]\s*)+/, "");
    s = s.replace(/^\*\*\s*(?:\d+\s*[.、)）]\s*)+/, "**");
    if (s === prev) break;
  }
  return s.trim();
}

function cleanOverallJudgmentFront(raw: string): string {
  return stripInlineMd(String(raw || ""))
    .replace(/^(?:资料明确记载的主要问题包括|报告明确记载的主要问题包括|主要问题包括|总体判断)\s*[：:]\s*/, "")
    .trim();
}

function renderInlineMdNodes(raw: string): ReactNode {
  const text = String(raw || "").trim();
  if (!text) return null;
  const nodes: ReactNode[] = [];
  const regex = /\*\*\s*([^*]+?)\s*\*\*/g;
  let lastIdx = 0;
  let match: RegExpExecArray | null;
  let keyIdx = 0;
  while ((match = regex.exec(text)) !== null) {
    if (match.index > lastIdx) {
      nodes.push(text.slice(lastIdx, match.index).replace(/\*\*/g, ""));
    }
    nodes.push(<strong key={`b-${keyIdx++}`}>{match[1]}</strong>);
    lastIdx = regex.lastIndex;
  }
  if (lastIdx < text.length) {
    nodes.push(text.slice(lastIdx).replace(/\*\*/g, ""));
  }
  return nodes.length > 0 ? nodes : text.replace(/\*\*/g, "");
}

const GENERIC_MEMBER_NAMES_FRONT = new Set([
  "本人",
  "自己",
  "我的",
  "客户",
  "患者",
  "病人",
  "受检人",
  "受检者",
  "被检人",
  "体检人",
  "母亲",
  "妈妈",
  "老妈",
  "婆婆",
  "岳母",
  "父亲",
  "爸爸",
  "老爸",
  "公公",
  "岳父",
  "父母",
  "老人",
  "家人",
  "家属",
  "亲属",
  "其他",
  "配偶",
  "老公",
  "老婆",
  "丈夫",
  "妻子",
  "爱人",
  "先生",
  "太太",
  "儿子",
  "女儿",
  "孩子",
  "小孩",
  "宝宝",
  "大宝",
  "二宝",
  "子女",
]);

function isGenericMemberNameFront(name: string): boolean {
  const s = String(name || "").trim();
  return !s || GENERIC_MEMBER_NAMES_FRONT.has(s);
}

function resolveRealExamineeNameFront(
  customerName: string,
  memberName: string,
  relation: string,
  examineeName?: string,
): string {
  const ex = String(examineeName || "").trim();
  if (ex && !isGenericMemberNameFront(ex)) return ex;
  const mName = String(memberName || "").trim();
  const cName = String(customerName || "").trim();
  const rel = String(relation || "本人").trim();
  if (mName && !isGenericMemberNameFront(mName)) {
    if (rel !== "本人" || mName !== cName) return mName;
  }
  return "";
}

function buildPersonDesignationFront(
  customerName: string,
  memberName: string,
  relation: string,
  examineeName?: string,
): string {
  const realNm = resolveRealExamineeNameFront(customerName, memberName, relation, examineeName);
  if (realNm) return realNm;
  const cName = String(customerName || "客户").trim();
  const mName = String(memberName || "").trim();
  const rel = String(relation || "本人").trim();
  if (rel === "本人") {
    const base = cName || (mName && mName !== "本人" ? mName : "客户");
    return `${base} 本人`;
  }
  const shortRole = mName && mName !== cName ? mName : rel;
  return cName && cName !== shortRole ? `${cName} ${shortRole}` : shortRole;
}

function buildDocTitleFront(
  customerName: string,
  memberName: string,
  relation: string,
  examineeName?: string,
): string {
  const realNm = resolveRealExamineeNameFront(customerName, memberName, relation, examineeName);
  if (realNm) return `${realNm}的异常分析总结`;
  const cName = String(customerName || "客户").trim();
  const mName = String(memberName || "").trim();
  const rel = String(relation || "本人").trim();
  if (rel === "本人") return "本人的异常分析总结";
  const shortRole = mName && mName !== cName ? mName : rel;
  return `${shortRole}的异常分析总结`;
}

function humanizeSourceFileFront(fileName: string, fallbackDate: string): { sortKey: string; groupTitle: string; label: string } {
  const baseName = String(fileName || "").replace(/\\/g, "/").split("/").pop() || "";
  const stem = baseName.replace(/\.[^.]+$/, "").replace(/^[A-Za-z0-9\u4e00-\u9fff]+_[0-9a-f]{8}_/, "");
  let sortKey = fallbackDate || "9999-99-99";
  let cnDt = "";
  let rest = stem;

  if (!stem.startsWith("微信图片_")) {
    const m4 = /^(20\d{2})[-_.]?(\d{1,2})[-_.]?(\d{1,2})[_.\-\s]*(.*)$/.exec(stem);
    const m2 = !m4 ? /^(\d{2})[-_.](\d{1,2})[-_.](\d{1,2})[_.\-\s]*(.*)$/.exec(stem) : null;
    if (m4) {
      const y = Number(m4[1]);
      const mo = Number(m4[2]);
      const d = Number(m4[3]);
      if (mo >= 1 && mo <= 12 && d >= 1 && d <= 31) {
        sortKey = `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
        cnDt = `${y}年${mo}月${d}日`;
        rest = m4[4].trim();
      }
    } else if (m2) {
      const y = 2000 + Number(m2[1]);
      const mo = Number(m2[2]);
      const d = Number(m2[3]);
      if (mo >= 1 && mo <= 12 && d >= 1 && d <= 31) {
        sortKey = `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
        cnDt = `${y}年${mo}月${d}日`;
        rest = m2[4].trim();
      }
    }
  }
  const cleanTail = /(?:病理|复查|超声|入院|门诊|病历|检验|化验)\d+$/.test(rest)
    ? rest.replace(/\d+$/, "").replace(/^[_-\s]+|[_-\s]+$/g, "")
    : rest.replace(/^[_-\s]+|[_-\s]+$/g, "");
  const label = stem.startsWith("微信图片_") || !cleanTail ? stem : cnDt ? `${cnDt}${cleanTail}` : cleanTail;
  const low = `${stem} ${label}`.toLowerCase();
  let groupTitle = "体检与其他检查资料";
  if (/(病理|住院|入院|出院|手术)/.test(low)) groupTitle = "手术病理及住院记录";
  else if (/(乳腺|乳癌|复查)/.test(low)) groupTitle = "专项复查与影像记录";
  else if (/(超声|彩超|b超|ct|mri|核磁|影像)/.test(low)) groupTitle = "超声与影像检查";
  else if (/(血|尿|生化|肝功|肾功|甲功|检验|化验|心电)/.test(low)) groupTitle = "检验与心电图检查";
  return { sortKey, groupTitle, label };
}

function renderTimelineMarkdownFront(view: Omit<MedicalTimelineView, "copyMarkdown">): string {
  const lines: string[] = [
    `# ${view.docTitle}`,
    "",
    `# ${view.headline}`,
    "",
    view.scopeParagraph,
    "",
    "## 总体判断",
    "",
  ];
  if (view.overallJudgments.length > 0) {
    lines.push("资料明确记载的主要问题包括：", "");
    for (const j of view.overallJudgments) {
      lines.push(`- ${j}`);
    }
  } else {
    lines.push(view.overview);
  }

  for (const sec of view.issueSections) {
    lines.push("", `## ${sec.issueName}`, "");
    if (sec.conclusion) {
      lines.push(`**项目结论：${sec.conclusion}**`, "");
    }
    if (sec.records.length >= 2) {
      lines.push("| 时间 | 检查及发现 | 变化与解读 |", "| --- | --- | --- |");
      for (const r of sec.records) {
        lines.push(
          `| ${r.date.replace(/\|/g, "｜")} | ${r.finding.replace(/\|/g, "｜")} | ${r.changeInterpretation.replace(/\|/g, "｜")} |`,
        );
      }
      lines.push("");
    } else {
      if (sec.singleNarrative) lines.push(sec.singleNarrative, "");
      if (sec.singleBullets.length > 0) {
        for (const b of sec.singleBullets) lines.push(`- ${b}`);
        lines.push("");
      }
      if (sec.singleNote) lines.push(sec.singleNote, "");
    }
    lines.push("### 目前重点", "");
    for (const fp of sec.focusPoints) {
      lines.push(`- ${fp}`);
    }
  }

  lines.push("", "## 建议优先顺序", "");
  view.priorityOrder.forEach((pItem, idx) => {
    lines.push(`${idx + 1}. ${pItem}`);
  });

  lines.push("", "## 需要尽快就医的情况", "", `${view.urgentNotice.replace(/[。]+$/, "")}。`);

  if (view.sourceGroups.length > 0) {
    lines.push("", "## 资料来源", "");
    for (const grp of view.sourceGroups) {
      lines.push(`${grp.groupTitle}：`, "");
      for (const it of grp.items) {
        lines.push(it.fileId ? `- [${it.label}](/api/crm/files/${it.fileId}?inline=1)` : `- ${it.label}`);
      }
      lines.push("");
    }
  }
  return lines.join("\n").trim();
}

function buildMedicalTimelineView(rep: Row, customerName?: string, memberMedDocs?: Row[]): MedicalTimelineView {
  const cName = customerName || "客户";
  const mName = String(rep.member_name || "");
  const mRel = String(rep.relation || "本人");
  const tdObj = rep.timeline_data && typeof rep.timeline_data === "object" ? rep.timeline_data : {};
  const exName = String(rep.examinee_name || tdObj.examinee_name || "").trim();
  const personLabel = buildPersonDesignationFront(cName, mName, mRel, exName);
  const defaultDocTitle = buildDocTitleFront(cName, mName, mRel, exName);
  const repDate = String(rep.report_date || "").trim() || "未注明日期";

  // Merge source file metadata from `rep.source_files` and `memberMedDocs`
  const sfMap = new Map<string, { fileName: string; fileId: string; kbDocId: string }>();
  if (Array.isArray(rep.source_files)) {
    for (const sf of rep.source_files) {
      if (sf && typeof sf === "object") {
        const fn = String(sf.file_name || "").trim();
        if (fn && !fn.toLowerCase().endsWith(".zip")) {
          sfMap.set(fn, {
            fileName: fn,
            fileId: String(sf.file_id || ""),
            kbDocId: String(sf.kb_doc_id || ""),
          });
        }
      }
    }
  }
  if (Array.isArray(memberMedDocs)) {
    for (const doc of memberMedDocs) {
      const fn = String(doc.file_name || doc.title || "").trim();
      if (fn && !fn.toLowerCase().endsWith(".zip") && !sfMap.has(fn)) {
        sfMap.set(fn, {
          fileName: fn,
          fileId: String(doc.crm_file_id || ""),
          kbDocId: String(doc.id || ""),
        });
      }
    }
  }

  const fileNames: string[] = Array.isArray(rep.file_names) && rep.file_names.length > 0
    ? rep.file_names.map((x: any) => String(x || "").trim()).filter((x: string) => Boolean(x) && !x.toLowerCase().endsWith(".zip"))
    : Array.from(sfMap.keys());
  const defaultSource = fileNames.length > 0 ? fileNames.slice(0, 3).join("、") : `${repDate} 体检资料`;

  const td = rep.timeline_data && typeof rep.timeline_data === "object" ? rep.timeline_data : {};
  const rawSections: any[] = Array.isArray(td.issue_sections)
    ? td.issue_sections
    : !(
          String(rep.ai_summary || "").includes("未识别到清晰文字") ||
          String(rep.raw_text || "").includes("未识别到清晰文字")
        ) && Array.isArray(rep.abnormal_items)
      ? rep.abnormal_items
          .filter((ab: any) => ab && String(ab.item || "").trim())
          .map((ab: any) => {
            const iname = stripInlineMd(String(ab.item || "异常提示"));
            const valTxt = stripInlineMd(String(ab.value || `报告提及${iname}`));
            return {
              issue_name: iname,
              severity: String(ab.severity || "中度观察"),
              conclusion: `${formatCnDateFront(repDate)}报告记载：${valTxt}`,
              records: [{ date: repDate, finding: valTxt, change_interpretation: "本次报告首次记载。", source: defaultSource }],
              single_narrative: `报告日期为${formatCnDateFront(repDate)}。报告原文记载：${valTxt.replace(/[。]+$/, "")}。`,
              focus_points: ["报告未提供进一步检查、复查周期或就诊建议，建议携原报告向医生确认。"],
              sources: [defaultSource],
            };
          })
      : [];

  const issueSections: MedicalIssueSection[] = rawSections.map((sec: any, idx: number) => {
    const recsRaw = Array.isArray(sec?.records) ? sec.records : [];
    const records: MedicalTimelineRecord[] = recsRaw
      .map((r: any) => ({
        date: String(r?.date || repDate).trim(),
        finding: stripInlineMd(String(r?.finding || "")),
        changeInterpretation: stripInlineMd(String(r?.change_interpretation || "本次报告首次记载。")),
        source: String(r?.source || defaultSource).trim(),
      }))
      .sort((a: MedicalTimelineRecord, b: MedicalTimelineRecord) => a.date.localeCompare(b.date));

    const issueName = stripInlineMd(String(sec?.issue_name || `异常问题 ${idx + 1}`)).replace(/^\d+[.、\s]+/, "");
    const conclusion = cleanConclusionPrefix(String(sec?.conclusion || ""));
    let singleNarrative = String(sec?.single_narrative || "").trim();
    if (records.length === 1 && !singleNarrative) {
      const r0 = records[0];
      const dtCn = formatCnDateFront(r0.date);
      const fdClean = r0.finding.replace(/[。]+$/, "");
      singleNarrative = dtCn && !fdClean.includes(dtCn) ? `检查记录日期为${dtCn}。报告记载：${fdClean}。` : `${fdClean}。`;
    }
    const singleBullets = Array.isArray(sec?.single_bullets)
      ? sec.single_bullets.map((b: any) => String(b || "").trim()).filter(Boolean)
      : [];
    const singleNote = String(sec?.single_note || "").trim();
    const rawFocusPts = Array.isArray(sec?.focus_points)
      ? sec.focus_points.map((x: any) => String(x || "").trim()).filter(Boolean)
      : [];
    const curFocus = String(sec?.current_focus || "").trim();
    const focusPoints =
      rawFocusPts.length > 0
        ? rawFocusPts
        : curFocus && curFocus !== "建议携原报告向医生确认"
          ? [curFocus]
          : ["报告未提供进一步检查、复查周期或就诊建议，建议携原报告向医生确认。"];
    const sources =
      Array.isArray(sec?.sources) && sec.sources.length > 0
        ? sec.sources.map((s: any) => String(s || "").trim()).filter(Boolean)
        : [defaultSource];

    return {
      issueName,
      severity: String(sec?.severity || "中度观察").trim(),
      conclusion,
      records,
      singleNarrative,
      singleBullets,
      singleNote,
      focusPoints,
      currentFocus: curFocus || stripInlineMd(focusPoints[0]),
      sources,
    };
  });

  const dateRange = String(td.date_range || repDate).trim();
  const { text: cnRange, isMulti } = formatCnDateRangeFront(dateRange);
  const dedupNote = String(
    td.dedup_note || `共核对 ${Math.max(1, fileNames.length || sfMap.size)} 份资料，同次检查报告与截图已合并处理`,
  ).trim();
  const dataGaps = String(td.data_gaps || "历史材料仅反映各报告日期的情况。").trim();
  const scopeParagraph =
    String(td.scope_paragraph || "").trim() ||
    `${isMulti ? `资料时间范围为${cnRange}` : `资料时间为${cnRange}`}，均为历史医疗资料，不能代表当前状态。${dedupNote.replace(/[。；;]+$/, "")}${dedupNote.includes("重复报告不重复计算") ? "" : "；重复报告不重复计算"}。`;

  const overallJudgments: string[] =
    Array.isArray(td.overall_judgments) && td.overall_judgments.length > 0
      ? td.overall_judgments.map((x: any) => cleanOverallJudgmentFront(String(x || ""))).filter(Boolean)
      : issueSections.map((s) =>
          s.conclusion.includes(s.issueName)
            ? `${s.conclusion.replace(/[。]+$/, "")}。`
            : `${s.issueName}：${s.conclusion.replace(/[。]+$/, "")}。`,
        );

  const overview = stripInlineMd(
    String(td.overview || (overallJudgments.length > 0 ? overallJudgments.join("；") : "已对现有报告可见记录完成核对整理。")),
  );

  let priorityOrder: string[] =
    Array.isArray(td.priority_order) && td.priority_order.length > 0
      ? td.priority_order.map((x: any) => cleanPriorityItemFront(String(x || ""))).filter(Boolean)
      : [];
  if (priorityOrder.length === 0) {
    const ranked: string[] = [];
    const unranked: string[] = [];
    for (const sec of issueSections) {
      const fJoined = sec.focusPoints.join("；");
      const hasAdv =
        Boolean(fJoined) &&
        !fJoined.includes("未提供进一步检查") &&
        !fJoined.includes("未给出明确复查") &&
        !fJoined.startsWith("报告未提供") &&
        !fJoined.startsWith("病历未提供") &&
        fJoined.replace(/[。]+$/, "") !== "建议携原报告向医生确认";
      if (hasAdv) {
        const cleanAdv = stripInlineMd(fJoined).replace(/^(?:原报告建议|需复查)\s*[：:]\s*/, "");
        ranked.push(`**${sec.issueName}｜报告依据：**${sec.conclusion || sec.issueName}｜**原文建议：**${cleanAdv}`);
      } else {
        unranked.push(sec.issueName);
      }
    }
    if (unranked.length > 0) {
      ranked.push(
        unranked.length === 1
          ? `${unranked[0]}的现有报告未给出明确复查周期或就诊优先级建议，建议携原报告向医生确认。`
          : `${unranked.join("、")}的现有报告均未给出明确复查或就诊建议，因此不依据现有材料排列优先级，建议分别携原报告向医生确认。`,
      );
    }
    priorityOrder =
      ranked.length > 0
        ? ranked
        : ["现有报告均未给出明确复查周期或就诊建议，因此不依据现有材料排列优先级，建议携原报告向医生确认。"];
  }

  let sourceGroups: MedicalSourceGroup[] = [];
  if (Array.isArray(td.source_groups) && td.source_groups.length > 0) {
    sourceGroups = td.source_groups
      .map((grp: any) => {
        const gTitle = String(grp?.group_title || grp?.title || "核对资料").replace(/[：:]+$/, "");
        const items: MedicalSourceLinkItem[] = (Array.isArray(grp?.items) ? grp.items : [])
          .map((it: any) => {
            const label = stripInlineMd(String(typeof it === "object" ? it?.label || it?.file_name : it || ""));
            const expFn = typeof it === "object" ? String(it?.file_name || "") : "";
            const matched = expFn ? sfMap.get(expFn) : undefined;
            return {
              label,
              fileName: expFn || matched?.fileName || "",
              fileId: String((typeof it === "object" && it?.file_id) || matched?.fileId || ""),
              kbDocId: String((typeof it === "object" && it?.kb_doc_id) || matched?.kbDocId || ""),
            };
          })
          .filter((x: MedicalSourceLinkItem) => Boolean(x.label));
        return { groupTitle: gTitle, items };
      })
      .filter((g: MedicalSourceGroup) => g.items.length > 0);
  }
  if (sourceGroups.length === 0 && sfMap.size > 0) {
    const grouped = new Map<string, Array<{ sortKey: string; item: MedicalSourceLinkItem }>>();
    const seenLbls = new Set<string>();
    for (const [fn, meta] of sfMap.entries()) {
      const h = humanizeSourceFileFront(fn, repDate);
      let lbl = h.label;
      if (seenLbls.has(lbl) && lbl !== fn) {
        lbl = `${lbl}（${fn.replace(/\.[^.]+$/, "")}）`;
      }
      seenLbls.add(lbl);
      const arr = grouped.get(h.groupTitle) || [];
      arr.push({
        sortKey: h.sortKey,
        item: { label: lbl, fileName: fn, fileId: meta.fileId, kbDocId: meta.kbDocId },
      });
      grouped.set(h.groupTitle, arr);
    }
    for (const [gTitle, entries] of grouped.entries()) {
      entries.sort((a, b) => a.sortKey.localeCompare(b.sortKey));
      sourceGroups.push({ groupTitle: gTitle, items: entries.map((e) => e.item) });
    }
  }

  const urgentNotice = String(td.urgent_notice || "现有报告未提供紧急就医提示").trim().replace(/[。]+$/, "");
  const baseView = {
    docTitle: String(td.doc_title || defaultDocTitle).trim(),
    personLabel: String(td.person_label || personLabel).trim(),
    headline: stripInlineMd(String(td.headline || `${personLabel}｜异常问题时间线总结`)),
    dateRange,
    scopeParagraph,
    dedupNote,
    dataGaps,
    overallJudgments,
    overview,
    issueSections,
    priorityOrder,
    urgentNotice,
    isUrgentAlert: urgentNotice !== "现有报告未提供紧急就医提示" && !urgentNotice.includes("未提供紧急"),
    sourceGroups,
  };
  return {
    ...baseView,
    copyMarkdown: renderTimelineMarkdownFront(baseView),
  };
}

function isMotherLike(name: string, relation: string): boolean {
  return name === "妈妈" || name === "母亲" || relation === "母亲";
}

function isFatherLike(name: string, relation: string): boolean {
  return name === "爸爸" || name === "父亲" || relation === "父亲";
}

function doesSingleReportMatchMember(rep: Row, member: Row, allMembers: Row[], customerName: string): boolean {
  const mId = String(member.id || "").trim();
  const rMemberId = String(rep.member_id || "").trim();
  if (mId && mId !== "__self__" && rMemberId) {
    if (mId === rMemberId) return true;
    if (allMembers.some((om) => String(om.id || "").trim() === rMemberId)) return false;
  }
  const mName = String(member.name || "").trim();
  const mRel = String(member.relation || "本人").trim();
  const mAliases: string[] = Array.isArray(member.alias_names)
    ? member.alias_names.map((x: any) => String(x || "").trim()).filter(Boolean)
    : [];
  const rName = String(rep.member_name || "").trim();
  const rExName = String(rep.examinee_name || "").trim();
  const rRel = String(rep.relation || "本人").trim();

  if (mName && (mName === rName || mName === rExName)) return true;
  if (mAliases.length > 0 && (mAliases.includes(rName) || (rExName && mAliases.includes(rExName)))) return true;
  if (
    buildPersonDesignationFront(customerName, rName, rRel, rExName) ===
    buildPersonDesignationFront(customerName, mName, mRel)
  ) {
    return true;
  }
  if (mRel === "本人" && rRel === "本人") return true;
  if (isMotherLike(mName, mRel) && isMotherLike(rName, rRel)) return true;
  if (isFatherLike(mName, mRel) && isFatherLike(rName, rRel)) return true;
  if (
    mRel !== "本人" &&
    mRel !== "父母" &&
    mRel !== "家人" &&
    mRel !== "其他" &&
    mRel === rRel &&
    allMembers.filter((om) => String(om.relation || "").trim() === mRel).length === 1
  ) {
    return true;
  }
  return false;
}

function doesReportBelongToMember(rep: Row, member: Row, allMembers: Row[], customerName: string): boolean {
  if (doesSingleReportMatchMember(rep, member, allMembers, customerName)) return true;
  const isPrimarySelf =
    String(member.relation || "本人").trim() === "本人" ||
    (!allMembers.some((om) => String(om.relation || "").trim() === "本人") && allMembers[0]?.id === member.id);
  if (isPrimarySelf) {
    const matchedOther = allMembers.some(
      (om) => om.id !== member.id && doesSingleReportMatchMember(rep, om, allMembers, customerName),
    );
    if (!matchedOther) return true;
  }
  return false;
}

function memberDocMatchTokens(member: Row, allMembers?: Row[]): string[] {
  const mName = String(member.name || "").trim();
  const mRel = String(member.relation || "").trim();
  const aliases: string[] = Array.isArray(member.alias_names)
    ? member.alias_names.map((x: any) => String(x || "").trim()).filter(Boolean)
    : [];
  const onlyOneParent =
    mRel === "父母" &&
    Array.isArray(allMembers) &&
    allMembers.filter((om) => ["父母", "母亲", "父亲"].includes(String(om.relation || "").trim())).length === 1;
  const rawTokens = [
    mName,
    ...aliases,
    mRel !== "本人" && mRel !== "父母" && mRel !== "家人" && mRel !== "其他" ? mRel : "",
    onlyOneParent ? "父母" : "",
    isMotherLike(mName, mRel) || aliases.some((a) => isMotherLike(a, mRel)) ? "妈妈" : "",
    isMotherLike(mName, mRel) || aliases.some((a) => isMotherLike(a, mRel)) ? "母亲" : "",
    isFatherLike(mName, mRel) || aliases.some((a) => isFatherLike(a, mRel)) ? "爸爸" : "",
    isFatherLike(mName, mRel) || aliases.some((a) => isFatherLike(a, mRel)) ? "父亲" : "",
    mRel === "配偶" ? "配偶" : "",
    mRel === "配偶" ? "老公" : "",
    mRel === "配偶" ? "老婆" : "",
  ];
  return Array.from(new Set(rawTokens.map((t) => t.trim().toLowerCase()).filter((t) => t.length >= 2)));
}

function doesMedicalDocBelongToMember(
  doc: Row,
  member: Row,
  allMembers: Row[],
  linkedReportFileIds?: Set<string>,
): boolean {
  const docFid = String(doc.crm_file_id || "").trim();
  if (docFid && linkedReportFileIds && linkedReportFileIds.has(docFid)) {
    return true;
  }
  const hay = [doc.title, doc.file_name, doc.path, doc.sender_label, doc.context_note, doc.text_preview]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  const isPrimarySelf =
    String(member.relation || "本人").trim() === "本人" ||
    (!allMembers.some((om) => String(om.relation || "").trim() === "本人") && allMembers[0]?.id === member.id);

  if (!isPrimarySelf) {
    const tokens = memberDocMatchTokens(member, allMembers);
    return tokens.some((tk) => hay.includes(tk));
  }
  const matchedOtherNonSelf = allMembers
    .filter((om) => om.id !== member.id && String(om.relation || "").trim() !== "本人")
    .some((om) => memberDocMatchTokens(om, allMembers).some((tk) => hay.includes(tk)));
  return !matchedOtherNonSelf;
}

interface ParsedChatMessage {
  sender: string;
  time: string;
  body: string;
  isSelf: boolean;
  voiceLabel: string;
  imageFileName: string;
  fileTitle: string;
  fileCategory: string;
  fileRelName: string;
}

function parseFollowupChatTranscript(rawContent: string): ParsedChatMessage[] {
  const lines = String(rawContent || "").replace(/\r\n/g, "\n").split("\n");
  const out: Array<{ sender: string; time: string; rawBodyLines: string[] }> = [];

  for (const rawLn of lines) {
    const ln = rawLn.trimEnd();
    const trimmed = ln.trim();
    if (!trimmed) {
      if (out.length > 0) out[out.length - 1].rawBodyLines.push("");
      continue;
    }
    if (/^#{1,4}\s*20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\s*$/.test(trimmed)) {
      continue;
    }
    // Format 1: `**sender** \`12:15:19\`  message` (`wechat-4x-decrypt`)
    const mDecrypt = /^\*\*(.+?)\*\*\s+`(\d{1,2}:\d{2}(?::\d{2})?)`\s*(.*)$/.exec(trimmed);
    if (mDecrypt) {
      out.push({
        sender: mDecrypt[1].trim(),
        time: mDecrypt[2].trim(),
        rawBodyLines: mDecrypt[3] ? [mDecrypt[3]] : [],
      });
      continue;
    }
    // Format 2: `[2026-12-18 10:05] sender: message` (`wx4-chat-reader`)
    const mBracket = /^\[(?:20\d{2}[-/]\d{1,2}[-/]\d{1,2}\s+)?(\d{1,2}:\d{2}(?::\d{2})?)\]\s*([^:：]{1,30})[：:]\s*(.*)$/.exec(
      trimmed,
    );
    if (mBracket) {
      out.push({
        sender: mBracket[2].trim(),
        time: mBracket[1].trim(),
        rawBodyLines: mBracket[3] ? [mBracket[3]] : [],
      });
      continue;
    }
    if (out.length > 0) {
      out[out.length - 1].rawBodyLines.push(ln);
    }
  }

  return out.map((item) => {
    const rawBody = item.rawBodyLines.join("\n").trim();
    const sLow = item.sender.toLowerCase();
    const isSelf = item.sender === "我" || item.sender === "本人" || sLow === "me";

    let body = rawBody;
    let voiceLabel = "";
    const mVoice = /^\[语音\s*([^\]]*)\]\s*(?:转写[：:]\s*)?([\s\S]*)$/.exec(body);
    if (mVoice) {
      voiceLabel = mVoice[1] ? `语音 ${mVoice[1].trim()}` : "语音转写";
      body = mVoice[2].trim() || "（语音消息）";
    }

    let imageFileName = "";
    const mImg = /^!\[[^\]]*\]\(((?:images|files)\/[^)]+)\)\s*$/.exec(body);
    if (mImg) {
      imageFileName = mImg[1].replace(/\\/g, "/").split("/").pop() || mImg[1];
    }

    let fileTitle = "";
    let fileCategory = "";
    let fileRelName = "";
    const mFile = /^\[(?:文件|视频)(?:·([^:\]：]+))?[：:]\s*([^\]]+)\]\(((?:files|images)\/[^)]+)\)\s*$/.exec(body);
    if (mFile) {
      fileCategory = (mFile[1] || "").trim();
      fileTitle = mFile[2].trim();
      fileRelName = mFile[3].replace(/\\/g, "/").split("/").pop() || mFile[3];
    }

    return {
      sender: item.sender,
      time: item.time,
      body,
      isSelf,
      voiceLabel,
      imageFileName,
      fileTitle,
      fileCategory,
      fileRelName,
    };
  });
}

function buildEmptyCustomerForm(): Row {
  return {
    name: "",
    wechat_remark: "",
    source: SOURCES[0],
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
  const [levelFilter, setLevelFilter] = useState(
    c.initialLevelFilter ? normalizeFollowGradeValue(c.initialLevelFilter) : "",
  );
  const [proposalFilter, setProposalFilter] = useState("");

  // Popup 360 Detail Modal target ID (empty = list view only)
  const [selectedId, setSelectedId] = useState<string>(c.initialCustomerId || "");
  const [detail, setDetail] = useState<Row | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  // Create/Edit customer modal + duplicate name warning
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

  // Duplicate name warnings returned from WorkBuddy chat sync
  const [syncDupWarnings, setSyncDupWarnings] = useState<string[]>([]);

  // Followup form, default-collapsed state & popup chat transcript modal
  const [followupsExpanded, setFollowupsExpanded] = useState(false);
  const followupFormRef = useRef<HTMLDivElement>(null);
  const [chatModalFuId, setChatModalFuId] = useState<string>("");
  const [chatViewMode, setChatViewMode] = useState<"bubbles" | "raw">("bubbles");
  const [chatSearchQuery, setChatSearchQuery] = useState<string>("");
  const [fuType, setFuType] = useState("manual");
  const [fuSummary, setFuSummary] = useState("");
  const [fuRaw, setFuRaw] = useState("");
  const [fuNextDate, setFuNextDate] = useState("");
  const [editingFu, setEditingFu] = useState<Row | null>(null);

  // Family member modal & popup medical timeline target member
  const [memberModal, setMemberModal] = useState<Row | null>(null);
  const [activeMedMemberId, setActiveMedMemberId] = useState<string>("");
  const [updatingInlineField, setUpdatingInlineField] = useState(false);

  // Medical report form (Batch upload, no manual date input) + Timeline view states
  const [medText, setMedText] = useState("");
  const [medFiles, setMedFiles] = useState<File[]>([]);
  const [medUploading, setMedUploading] = useState(false);
  const medFileInputRef = useRef<HTMLInputElement>(null);
  const [refreshMedModal, setRefreshMedModal] = useState<{
    id: string;
    appendText: string;
    reextractVision?: boolean;
    totalFiles?: number;
  } | null>(null);
  const [reanalyzingMedId, setReanalyzingMedId] = useState<string>("");
  const [medRefreshProgress, setMedRefreshProgress] = useState<{
    reportId: string;
    percent: number;
    message: string;
  } | null>(null);
  const [medRefreshError, setMedRefreshError] = useState<{
    reportId: string;
    message: string;
  } | null>(null);
  const [selectedMedDocIds, setSelectedMedDocIds] = useState<string[]>([]);
  const [medAttachDeleteConfirm, setMedAttachDeleteConfirm] = useState<{
    docs: { id: string; name: string }[];
  } | null>(null);
  const [medAttachDeleting, setMedAttachDeleting] = useState(false);

  // Policy modal (Batch upload supported + auto recognition)
  const [policyModal, setPolicyModal] = useState<Row | null>(null);
  const [policyFiles, setPolicyFiles] = useState<File[]>([]);
  const [policyUploading, setPolicyUploading] = useState(false);
  const [recognizingPolicyId, setRecognizingPolicyId] = useState("");

  // Proposal AI & Batch Upload
  const [proposalDemand, setProposalDemand] = useState("");
  const [proposalBusy, setProposalBusy] = useState(false);
  const [uploadPropTitle, setUploadPropTitle] = useState("");
  const [uploadPropFiles, setUploadPropFiles] = useState<File[]>([]);
  const [uploadPropBusy, setUploadPropBusy] = useState(false);
  const propFileInputRef = useRef<HTMLInputElement>(null);

  // KB file/image preview modal (for viewing archived followups or medical report originals)
  const [kbPreview, setKbPreview] = useState<Row | null>(null);
  const [medImgLightbox, setMedImgLightbox] = useState<{
    items: { url: string; alt: string }[];
    index: number;
  } | null>(null);
  const lightboxStageRef = useRef<HTMLDivElement | null>(null);

  // WeChat daily sync
  const [syncingFolder, setSyncingFolder] = useState(false);
  const [syncProgress, setSyncProgress] = useState<WechatDailySyncProgress | null>(null);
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
    if (proposalFilter) params.set("proposal_need", proposalFilter);
    const qs = params.toString() ? `?${params.toString()}` : "";
    api<Row[]>(`/crm/customers${qs}`)
      .then((list) => {
        const rows = Array.isArray(list) ? list : [];
        setCustomers(rows);
      })
      .catch((e) => c.notify(getError(e)))
      .finally(() => setLoading(false));
  }

  function loadDetail(id: string, opts?: { silent?: boolean }) {
    if (!id) {
      setDetail(null);
      return;
    }
    const silent = Boolean(opts?.silent);
    if (!silent) setDetailLoading(true);
    api<Row>(`/crm/customers/${encodeURIComponent(id)}`)
      .then((d) => {
        setDetail(d);
      })
      .catch((e) => {
        if (!silent) {
          setDetail(null);
          c.notify(getError(e));
        }
      })
      .finally(() => {
        if (!silent) setDetailLoading(false);
      });
  }

  useEffect(() => {
    if (c.initialCustomerId) {
      setSelectedId(c.initialCustomerId);
      c.onConsumeInitialCustomer?.();
    }
  }, [c.initialCustomerId]);

  useEffect(() => {
    if (c.initialLevelFilter) {
      setLevelFilter(normalizeFollowGradeValue(c.initialLevelFilter));
      c.onConsumeInitialLevel?.();
    }
  }, [c.initialLevelFilter]);

  useEffect(() => {
    loadList();
  }, [q, sourceFilter, typeFilter, levelFilter, proposalFilter, c.version]);

  useEffect(() => {
    api<Row>("/crm/wechat-sync/config")
      .then((cfg) => {
        setLastListSyncAt(String(cfg?.last_sync_local_at || ""));
        if (cfg?.local_kb_sync_dir) setLocalSyncDir(String(cfg.local_kb_sync_dir));
      })
      .catch(() => {});
  }, [c.version]);

  useEffect(() => {
    setFollowupsExpanded(false);
    setActiveMedMemberId("");
    setChatModalFuId("");
    setChatSearchQuery("");
  }, [selectedId]);

  useEffect(() => {
    if (selectedId) loadDetail(selectedId);
    else setDetail(null);
  }, [selectedId, c.version]);

  const customer: Row | null = detail?.customer || null;
  const followups: Row[] = detail?.followups || [];
  const reports: Row[] = detail?.medical_reports || [];
  const hasBgReanalyzingMed = reports.some((r) => Boolean(r.deep_reanalyzing));

  useEffect(() => {
    if (!selectedId || !hasBgReanalyzingMed) return;
    const timer = window.setInterval(() => {
      loadDetail(selectedId, { silent: true });
    }, 3500);
    return () => window.clearInterval(timer);
  }, [selectedId, hasBgReanalyzingMed]);
  const policies: Row[] = detail?.policies || [];
  const proposals: Row[] = detail?.proposals || [];
  const kbDocs: Row[] = detail?.kb_docs || [];
  const familyMembers: Row[] = customer?.family_members || [];
  const displayMembers: Row[] =
    familyMembers.length > 0
      ? familyMembers
      : customer
        ? [
            {
              id: "__self__",
              name: customer.name || customer.wechat_name || "本人",
              relation: "本人",
              occupation: "",
              health_notes: "",
            },
          ]
        : [];
  const activeMedMember: Row | null = activeMedMemberId
    ? displayMembers.find((m) => String(m.id || "__self__") === activeMedMemberId) || null
    : null;
  const totalPremium = policies.reduce((acc, p) => acc + Number(p.annual_premium || 0), 0);

  function openCustomerDetailModal(customerId: string) {
    setSelectedId(customerId);
  }

  function openMemberMedicalModal(member: Row) {
    setActiveMedMemberId(String(member.id || "__self__"));
    setMedFiles([]);
    setMedText("");
    setSelectedMedDocIds([]);
    if (medFileInputRef.current) medFileInputRef.current.value = "";
  }

  function toggleMedDocSelect(docId: string) {
    setSelectedMedDocIds((prev) =>
      prev.includes(docId) ? prev.filter((id) => id !== docId) : [...prev, docId],
    );
  }

  function requestDeleteMedAttachments(docs: { id: string; name: string }[]) {
    if (!docs.length || customer?.read_only) return;
    setMedAttachDeleteConfirm({ docs });
  }

  async function confirmDeleteMedAttachments() {
    if (!medAttachDeleteConfirm?.docs.length || !customer || medAttachDeleting) return;
    const ids = medAttachDeleteConfirm.docs.map((d) => d.id);
    setMedAttachDeleting(true);
    try {
      const res: any = await c.run(
        () =>
          post(`/crm/customers/${encodeURIComponent(customer.id)}/medical-attachments/delete`, {
            doc_ids: ids,
          }),
        `已删除 ${ids.length} 份检查报告附件`,
      );
      if (res) {
        setSelectedMedDocIds((prev) => prev.filter((id) => !ids.includes(id)));
        if (kbPreview && ids.includes(String(kbPreview.id))) {
          setKbPreview(null);
        }
        setMedAttachDeleteConfirm(null);
        loadList();
        loadDetail(customer.id, { silent: true });
      }
    } finally {
      setMedAttachDeleting(false);
    }
  }

  async function quickPatchCustomerField(patchPayload: Row, toastMsg: string) {
    if (!customer || customer.read_only || updatingInlineField) return;
    setUpdatingInlineField(true);
    try {
      const updated = await patch(`/crm/customers/${encodeURIComponent(customer.id)}`, patchPayload);
      setDetail((prev) =>
        prev && prev.customer
          ? {
              ...prev,
              customer: {
                ...prev.customer,
                ...(updated || patchPayload),
                read_only: prev.customer.read_only,
                is_own: prev.customer.is_own,
                owner_name: prev.customer.owner_name,
              },
            }
          : prev,
      );
      setCustomers((prev) =>
        prev.map((r) =>
          r.id === customer.id
            ? {
                ...r,
                ...(updated || patchPayload),
                read_only: r.read_only,
                is_own: r.is_own,
                owner_name: r.owner_name,
              }
            : r,
        ),
      );
      c.notify(toastMsg);
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setUpdatingInlineField(false);
    }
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
      wechat_remark: String(d.wechat_remark || "").trim(),
      source: String(d.source || "").trim(),
      allow_duplicate: forceDuplicate || Boolean(d.allow_duplicate),
    };
    try {
      if (custModal.mode === "create") {
        const created = await post("/crm/customers", payload);
        if (created?.id) {
          c.notify("已保存客户并在共享知识库「客户档案」建立专属目录");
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

  async function handlePickLocalDir() {
    try {
      const res = await pickLocalDirectoryForKbSync({
        prompt: "请选择客户本地资料文件夹（支持按客户名智能匹配到对应客户知识库）",
        initial_dir: localSyncDir,
        save_to_config: true,
      });
      if (res.fallback_browser) {
        listLocalDirInputRef.current?.click();
        return;
      }
      if (!res.cancelled && res.path) {
        setLocalSyncDir(res.path);
        setLocalBrowserFiles([]);
        c.notify(`已选定本地目录：${res.path}，点击「同步到客户知识库」即可智能匹配归档`);
      }
    } catch (e) {
      c.notify(getError(e));
    }
  }

  async function handleRunLocalSmartSync() {
    const dirVal = localSyncDir.trim();
    const bFiles = localBrowserFiles;
    if (!dirVal && bFiles.length === 0) {
      c.notify("请先选择本地文件所在位置");
      return;
    }
    setSyncingLocalKb(true);
    try {
      const res = await syncLocalCustomerFilesToKb({
        dir_path: dirVal,
        customer_id: "",
        browser_files: bFiles.length > 0 ? bFiles : null,
        dir_label: dirVal || "本地所选文件夹",
      });
      setLocalSyncResult(res);
      c.notify(res?.message || "本地文件智能同步完成");
      loadList();
      if (customer?.id) loadDetail(customer.id);
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setSyncingLocalKb(false);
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
          sync_to_kb: false,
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
    if (followups.length > 0 && followups[0].id !== editingFu.id) {
      c.notify("仅支持编辑最近一次沟通记录，其余历史记录不可编辑");
      setEditingFu(null);
      return;
    }
    await c.run(
      () =>
        patch(`/crm/followups/${encodeURIComponent(editingFu.id)}`, {
          summary: editingFu.summary,
          raw_content: editingFu.raw_content,
          next_follow_up_at: editingFu.next_follow_up_at || null,
        }),
      "已更新最近一次沟通跟进记录",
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
    loadList();
    loadDetail(customer.id);
  }

  async function submitMedicalReport(targetMember?: Row | null) {
    if (!customer || medUploading) return;
    if (!medText.trim() && medFiles.length === 0) {
      c.notify("请选择体检报告文件（支持多选批量上传）或粘贴体检异常内容");
      return;
    }
    setMedUploading(true);
    try {
      const chosenMember = targetMember || activeMedMember || displayMembers[0];
      const realMemberId =
        chosenMember?.id && String(chosenMember.id) !== "__self__" ? String(chosenMember.id) : "";
      const fd = new FormData();
      fd.append("member_id", realMemberId);
      fd.append("member_name", chosenMember?.name || customer.name || "本人");
      fd.append("relation", chosenMember?.relation || "本人");
      fd.append("report_text", medText.trim());
      for (const f of medFiles) {
        fd.append("files", f);
      }
      await c.run(
        () => api(`/crm/customers/${encodeURIComponent(customer.id)}/medical-reports`, { method: "POST", body: fd }),
        medFiles.length > 1
          ? `已批量识别 ${medFiles.length} 份体检报告原件并归并至该成员时间线总结`
          : "已上传体检报告并更新该成员异常问题时间线总结",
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

  async function runAsyncMedicalRefresh(
    reportId: string,
    payload: { append_text: string; reextract_vision: boolean },
    successMsg: string,
  ) {
    if (!customer) return;
    const custId = String(customer.id);
    setMedRefreshError((cur) => (cur?.reportId === reportId ? null : cur));
    setReanalyzingMedId(reportId);
    setMedRefreshProgress({
      reportId,
      percent: 5,
      message: "正在启动全量深度解读任务…",
    });
    try {
      const startRes: any = await post(
        `/crm/medical-reports/${encodeURIComponent(reportId)}/refresh-summary`,
        { ...payload, async_mode: true },
      );
      if (!startRes?.async || !startRes?.job_id) {
        c.notify(successMsg);
        loadList();
        loadDetail(custId, { silent: true });
        return;
      }
      const jobId = String(startRes.job_id);
      setMedRefreshProgress({
        reportId,
        percent: Number(startRes.percent || 8),
        message: String(startRes.message || "正在逐份核对并识别体检与病历原件…"),
      });

      // Poll live backend progress until done/error (zero 60s proxy timeout risk)
      let transientErrors = 0;
      for (let tick = 0; tick < 300; tick += 1) {
        await new Promise((resolve) => window.setTimeout(resolve, 1200));
        try {
          const st: any = await api(
            `/crm/medical-reports/${encodeURIComponent(reportId)}/refresh-status/${encodeURIComponent(jobId)}`,
            { retries: 0 },
          );
          transientErrors = 0;
          if (st?.status === "done") {
            setMedRefreshProgress({
              reportId,
              percent: 100,
              message: String(st.message || successMsg),
            });
            c.notify(successMsg);
            loadList();
            loadDetail(custId, { silent: true });
            return;
          }
          if (st?.status === "error") {
            const errMsg = String(st.error || st.message || "全量解读失败，请稍后重试");
            setMedRefreshError({ reportId, message: errMsg });
            c.notify(errMsg);
            return;
          }
          setMedRefreshProgress({
            reportId,
            percent: Math.max(6, Math.min(99, Number(st?.percent || 12))),
            message: String(st?.message || "正在识别并综合全部体检与病历原件…"),
          });
        } catch (pollErr: any) {
          transientErrors += 1;
          if (transientErrors >= 4) {
            throw pollErr;
          }
        }
      }
      const timeoutMsg = "全量解读耗时较长，任务仍在后台继续运行，请稍后刷新页面查看最新结果";
      setMedRefreshError({ reportId, message: timeoutMsg });
      c.notify(timeoutMsg);
    } catch (e) {
      const errMsg = getError(e) || "全量解读请求失败，请重试";
      setMedRefreshError({ reportId, message: errMsg });
      c.notify(errMsg);
    } finally {
      setReanalyzingMedId("");
      setMedRefreshProgress((cur) => (cur?.reportId === reportId ? null : cur));
    }
  }

  async function submitRefreshMedical() {
    if (!refreshMedModal || !customer || reanalyzingMedId) return;
    const targetId = String(refreshMedModal.id);
    const appendText = refreshMedModal.appendText;
    const reextractVision = Boolean(refreshMedModal.reextractVision);
    const totalFiles = Number(refreshMedModal.totalFiles || 0);
    setRefreshMedModal(null);
    const msg =
      reextractVision && !appendText.trim() && totalFiles > 0
        ? `已对全部 ${totalFiles} 份体检与病历原件完成全量识别与时间线总结更新`
        : "已更新复查记录并按标准结构刷新体检异常时间线总结";
    await runAsyncMedicalRefresh(
      targetId,
      { append_text: appendText, reextract_vision: reextractVision },
      msg,
    );
  }

  async function runFullDeepReanalysis(rep: Row, totalFiles: number) {
    if (!customer || reanalyzingMedId) return;
    // Smart full deep-read: reuses valid cached high-res OCR on already-verified files,
    // completes full multi-page PDF / un-OCR'd vision reads, and synthesizes ALL files across all years.
    await runAsyncMedicalRefresh(
      String(rep.id),
      { append_text: "", reextract_vision: false },
      `已对全部 ${Math.max(1, totalFiles)} 份体检与病历原件完成全量深度解读与时间线总结更新`,
    );
  }

  async function submitPolicy() {
    if (!policyModal || !customer || policyUploading) return;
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
    const hadFiles = policyFiles.length > 0;
    const fileCount = policyFiles.length;
    setPolicyUploading(true);
    try {
      const res: any = await api(`/crm/customers/${encodeURIComponent(customer.id)}/policies`, {
        method: "POST",
        body: fd,
      });
      const uploadedCnt = Number(res?.uploaded_count || fileCount || 1);
      const recognizedCnt = Number(res?.recognized_count || 0);
      if (hadFiles) {
        c.notify(
          recognizedCnt > 0
            ? `已上传 ${uploadedCnt} 份保单并自动识别 ${recognizedCnt} 条保单信息`
            : `已上传 ${uploadedCnt} 份保单（如信息未完整识别，可点击「重新识别」重试）`,
        );
      } else {
        c.notify("已添加家庭保单");
      }
      setPolicyModal(null);
      setPolicyFiles([]);
      loadList();
      loadDetail(customer.id);
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setPolicyUploading(false);
    }
  }

  async function recognizeExistingPolicy(pol: Row) {
    if (!customer || recognizingPolicyId) return;
    const pid = String(pol.id || "");
    if (!pid) return;
    setRecognizingPolicyId(pid);
    try {
      const res: any = await post(`/crm/policies/${encodeURIComponent(pid)}/recognize`, { force: true });
      const updatedFields: string[] = Array.isArray(res?.updated_fields) ? res.updated_fields : [];
      c.notify(
        updatedFields.length > 0
          ? `保单自动识别完成，已更新 ${updatedFields.length} 项保单信息`
          : res?.recognized
            ? "保单信息已完成核对识别"
            : "未能识别到更多保单字段，请检查原件清晰度",
      );
      loadList();
      loadDetail(customer.id, { silent: true });
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setRecognizingPolicyId("");
    }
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

  function stepLightbox(delta: number) {
    setMedImgLightbox((cur) => {
      if (!cur || cur.items.length === 0) return cur;
      const len = cur.items.length;
      const nextIdx = ((cur.index + delta) % len + len) % len;
      return { ...cur, index: nextIdx };
    });
  }

  useEffect(() => {
    if (lightboxStageRef.current) {
      lightboxStageRef.current.scrollTop = 0;
    }
  }, [medImgLightbox?.index]);

  useEffect(() => {
    if (!medImgLightbox) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setMedImgLightbox(null);
      } else if (e.key === "ArrowLeft") {
        stepLightbox(-1);
      } else if (e.key === "ArrowRight") {
        stepLightbox(1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [medImgLightbox]);

  async function openKbDocPreview(docId: string) {
    try {
      const full = await api<Row>(`/knowledge/${encodeURIComponent(docId)}`);
      const fId = String(full.crm_file_id || "").trim();
      const fName = String(full.file_name || full.title || "").trim();
      const fExt = String(full.file_ext || (fName.includes(".") ? `.${fName.split(".").pop()}` : "")).toLowerCase();
      if (fId && fExt === ".pdf") {
        window.open(`/api/crm/files/${encodeURIComponent(fId)}?inline=1`, "_blank", "noopener,noreferrer");
        return;
      }
      if (
        fId &&
        (full.media_kind === "image" ||
          [".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"].includes(fExt))
      ) {
        const allImgDocs = (kbDocs || []).filter(
          (d) =>
            Boolean(d.crm_file_id) &&
            (d.media_kind === "image" ||
              [".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"].includes(
                String(d.file_ext || "").toLowerCase(),
              )),
        );
        const targetUrl = `/api/crm/files/${encodeURIComponent(fId)}?inline=1&preview=1`;
        const items =
          allImgDocs.length > 0
            ? allImgDocs.map((im) => ({
                url: `/api/crm/files/${encodeURIComponent(im.crm_file_id)}?inline=1&preview=1`,
                alt: String(im.file_name || im.title || "图片原件"),
              }))
            : [{ url: targetUrl, alt: fName || "图片原件" }];
        const foundIdx = items.findIndex((it) => it.url === targetUrl);
        setMedImgLightbox({
          items: foundIdx >= 0 ? items : [{ url: targetUrl, alt: fName || "图片原件" }, ...items],
          index: foundIdx >= 0 ? foundIdx : 0,
        });
        return;
      }
      setKbPreview(full);
    } catch (e) {
      c.notify(getError(e));
    }
  }

  async function handleSyncWechatFolder() {
    setSyncingFolder(true);
    setSyncProgress({
      percent: 4,
      stage: "reading_folder",
      message: "正在扫描本地导出文件夹并从标签+备注匹配读取客户聊天文件…",
    });
    try {
      const res = await syncLocalWechatFolderDaily(
        {
          contact_filter: "",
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
          </div>

          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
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
              onClick={() => void handleSyncWechatFolder()}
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
            <button type="button" onClick={() => void handlePickLocalDir()} disabled={syncingLocalKb}>
              <FolderOpen size={13} /> 选择本地文件位置
            </button>
            <button
              type="button"
              className="primary"
              onClick={() => void handleRunLocalSmartSync()}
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
                title="打包下载客户档案全部客户文件夹与原文件"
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
              placeholder="搜客户名 / 备注 / 情况描述…"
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
          <select value={proposalFilter} onChange={(e) => setProposalFilter(e.target.value)} aria-label="按方案状态筛选">
            <option value="">全部方案状态</option>
            {PROPOSAL_NEEDS.map((pn) => (
              <option key={pn} value={pn}>
                {pn}
              </option>
            ))}
          </select>
        </div>

        {syncProgress && <WechatSyncProgressBar progress={syncProgress} />}

        {loading ? (
          <CartoonLoading compact text="正在加载客户列表…" />
        ) : !customers.length ? (
          <Empty
            title="暂无客户档案"
            body="可点击右上角「录入新客户」、「导入客户资料」上传 Excel 模板，或通过「微信与 WorkBuddy 同步」从标签+备注自动导入。"
          />
        ) : (
          <div className="table-scroll">
            <table className="crm-customers-table" data-testid="crm-customers-table">
              <thead>
                <tr>
                  <th>客户名（点击弹出明细）</th>
                  <th>来源 / 属性</th>
                  <th>跟进等级</th>
                  <th>方案状态</th>
                  <th>最近沟通 / 下次跟进</th>
                  <th>客户情况描述与沉淀</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {customers.map((row) => {
                  const pNeed = String(row.proposal_need || (row.has_proposal ? "已出方案" : "没聊到方案"));
                  const dStatus = String(row.deal_status || "未成交");
                  const srcLabel = normalizeSourceDisplay(row.source);
                  const cType = normalizeCustomerTypeValue(row.customer_type);
                  const fLevel = normalizeFollowGradeValue(row.follow_level);
                  const countdown = computeFollowupCountdown(row.last_contact_at, row.next_follow_up_at, dStatus);
                  const fuCount = Number(row.followup_count || 0);
                  const famCount = Number(row.family_count || 0);
                  const medCount = Number(row.medical_report_count || 0);
                  const polCount = Number(row.policy_count || 0);
                  const propCount = Number(row.proposal_count || 0);
                  return (
                    <tr key={row.id}>
                      <td style={{ minWidth: 160 }}>
                        <div className="crm-customer-name-cell">
                          <button
                            type="button"
                            className="crm-customer-name-link"
                            data-testid={`crm-customer-link-${row.id}`}
                            onClick={() => openCustomerDetailModal(row.id)}
                          >
                            {row.name || row.wechat_name}
                          </button>
                          {row.wechat_remark && (
                            <div className="crm-row-sub">备注：{row.wechat_remark}</div>
                          )}
                        </div>
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <div style={{ display: "inline-flex", flexDirection: "column", alignItems: "center", gap: 5 }}>
                          <span className={`crm-hl-pill ${sourceHighlightClass(srcLabel)}`}>{srcLabel}</span>
                          <span className={`crm-hl-pill ${customerTypeHighlightClass(cType)}`}>{cType}</span>
                        </div>
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <span className={`crm-hl-pill ${followGradeHighlightClass(fLevel)}`}>{fLevel}</span>
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <span className={`crm-hl-pill ${proposalNeedHighlightClass(pNeed)}`}>{pNeed}</span>
                      </td>
                      <td style={{ whiteSpace: "nowrap", fontSize: 12.5 }}>
                        <div className="crm-comm-dates-cell">
                          <div>最近：{row.last_contact_at || "—"}</div>
                          <div
                            style={{
                              color: row.next_follow_up_at ? "#b45309" : "#64748b",
                              fontWeight: row.next_follow_up_at ? 600 : 400,
                            }}
                          >
                            下次：{row.next_follow_up_at || "未设置"}
                          </div>
                          {countdown && (
                            <span
                              className={`crm-countdown-pill ${countdown.tone}`}
                              data-testid={`crm-countdown-${row.id}`}
                            >
                              <Clock size={11} />
                              {countdown.text}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="crm-col-summary" style={{ maxWidth: 310 }}>
                        {row.summary ? (
                          <div
                            style={{
                              fontSize: 12.5,
                              color: "#334155",
                              display: "-webkit-box",
                              WebkitLineClamp: 2,
                              WebkitBoxOrient: "vertical",
                              overflow: "hidden",
                              textAlign: "left",
                            }}
                            title={row.summary}
                          >
                            {row.summary}
                          </div>
                        ) : (
                          <span className="crm-row-sub">暂无描述</span>
                        )}
                        <div className="crm-metric-badges">
                          <span className={`crm-metric-pill tone-followup ${fuCount > 0 ? "is-active" : ""}`}>
                            跟进 {fuCount}
                          </span>
                          <span className={`crm-metric-pill tone-family ${famCount > 0 ? "is-active" : ""}`}>
                            家庭 {famCount}
                          </span>
                          <span className={`crm-metric-pill tone-medical ${medCount > 0 ? "is-active" : ""}`}>
                            体检 {medCount}
                          </span>
                          <span className={`crm-metric-pill tone-policy ${polCount > 0 ? "is-active" : ""}`}>
                            保单 {polCount}
                          </span>
                          <span className={`crm-metric-pill tone-proposal ${propCount > 0 ? "is-active" : ""}`}>
                            方案 {propCount}
                          </span>
                        </div>
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <div className="crm-row-actions">
                          <button
                            type="button"
                            className="primary"
                            onClick={() => openCustomerDetailModal(row.id)}
                          >
                            查看明细
                          </button>
                          {!row.read_only && (
                            <button
                              type="button"
                              className="primary crm-solid-danger-btn"
                              data-testid={`crm-delete-customer-btn-${row.id}`}
                              onClick={() => handleDeleteCustomer(row.id)}
                            >
                              删除
                            </button>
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

      {/* POPUP MODAL: Customer 360° Detail View (Stacked Vertical Card List) */}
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
              {/* TOP PROFILE CARD (Inline Editable Highlighted Capsules, Unified Sans-Serif Font, Single-Customer KB Zip) */}
              <Card>
                <div className="crm-profile-header">
                  <div>
                    <div className="crm-row-title">
                      <h2 style={{ margin: 0, fontSize: 20 }}>{customer.name}</h2>
                      {(() => {
                        const curSource = normalizeSourceDisplay(customer.source);
                        const curType = normalizeCustomerTypeValue(customer.customer_type);
                        const curGrade = normalizeFollowGradeValue(customer.follow_level);
                        const curPropNeed = String(
                          customer.proposal_need || (customer.has_proposal ? "已出方案" : "没聊到方案"),
                        ).trim();

                        if (customer.read_only) {
                          return (
                            <>
                              <span className={`crm-hl-pill ${sourceHighlightClass(curSource)}`}>
                                {curSource}
                              </span>
                              <span className={`crm-hl-pill ${customerTypeHighlightClass(curType)}`}>{curType}</span>
                              <span className={`crm-hl-pill ${followGradeHighlightClass(curGrade)}`}>
                                等级：{curGrade}
                              </span>
                              <span className={`crm-hl-pill ${proposalNeedHighlightClass(curPropNeed)}`}>
                                {curPropNeed}
                              </span>
                            </>
                          );
                        }

                        return (
                          <>
                            <label
                              className={`crm-hl-pill crm-hl-select-wrap ${sourceHighlightClass(curSource)}`}
                              title="点击直接修改客户来源"
                            >
                              <span className="crm-hl-select-label">{curSource}</span>
                              <ChevronDown size={11} className="crm-hl-select-caret" />
                              <select
                                className="crm-hl-native-select"
                                aria-label="修改客户来源"
                                data-testid="crm-inline-source-select"
                                value={curSource}
                                disabled={updatingInlineField}
                                onChange={(e) =>
                                  void quickPatchCustomerField({ source: e.target.value }, "已更新客户来源")
                                }
                              >
                                {curSource && !SOURCES.includes(curSource) && (
                                  <option value={curSource}>{curSource}</option>
                                )}
                                {SOURCES.map((s) => (
                                  <option key={s} value={s}>
                                    {s}
                                  </option>
                                ))}
                              </select>
                            </label>

                            <label
                              className={`crm-hl-pill crm-hl-select-wrap ${customerTypeHighlightClass(curType)}`}
                              title="点击直接修改客户属性"
                            >
                              <span className="crm-hl-select-label">{curType}</span>
                              <ChevronDown size={11} className="crm-hl-select-caret" />
                              <select
                                className="crm-hl-native-select"
                                aria-label="修改客户属性"
                                data-testid="crm-inline-type-select"
                                value={curType}
                                disabled={updatingInlineField}
                                onChange={(e) =>
                                  void quickPatchCustomerField({ customer_type: e.target.value }, "已更新客户属性")
                                }
                              >
                                {CUSTOMER_TYPES.map((t) => (
                                  <option key={t} value={t}>
                                    {t}
                                  </option>
                                ))}
                              </select>
                            </label>

                            <label
                              className={`crm-hl-pill crm-hl-select-wrap ${followGradeHighlightClass(curGrade)}`}
                              title="点击直接修改跟进等级"
                            >
                              <span className="crm-hl-select-label">等级：{curGrade}</span>
                              <ChevronDown size={11} className="crm-hl-select-caret" />
                              <select
                                className="crm-hl-native-select"
                                aria-label="修改跟进等级"
                                data-testid="crm-inline-grade-select"
                                value={curGrade}
                                disabled={updatingInlineField}
                                onChange={(e) =>
                                  void quickPatchCustomerField(
                                    { follow_level: e.target.value },
                                    `已更新跟进等级为 ${e.target.value} 级`,
                                  )
                                }
                              >
                                {FOLLOW_GRADES.map((g) => (
                                  <option key={g} value={g}>
                                    等级：{g}
                                  </option>
                                ))}
                              </select>
                            </label>

                            <label
                              className={`crm-hl-pill crm-hl-select-wrap ${proposalNeedHighlightClass(curPropNeed)}`}
                              title="点击直接修改方案状态"
                            >
                              <span className="crm-hl-select-label">{curPropNeed}</span>
                              <ChevronDown size={11} className="crm-hl-select-caret" />
                              <select
                                className="crm-hl-native-select"
                                aria-label="修改方案状态"
                                data-testid="crm-inline-proposal-select"
                                value={curPropNeed}
                                disabled={updatingInlineField}
                                onChange={(e) => {
                                  const nextProp = e.target.value;
                                  void quickPatchCustomerField(
                                    {
                                      proposal_need: nextProp,
                                      has_proposal: nextProp === "已出方案",
                                    },
                                    "已更新方案状态",
                                  );
                                }}
                              >
                                {curPropNeed && !PROPOSAL_NEEDS.includes(curPropNeed) && (
                                  <option value={curPropNeed}>{curPropNeed}</option>
                                )}
                                {PROPOSAL_NEEDS.map((pn) => (
                                  <option key={pn} value={pn}>
                                    {pn}
                                  </option>
                                ))}
                              </select>
                              <ChevronDown size={11} className="crm-hl-select-caret" />
                            </label>
                          </>
                        );
                      })()}
                      {customer.is_own === false && customer.owner_name && (
                        <span className="crm-chip neutral">所属账号：{customer.owner_name}</span>
                      )}
                    </div>
                    <p className="crm-row-sub" style={{ marginTop: 8 }}>
                      {customer.wechat_remark ? (
                        <>
                          备注：<strong>{customer.wechat_remark}</strong> ·{" "}
                        </>
                      ) : null}
                      最近沟通：<strong>{customer.last_contact_at || "未记录"}</strong> · 下次跟进：
                      <strong>{customer.next_follow_up_at || "未设置"}</strong>
                      {(() => {
                        const cd = computeFollowupCountdown(
                          customer.last_contact_at,
                          customer.next_follow_up_at,
                          customer.deal_status,
                        );
                        return cd ? (
                          <span className={`crm-countdown-pill ${cd.tone}`} style={{ marginLeft: 8 }}>
                            <Clock size={11} />
                            {cd.text}
                          </span>
                        ) : null;
                      })()}
                      {customer.phone ? ` · 手机：${customer.phone}` : ""}
                      {customer.budget ? ` · 预算：${customer.budget}` : ""}
                    </p>
                    <p className="crm-row-sub">
                      共享知识库专属目录：
                      <span className="crm-ui-path-text">{String(customer.kb_category_path || "客户档案").replace(/^7-客户档案(?=\/|$)/, "客户档案")}</span>
                      {customer.last_chat_sync_at && <> · 上次同步：{customer.last_chat_sync_at}</>}
                    </p>
                    {customer.communication_notes && (
                      <p className="crm-row-sub" style={{ marginTop: 4, color: "#0f766e" }}>
                        <strong>沟通备注：</strong>
                        {customer.communication_notes}
                      </p>
                    )}
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "flex-start" }}>
                    <a
                      className="crm-btn-link"
                      href={`/api/crm/customers/${encodeURIComponent(customer.id)}/export-kb-zip`}
                      download
                      data-testid="crm-export-single-customer-kb-zip"
                      title={`打包下载「${customer.name || customer.wechat_name}」全部客户档案与资料文件 (.zip)`}
                    >
                      <Download size={14} /> 打包下载客户信息
                    </a>
                  </div>
                </div>
              </Card>

              {/* CARD 1: 家庭成员卡片（置于客户沟通记录上面；点击不同家庭人员弹出展示该成员体检异常时间线与体检原件） */}
              {(() => {
                const medicalKbDocs = kbDocs.filter((d) => String(d.file_category || "") === "medical");
                const medicalItemDocs = medicalKbDocs.filter(
                  (d) => String(d.file_ext || "").toLowerCase() !== ".zip" && d.crm_doc_type !== "medical_report",
                );
                return (
                  <Card
                    title={`家庭成员与体检报告（家庭成员 ${displayMembers.length} 人 · 异常总结 ${reports.length} 份 · 归类原件 ${medicalItemDocs.length} 份）`}
                    subtitle="点击下方任意家庭成员卡片，即可弹窗查看该成员的体检异常问题时间线总结、已归类体检原件及补充上传体检报告"
                    action={
                      !customer.read_only ? (
                        <button
                          type="button"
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
                      {displayMembers.map((m) => {
                        const custDisplayName = customer.name || customer.wechat_name || "客户";
                        const memberReports = reports.filter((rep) =>
                          doesReportBelongToMember(rep, m, displayMembers, custDisplayName),
                        );
                        const cardRepFids = new Set<string>();
                        for (const rep of memberReports) {
                          if (Array.isArray(rep.file_ids)) {
                            rep.file_ids.forEach((fid: any) => fid && cardRepFids.add(String(fid)));
                          }
                          if (Array.isArray(rep.source_files)) {
                            rep.source_files.forEach((sf: any) => sf?.file_id && cardRepFids.add(String(sf.file_id)));
                          }
                        }
                        const memberMedDocs = medicalItemDocs.filter((doc) =>
                          doesMedicalDocBelongToMember(doc, m, displayMembers, cardRepFids),
                        );
                        const issueCount = memberReports.reduce((acc, rep) => {
                          const v = buildMedicalTimelineView(rep, custDisplayName);
                          return acc + v.issueSections.length;
                        }, 0);
                        const hasIssues = issueCount > 0 || Boolean(String(m.health_notes || "").trim());

                        return (
                          <div
                            className="crm-member-card is-clickable"
                            key={m.id || m.name}
                            role="button"
                            tabIndex={0}
                            data-testid={`crm-member-card-${m.id || "self"}`}
                            onClick={() => openMemberMedicalModal(m)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter" || e.key === " ") {
                                e.preventDefault();
                                openMemberMedicalModal(m);
                              }
                            }}
                          >
                            <div>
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
                            </div>

                            <div className="crm-member-card-footer">
                              <span className={`crm-member-med-trigger ${hasIssues ? "has-issues" : ""}`}>
                                <HeartPulse size={12} />
                                {memberReports.length > 0
                                  ? issueCount > 0
                                    ? `查看体检异常时间线（${issueCount} 项）`
                                    : "查看体检时间线总结"
                                  : memberMedDocs.length > 0
                                    ? `查看体检原件（${memberMedDocs.length} 份）`
                                    : "查看 / 上传体检报告"}
                                <ChevronRight size={13} />
                              </span>

                              {!customer.read_only && m.id && m.id !== "__self__" && (
                                <div
                                  style={{ display: "inline-flex", gap: 8 }}
                                  onClick={(e) => e.stopPropagation()}
                                  onKeyDown={(e) => e.stopPropagation()}
                                >
                                  <button type="button" className="text-button" onClick={() => setMemberModal({ ...m })}>
                                    编辑
                                  </button>
                                  <button
                                    type="button"
                                    className="text-button"
                                    onClick={async () => {
                                      await c.run(
                                        () =>
                                          del(
                                            `/crm/customers/${encodeURIComponent(customer.id)}/family-members/${encodeURIComponent(m.id)}`,
                                          ),
                                        "已移除家庭成员",
                                      );
                                      loadList();
                                      loadDetail(customer.id);
                                    }}
                                  >
                                    移除
                                  </button>
                                </div>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </Card>
                );
              })()}

              {/* CARD 2: 客户跟进与沟通纪要卡片（默认折叠；去掉知识库同步复选框；仅最近一次沟通记录 idx === 0 可编辑/追加） */}
              <Card
                title={`客户跟进与沟通纪要（${followups.length}）`}
                subtitle="微信聊天记录按日期（YYYY-MM-DD）自动分天归档于此，同时支持手工跟进与会议纪要；仅最近一次沟通记录支持编辑或追加"
                action={
                  <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                    {!customer.read_only && !followupsExpanded && (
                      <button
                        type="button"
                        className="primary"
                        data-testid="crm-expand-add-followup-btn"
                        onClick={() => {
                          setFollowupsExpanded(true);
                          requestAnimationFrame(() => {
                            followupFormRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
                          });
                        }}
                      >
                        <Plus size={13} /> 新增跟进
                      </button>
                    )}
                    <button
                      type="button"
                      data-testid="crm-toggle-followups-btn"
                      onClick={() => setFollowupsExpanded((prev) => !prev)}
                    >
                      {followupsExpanded ? (
                        <>
                          <ChevronUp size={14} /> 收起纪要
                        </>
                      ) : (
                        <>
                          <ChevronDown size={14} /> 展开纪要（{followups.length}）
                        </>
                      )}
                    </button>
                  </div>
                }
              >
                {!followupsExpanded ? (
                  <div
                    className="crm-followup-collapsed-bar"
                    role="button"
                    tabIndex={0}
                    data-testid="crm-followup-collapsed-bar"
                    onClick={() => setFollowupsExpanded(true)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setFollowupsExpanded(true);
                      }
                    }}
                  >
                    <div className="crm-followup-collapsed-preview">
                      {followups.length > 0 ? (
                        <>
                          <span className="crm-chip teal">
                            最近沟通：{followups[0].contact_date || fmt(followups[0].created_at)}
                          </span>
                          <span className="crm-followup-collapsed-text">
                            {followups[0].summary || "点击展开查看完整沟通纪要"}
                          </span>
                        </>
                      ) : (
                        <span className="crm-row-sub" style={{ margin: 0 }}>
                          暂无跟进记录，点击展开录入沟通跟进或同步本地聊天记录
                        </span>
                      )}
                    </div>
                    <span className="crm-followup-collapsed-hint">
                      展开全部 {followups.length} 条纪要 <ChevronDown size={14} />
                    </span>
                  </div>
                ) : (
                  <>
                    {followups.length ? (
                      <div className="crm-timeline">
                        {followups.map((fu, idx) => {
                          const canEditThisFollowup = !customer.read_only && idx === 0 && fu.can_edit !== false;
                          return (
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
                                  {idx === 0 && <span className="crm-chip good">最近一次</span>}
                                  {fu.source_ref && <span className="crm-row-sub">{fu.source_ref}</span>}
                                </div>
                                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                                  {fu.kb_doc_id && (
                                    <button
                                      type="button"
                                      className="text-button"
                                      onClick={() => void openKbDocPreview(fu.kb_doc_id)}
                                    >
                                      查看知识库归档
                                    </button>
                                  )}
                                  {canEditThisFollowup && (
                                    <button
                                      type="button"
                                      className="text-button"
                                      data-testid={`crm-edit-followup-${fu.id}`}
                                      onClick={() => setEditingFu({ ...fu })}
                                      title="编辑或追加最近一次沟通记录"
                                    >
                                      编辑/追加
                                    </button>
                                  )}
                                  {!customer.read_only && (
                                    <button
                                      type="button"
                                      className="text-button"
                                      onClick={async () => {
                                        await c.run(
                                          () => del(`/crm/followups/${encodeURIComponent(fu.id)}`),
                                          "已删除跟进记录",
                                        );
                                        loadList();
                                        loadDetail(customer.id);
                                      }}
                                    >
                                      删除
                                    </button>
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
                                <div style={{ marginTop: 6 }}>
                                  <button
                                    type="button"
                                    className="crm-chat-popup-trigger"
                                    data-testid={`crm-open-chat-modal-${fu.id}`}
                                    onClick={() => {
                                      setChatModalFuId(String(fu.id));
                                      setChatSearchQuery("");
                                      setChatViewMode("bubbles");
                                    }}
                                  >
                                    <MessageSquare size={13} />
                                    <span>
                                      {fu.record_type === "wechat_daily"
                                        ? `查看 ${fu.contact_date || "当日"} 完整微信聊天记录（含语音转写）`
                                        : "查看原始沟通纪要 / 聊天记录"}
                                    </span>
                                    <ChevronRight size={13} />
                                  </button>
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <Empty
                        title="暂无跟进记录"
                        body="可在客户列表点击「同步本地聊天」按天导入微信聊天记录，或在下方表单录入沟通跟进。"
                      />
                    )}

                    {!customer.read_only && (
                      <div
                        className="crm-subform"
                        ref={followupFormRef}
                        data-testid="crm-followup-form"
                        style={{ marginTop: followups.length ? 12 : 8 }}
                      >
                        <div className="crm-form-row-2">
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
                          <button type="button" className="primary" onClick={() => void submitFollowup()}>
                            <Plus size={14} /> 保存跟进 / 纪要
                          </button>
                        </div>
                      </div>
                    )}
                  </>
                )}
              </Card>

              {/* CARD 3: 家庭保单卡片 */}
              <Card
                title={`家庭保单与续保提醒（${policies.length} 单）`}
                subtitle={`在管保单 ${policies.length} 单 · 家庭年缴总保费 ¥${totalPremium.toLocaleString()} · 未来 30 天到期保单自动进入看板预警`}
                action={
                  !customer.read_only ? (
                    <button
                      type="button"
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
                  <div className="table-scroll">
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
                              <div style={{ display: "inline-flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                                {pol.file_id && (
                                  <a className="crm-btn-link small" href={`/api/crm/files/${pol.file_id}`} download>
                                    <Download size={12} /> 保单
                                  </a>
                                )}
                                {pol.file_id && !customer.read_only && (
                                  <button
                                    type="button"
                                    className="text-button"
                                    disabled={recognizingPolicyId === String(pol.id)}
                                    onClick={() => void recognizeExistingPolicy(pol)}
                                    title="自动识别保单附件中的保险公司、保额、年交保费与续保日期"
                                    data-testid={`crm-recognize-policy-${pol.id}`}
                                  >
                                    {recognizingPolicyId === String(pol.id) ? "识别中…" : "重新识别"}
                                  </button>
                                )}
                                {!customer.read_only && (
                                  <button
                                    type="button"
                                    className="text-button"
                                    onClick={async () => {
                                      await c.run(() => del(`/crm/policies/${encodeURIComponent(pol.id)}`), "已删除保单");
                                      loadList();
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
                  </div>
                ) : (
                  <Empty
                    title="暂无家庭保单记录"
                    body="记录父母、配偶及子女的已有保单，支持多选电子保单文件批量上传。"
                  />
                )}
              </Card>

              {/* CARD 4: 产品推荐方案卡片 */}
              <Card
                title={`产品智能推荐与方案（已留存 ${proposals.length} 份）`}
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
                      自动检索共享知识库 <span className="crm-ui-path-text">2-产品库</span> 与{" "}
                      <span className="crm-ui-path-text">1-老板说明书</span>，方案同步归档至{" "}
                      <span className="crm-ui-path-text">{String(customer.kb_category_path || "客户档案").replace(/^7-客户档案(?=\/|$)/, "客户档案")}</span>
                    </span>
                    <button
                      type="button"
                      className="primary"
                      onClick={() => void runProductRecommendation()}
                      disabled={proposalBusy || customer.read_only}
                    >
                      <Sparkles size={14} /> {proposalBusy ? "正在匹配产品库并生成方案…" : "AI 智能匹配产品并出方案"}
                    </button>
                  </div>
                </div>

                {!customer.read_only && (
                  <div className="crm-upload-proposal-row" style={{ marginBottom: 14 }}>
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
                    <button type="button" onClick={() => void submitUploadProposal()} disabled={uploadPropBusy}>
                      <Upload size={14} />{" "}
                      {uploadPropBusy
                        ? "上传中…"
                        : uploadPropFiles.length > 1
                          ? `批量上传 (${uploadPropFiles.length})`
                          : "上传留存"}
                    </button>
                  </div>
                )}

                <div className="crm-card-section-divider" style={{ marginTop: 4 }}>
                  <div style={{ fontWeight: 700, fontSize: 14, color: "#1e293b", marginBottom: 10 }}>
                    已留存方案（{proposals.length}）
                  </div>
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
                                  <button type="button" onClick={() => printProposal(prop)}>
                                    <Printer size={13} /> 打印 / 导出PDF
                                  </button>
                                  <button
                                    type="button"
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
                                  type="button"
                                  onClick={async () => {
                                    await c.run(
                                      () => del(`/crm/proposals/${encodeURIComponent(prop.id)}`),
                                      "已删除方案",
                                    );
                                    loadList();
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
                </div>
              </Card>
            </div>
          )}
        </Modal>
      )}

      {/* POPUP MODAL: Member-Specific Medical Checkup Timeline & Original Files (Opened by clicking a family member card) */}
      {activeMedMember && customer && (() => {
        const custDisplayName = customer.name || customer.wechat_name || "客户";
        const memberReports = reports.filter((rep) =>
          doesReportBelongToMember(rep, activeMedMember, displayMembers, custDisplayName),
        );
        const modalRepFids = new Set<string>();
        for (const rep of memberReports) {
          if (Array.isArray(rep.file_ids)) {
            rep.file_ids.forEach((fid: any) => fid && modalRepFids.add(String(fid)));
          }
          if (Array.isArray(rep.source_files)) {
            rep.source_files.forEach((sf: any) => sf?.file_id && modalRepFids.add(String(sf.file_id)));
          }
        }
        const medicalKbDocs = kbDocs.filter((d) => String(d.file_category || "") === "medical");
        const memberZipDocs = medicalKbDocs
          .filter((d) => String(d.file_ext || "").toLowerCase() === ".zip")
          .filter((d) => doesMedicalDocBelongToMember(d, activeMedMember, displayMembers, modalRepFids));
        const memberItemDocs = medicalKbDocs
          .filter((d) => String(d.file_ext || "").toLowerCase() !== ".zip" && d.crm_doc_type !== "medical_report")
          .filter((d) => doesMedicalDocBelongToMember(d, activeMedMember, displayMembers, modalRepFids));
        const memberImgDocs = memberItemDocs.filter((d) => d.media_kind === "image");
        const memberFileDocs = memberItemDocs.filter((d) => d.media_kind !== "image");
        const allMemberAttachDocs = [...memberImgDocs, ...memberFileDocs, ...memberZipDocs];
        const allMemberAttachIds = allMemberAttachDocs.map((d) => String(d.id));
        const selectedMemberAttachDocs = allMemberAttachDocs.filter((d) => selectedMedDocIds.includes(String(d.id)));
        const allAttachSelected =
          allMemberAttachIds.length > 0 && selectedMemberAttachDocs.length === allMemberAttachIds.length;

        return (
          <Modal
            title={`体检异常时间线与体检原件 — ${activeMedMember.name}（${activeMedMember.relation || "家人"}）`}
            onClose={() => {
              setActiveMedMemberId("");
              setSelectedMedDocIds([]);
            }}
            closeOnBackdrop={true}
            className="crm-customer-detail-modal crm-med-member-modal"
          >
            <div style={{ display: "grid", gap: 16 }} data-testid="crm-member-medical-modal">
              {displayMembers.length > 1 && (
                <div className="crm-med-member-filter-bar" style={{ marginBottom: 0 }}>
                  <span className="crm-row-sub" style={{ margin: 0 }}>
                    切换查看其他家庭成员体检档案：
                  </span>
                  <div className="crm-med-member-pills" role="tablist" aria-label="切换家庭成员体检弹窗">
                    {displayMembers.map((m) => {
                      const mKey = String(m.id || "__self__");
                      const isCurrent = mKey === String(activeMedMember.id || "__self__");
                      return (
                        <button
                          key={mKey}
                          type="button"
                          className={`crm-med-member-pill ${isCurrent ? "is-active" : ""}`}
                          onClick={() => openMemberMedicalModal(m)}
                        >
                          {m.name}（{m.relation || "家人"}）
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {memberReports.length > 0 ? (
                <div className="crm-med-timeline-stack" style={{ marginBottom: 0 }}>
                  {memberReports.map((rep) => {
                    const view = buildMedicalTimelineView(rep, custDisplayName, memberItemDocs);
                    const dateRangeDisp = view.dateRange.replace(/\s*~\s*/g, " 至 ");
                    const totalSrcCount = Math.max(
                      Number(rep.total_source_files_count || 0),
                      memberItemDocs.length,
                      Array.isArray(rep.source_files) ? rep.source_files.length : 0,
                    );
                    const isThisReanalyzing = Boolean(rep.deep_reanalyzing) || reanalyzingMedId === String(rep.id);
                    const needsDeep = Boolean(rep.needs_deep_reanalysis) && !isThisReanalyzing;
                    const analyzedSrcCount = needsDeep
                      ? Math.min(totalSrcCount, Number(rep.analyzed_files_count || 0))
                      : totalSrcCount;
                    return (
                      <article
                        className="crm-med-doc-sheet"
                        key={rep.id}
                        data-testid={`crm-med-timeline-card-${rep.id}`}
                      >
                        <div className="crm-med-doc-toolbar">
                          <div className="crm-med-doc-meta-left">
                            <span className="crm-med-doc-tag">
                              <FileText size={12} /> {view.personLabel}
                            </span>
                            <span>资料范围：{dateRangeDisp}</span>
                            {totalSrcCount > 0 && (
                              <span
                                className={`crm-med-coverage-pill ${
                                  isThisReanalyzing ? "is-running" : needsDeep ? "is-partial" : "is-complete"
                                }`}
                                data-testid={`crm-med-coverage-${rep.id}`}
                              >
                                {isThisReanalyzing
                                  ? `正在全量识别 ${totalSrcCount} 份原件…`
                                  : needsDeep
                                    ? rep.deep_reanalysis_reason === "llm_fallback"
                                      ? `已识别 ${totalSrcCount} 份原件（待 AI 深度归纳）`
                                      : `已关联 ${totalSrcCount} 份原件（待全量深读）`
                                    : `已全量解读 ${analyzedSrcCount}/${totalSrcCount} 份原件`}
                              </span>
                            )}
                            {Number(rep.updated_count || 1) > 1 && (
                              <span>· 已累计合并 {rep.updated_count} 次上传/复查</span>
                            )}
                          </div>

                          <div className="crm-med-doc-actions">
                            <a
                              className="crm-btn-link crm-med-export-pdf-btn"
                              href={`/api/crm/medical-reports/${encodeURIComponent(rep.id)}/export-pdf`}
                              download
                              data-testid={`crm-med-export-pdf-${rep.id}`}
                              title="导出标准排版的体检异常问题时间线总结 PDF 文件"
                            >
                              <Download size={12} /> 导出 PDF
                            </a>

                            <button
                              type="button"
                              onClick={() => {
                                void navigator.clipboard?.writeText(view.copyMarkdown);
                                c.notify(`已复制「${view.headline}」完整总结`);
                              }}
                              title="一键复制整份完整总结"
                            >
                              <Copy size={12} /> 复制全文
                            </button>

                            {!customer.read_only && (
                              <button
                                type="button"
                                onClick={() =>
                                  setRefreshMedModal({
                                    id: rep.id,
                                    appendText: "",
                                    reextractVision: totalSrcCount > 0,
                                    totalFiles: totalSrcCount,
                                  })
                                }
                                disabled={isThisReanalyzing}
                                title="追加最新复查记录并刷新体检异常时间线总结"
                              >
                                <RefreshCw size={12} className={isThisReanalyzing ? "crm-spin-icon" : undefined} />{" "}
                                {isThisReanalyzing ? "分析更新中…" : "追加复查"}
                              </button>
                            )}
                          </div>
                        </div>

                        {isThisReanalyzing && (
                          <div className="crm-med-reanalyze-banner is-running" role="status" data-testid="crm-med-reanalyze-progress">
                            <div className="crm-med-progress-wrap">
                              <div className="crm-med-progress-head">
                                <span style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
                                  <RefreshCw size={14} className="crm-spin-icon" style={{ flexShrink: 0 }} />
                                  <span>
                                    {medRefreshProgress?.reportId === String(rep.id)
                                      ? medRefreshProgress.message
                                      : `正在对全部 ${totalSrcCount || "已归档"} 份体检与病历原件执行全量核对与时间线综合解读，完成后将自动刷新…`}
                                  </span>
                                </span>
                                <strong style={{ flexShrink: 0 }}>
                                  {medRefreshProgress?.reportId === String(rep.id)
                                    ? `${medRefreshProgress.percent}%`
                                    : "处理中…"}
                                </strong>
                              </div>
                              <div className="crm-med-progress-track">
                                <div
                                  className="crm-med-progress-fill"
                                  style={{
                                    width: `${
                                      medRefreshProgress?.reportId === String(rep.id)
                                        ? Math.max(6, Math.min(100, medRefreshProgress.percent))
                                        : 28
                                    }%`,
                                  }}
                                />
                              </div>
                            </div>
                          </div>
                        )}

                        {!isThisReanalyzing && medRefreshError?.reportId === String(rep.id) && (
                          <div className="crm-med-reanalyze-banner is-error" role="alert" data-testid="crm-med-reanalyze-error">
                            <div style={{ display: "flex", alignItems: "center", gap: 8, flex: "1 1 280px" }}>
                              <AlertTriangle size={15} style={{ flexShrink: 0 }} />
                              <span>{medRefreshError.message}</span>
                            </div>
                            {!customer.read_only && (
                              <button
                                type="button"
                                className="primary"
                                onClick={() => void runFullDeepReanalysis(rep, totalSrcCount)}
                              >
                                <RefreshCw size={13} /> 重新执行全量解读
                              </button>
                            )}
                          </div>
                        )}

                        {!isThisReanalyzing && needsDeep && !customer.read_only && (
                          <div className="crm-med-reanalyze-banner is-warning" role="alert">
                            <div style={{ display: "flex", alignItems: "center", gap: 8, flex: "1 1 280px" }}>
                              <AlertTriangle size={15} style={{ flexShrink: 0 }} />
                              <span>
                                {rep.deep_reanalysis_reason === "llm_fallback" ? (
                                  <>
                                    全部 <strong>{totalSrcCount}</strong>{" "}
                                    份体检与病历原件均已完成识别，但上次 AI 深度归纳因模型繁忙或超时降级；点击右侧按钮即可直接基于已识别原件重新生成精准 AI 异常总结。
                                  </>
                                ) : (
                                  <>
                                    检测到该成员共有 <strong>{totalSrcCount}</strong>{" "}
                                    份体检与病历原件，尚有原件未完成新版全量深读与跨年份整合。
                                  </>
                                )}
                              </span>
                            </div>
                            <button
                              type="button"
                              className="primary"
                              onClick={() => void runFullDeepReanalysis(rep, totalSrcCount)}
                            >
                              <Sparkles size={13} />{" "}
                              {rep.deep_reanalysis_reason === "llm_fallback"
                                ? `重新生成 AI 精准异常总结（${totalSrcCount} 份）`
                                : `立即全量解读全部 ${totalSrcCount} 份原件`}
                            </button>
                          </div>
                        )}

                        <div className="crm-med-doc-paper">
                            <div className="crm-med-pdf-doctitle">{view.docTitle}</div>
                            <h3 className="crm-med-doc-h1">{view.headline}</h3>
                            <p className="crm-med-doc-intro">{renderInlineMdNodes(view.scopeParagraph)}</p>

                            <section className="crm-med-doc-section">
                              <h4 className="crm-med-doc-h2">总体判断</h4>
                              {view.overallJudgments.length > 0 ? (
                                <>
                                  <p className="crm-med-doc-p">资料明确记载的主要问题包括：</p>
                                  <ul className="crm-med-doc-ul">
                                    {view.overallJudgments.map((jg, jIdx) => (
                                      <li key={jIdx}>{renderInlineMdNodes(jg)}</li>
                                    ))}
                                  </ul>
                                </>
                              ) : (
                                <p className="crm-med-doc-p">{renderInlineMdNodes(view.overview)}</p>
                              )}
                            </section>

                            {view.issueSections.map((sec, sIdx) => (
                              <section className="crm-med-doc-section" key={sIdx}>
                                <h4 className="crm-med-doc-h2">{sec.issueName}</h4>
                                {sec.conclusion && (
                                  <p className="crm-med-pdf-conclusion">项目结论：{sec.conclusion}</p>
                                )}

                                {sec.records.length >= 2 ? (
                                  <div className="crm-med-doc-table-wrap">
                                    <table className="crm-med-doc-table">
                                      <thead>
                                        <tr>
                                          <th>时间</th>
                                          <th>检查及发现</th>
                                          <th>变化与解读</th>
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {sec.records.map((rec, rIdx) => (
                                          <tr key={rIdx}>
                                            <td>{rec.date}</td>
                                            <td>{renderInlineMdNodes(rec.finding)}</td>
                                            <td>{renderInlineMdNodes(rec.changeInterpretation)}</td>
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  </div>
                                ) : (
                                  <>
                                    {sec.singleNarrative && (
                                      <p className="crm-med-doc-p">{renderInlineMdNodes(sec.singleNarrative)}</p>
                                    )}
                                    {sec.singleBullets.length > 0 && (
                                      <ul className="crm-med-doc-ul">
                                        {sec.singleBullets.map((b, bIdx) => (
                                          <li key={bIdx}>{renderInlineMdNodes(b)}</li>
                                        ))}
                                      </ul>
                                    )}
                                    {sec.singleNote && (
                                      <p className="crm-med-doc-p">{renderInlineMdNodes(sec.singleNote)}</p>
                                    )}
                                  </>
                                )}

                                <h5 className="crm-med-doc-h3">目前重点</h5>
                                <ul className="crm-med-doc-ul">
                                  {sec.focusPoints.map((fp, fIdx) => (
                                    <li key={fIdx}>{renderInlineMdNodes(fp)}</li>
                                  ))}
                                </ul>
                              </section>
                            ))}

                            <section className="crm-med-doc-section">
                              <h4 className="crm-med-doc-h2">建议优先顺序</h4>
                              <ol className="crm-med-doc-ol">
                                {view.priorityOrder.map((pItem, pIdx) => (
                                  <li key={pIdx}>{renderInlineMdNodes(pItem)}</li>
                                ))}
                              </ol>
                            </section>

                            <section className="crm-med-doc-section">
                              <h4 className="crm-med-doc-h2">需要尽快就医的情况</h4>
                              <p className="crm-med-doc-p">{view.urgentNotice}。</p>
                            </section>

                            {view.sourceGroups.length > 0 && (
                              <section className="crm-med-doc-section">
                                <h4 className="crm-med-doc-h2">资料来源</h4>
                                {view.sourceGroups.map((grp, gIdx) => (
                                  <div key={gIdx}>
                                    <p className="crm-med-src-group-title">{grp.groupTitle}：</p>
                                    <ul className="crm-med-doc-ul">
                                      {grp.items.map((it, iIdx) => {
                                        const galleryDocs = memberImgDocs.filter((im) => Boolean(im.crm_file_id));
                                        const matchedGalleryIdx = galleryDocs.findIndex(
                                          (im) =>
                                            (it.kbDocId && String(im.id) === String(it.kbDocId)) ||
                                            (it.fileId && String(im.crm_file_id) === String(it.fileId)),
                                        );
                                        const isPdfSource =
                                          Boolean(it.fileId) &&
                                          String(it.fileName || it.label || "").toLowerCase().endsWith(".pdf");
                                        return (
                                          <li key={iIdx}>
                                            {matchedGalleryIdx >= 0 ? (
                                              <button
                                                type="button"
                                                className="crm-med-src-link"
                                                onClick={() =>
                                                  setMedImgLightbox({
                                                    items: galleryDocs.map((im) => ({
                                                      url: `/api/crm/files/${encodeURIComponent(im.crm_file_id)}?inline=1&preview=1`,
                                                      alt: String(im.file_name || im.title || "检查图片"),
                                                    })),
                                                    index: matchedGalleryIdx,
                                                  })
                                                }
                                                title={`点击查看原图：${it.fileName || it.label}`}
                                              >
                                                {it.label}
                                              </button>
                                            ) : isPdfSource && it.fileId ? (
                                              <a
                                                className="crm-med-src-link"
                                                href={`/api/crm/files/${encodeURIComponent(it.fileId)}?inline=1`}
                                                target="_blank"
                                                rel="noreferrer"
                                                title={`新窗口打开 PDF 原件：${it.fileName || it.label}`}
                                              >
                                                {it.label}
                                              </a>
                                            ) : it.kbDocId ? (
                                              <button
                                                type="button"
                                                className="crm-med-src-link"
                                                onClick={() => void openKbDocPreview(it.kbDocId)}
                                                title={`点击查看原件：${it.fileName || it.label}`}
                                              >
                                                {it.label}
                                              </button>
                                            ) : it.fileId ? (
                                              <a
                                                className="crm-med-src-link"
                                                href={`/api/crm/files/${encodeURIComponent(it.fileId)}?inline=1`}
                                                target="_blank"
                                                rel="noreferrer"
                                                title={`点击查看原件：${it.fileName || it.label}`}
                                              >
                                                {it.label}
                                              </a>
                                            ) : (
                                              <span>{it.label}</span>
                                            )}
                                          </li>
                                        );
                                      })}
                                    </ul>
                                  </div>
                                ))}
                              </section>
                            )}
                        </div>
                      </article>
                    );
                  })}
                </div>
              ) : (
                <Empty
                  title={`暂无「${activeMedMember.name}（${activeMedMember.relation || "家人"}）」的体检异常时间线总结`}
                  body="在下方上传该成员的体检报告图片 / PDF / 压缩包或粘贴异常结论后，系统将按问题归并、按时间从早到晚自动生成一体化时间线总结。"
                />
              )}

              {(memberItemDocs.length > 0 || memberZipDocs.length > 0) && (
                <div
                  style={{
                    border: "1px solid #fecaca",
                    borderRadius: 10,
                    background: "#fff",
                    overflow: "hidden",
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
                    <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <HeartPulse size={15} style={{ color: "#b91c1c" }} />
                        <strong style={{ fontSize: 13.5, color: "#b91c1c" }}>
                          已归类体检与病历原件（共 {memberItemDocs.length} 份
                          {memberZipDocs.length > 0 ? ` · 含 ${memberZipDocs.length} 个原始压缩包` : ""}）
                        </strong>
                      </div>
                      {!customer.read_only && allMemberAttachDocs.length > 0 && (
                        <div className="crm-med-att-batch-bar">
                          <label className="crm-med-att-select-all">
                            <input
                              type="checkbox"
                              checked={allAttachSelected}
                              data-testid="crm-med-att-select-all"
                              onChange={() => {
                                if (allAttachSelected) {
                                  setSelectedMedDocIds((prev) => prev.filter((id) => !allMemberAttachIds.includes(id)));
                                } else {
                                  setSelectedMedDocIds((prev) => Array.from(new Set([...prev, ...allMemberAttachIds])));
                                }
                              }}
                            />
                            <span>全选 ({allMemberAttachDocs.length})</span>
                          </label>
                          {selectedMemberAttachDocs.length > 0 && (
                            <button
                              type="button"
                              className="crm-med-att-batch-del-btn"
                              data-testid="crm-med-att-batch-delete-btn"
                              onClick={() =>
                                requestDeleteMedAttachments(
                                  selectedMemberAttachDocs.map((d) => ({
                                    id: String(d.id),
                                    name: String(d.file_name || d.title || d.id),
                                  })),
                                )
                              }
                            >
                              <Trash2 size={12} /> 删除所选 ({selectedMemberAttachDocs.length})
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                    {memberZipDocs.length > 0 && (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                        {memberZipDocs.map((z) => {
                          const zId = String(z.id);
                          const zSelected = selectedMedDocIds.includes(zId);
                          return (
                            <div
                              key={z.id}
                              className={`crm-med-att-zip-pill ${zSelected ? "is-selected" : ""}`}
                            >
                              {!customer.read_only && (
                                <input
                                  type="checkbox"
                                  checked={zSelected}
                                  data-testid={`crm-med-att-check-${zId}`}
                                  aria-label={`选择 ${z.file_name || z.title}`}
                                  onChange={() => toggleMedDocSelect(zId)}
                                />
                              )}
                              {z.crm_file_id ? (
                                <a
                                  className="crm-btn-link small"
                                  href={`/api/crm/files/${encodeURIComponent(z.crm_file_id)}`}
                                  download
                                >
                                  <Download size={12} /> 打包下载 {z.file_name}
                                </a>
                              ) : (
                                <span style={{ fontSize: 12 }}>{z.file_name || z.title}</span>
                              )}
                              {!customer.read_only && (
                                <button
                                  type="button"
                                  className="crm-med-att-del-icon-btn"
                                  data-testid={`crm-med-att-del-${zId}`}
                                  title="删除该压缩包附件"
                                  onClick={() =>
                                    requestDeleteMedAttachments([
                                      { id: zId, name: String(z.file_name || z.title || zId) },
                                    ])
                                  }
                                >
                                  <Trash2 size={12} />
                                </button>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  <div style={{ padding: 12, display: "grid", gap: 12 }}>
                    {memberImgDocs.length > 0 && (
                      <div
                        style={{
                          display: "grid",
                          gridTemplateColumns: "repeat(auto-fill, minmax(168px, 1fr))",
                          gap: 10,
                        }}
                      >
                        {memberImgDocs.map((img, imgIdx) => {
                          const imgId = String(img.id);
                          const isSelected = selectedMedDocIds.includes(imgId);
                          const galleryItems = memberImgDocs
                            .filter((im) => Boolean(im.crm_file_id))
                            .map((im) => ({
                              url: `/api/crm/files/${encodeURIComponent(im.crm_file_id)}?inline=1&preview=1`,
                              alt: String(im.file_name || im.title || "检查图片"),
                            }));
                          const openLightbox = () => {
                            if (galleryItems.length === 0) {
                              void openKbDocPreview(img.id);
                              return;
                            }
                            const targetUrl = `/api/crm/files/${encodeURIComponent(img.crm_file_id)}?inline=1&preview=1`;
                            const foundIdx = galleryItems.findIndex((it) => it.url === targetUrl);
                            setMedImgLightbox({
                              items: galleryItems,
                              index: foundIdx >= 0 ? foundIdx : Math.min(imgIdx, galleryItems.length - 1),
                            });
                          };
                          return (
                            <div
                              key={img.id}
                              className={`crm-med-att-img-card ${isSelected ? "is-selected" : ""}`}
                            >
                              {!customer.read_only && (
                                <label
                                  className="crm-med-att-img-check"
                                  onClick={(e) => e.stopPropagation()}
                                  title="选择此附件"
                                >
                                  <input
                                    type="checkbox"
                                    checked={isSelected}
                                    data-testid={`crm-med-att-check-${imgId}`}
                                    onChange={() => toggleMedDocSelect(imgId)}
                                  />
                                </label>
                              )}
                              {img.crm_file_id ? (
                                <button
                                  type="button"
                                  onClick={openLightbox}
                                  style={{
                                    padding: 0,
                                    border: 0,
                                    borderRadius: 0,
                                    background: "#f8fafc",
                                    height: 118,
                                    width: "100%",
                                    overflow: "hidden",
                                    cursor: "zoom-in",
                                  }}
                                  title="点击查看大图（支持左右切换上一张/下一张）"
                                >
                                  <img
                                    src={`/api/crm/files/${encodeURIComponent(img.crm_file_id)}?inline=1&thumb=1`}
                                    alt={img.file_name || img.title}
                                    loading="lazy"
                                    style={{
                                      width: "100%",
                                      height: "100%",
                                      objectFit: "cover",
                                      objectPosition: "top center",
                                      display: "block",
                                    }}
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
                                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                                  <button
                                    type="button"
                                    className="text-button"
                                    style={{ padding: 0, fontSize: 11.5 }}
                                    onClick={openLightbox}
                                  >
                                    查看大图
                                  </button>
                                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                                    {img.crm_file_id && (
                                      <a
                                        className="crm-btn-link small"
                                        href={`/api/crm/files/${encodeURIComponent(img.crm_file_id)}`}
                                        download
                                      >
                                        <Download size={11} /> 下载
                                      </a>
                                    )}
                                    {!customer.read_only && (
                                      <button
                                        type="button"
                                        className="crm-med-att-del-icon-btn"
                                        data-testid={`crm-med-att-del-${imgId}`}
                                        title="删除该检查报告图片"
                                        onClick={() =>
                                          requestDeleteMedAttachments([
                                            { id: imgId, name: String(img.file_name || img.title || imgId) },
                                          ])
                                        }
                                      >
                                        <Trash2 size={12} />
                                      </button>
                                    )}
                                  </div>
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}

                    {memberFileDocs.length > 0 && (
                      <div className="crm-kb-file-table-wrap">
                        <table className="crm-kb-file-table">
                          <thead>
                            <tr>
                              {!customer.read_only && (
                                <th className="crm-kb-col-check">
                                  <input
                                    type="checkbox"
                                    aria-label="全选文件附件"
                                    checked={
                                      memberFileDocs.length > 0 &&
                                      memberFileDocs.every((d) => selectedMedDocIds.includes(String(d.id)))
                                    }
                                    onChange={() => {
                                      const fIds = memberFileDocs.map((d) => String(d.id));
                                      const allFilesSel = fIds.every((id) => selectedMedDocIds.includes(id));
                                      if (allFilesSel) {
                                        setSelectedMedDocIds((prev) => prev.filter((id) => !fIds.includes(id)));
                                      } else {
                                        setSelectedMedDocIds((prev) => Array.from(new Set([...prev, ...fIds])));
                                      }
                                    }}
                                  />
                                </th>
                              )}
                              <th className="crm-kb-col-name">体检 / 病历文件</th>
                              <th className="crm-kb-col-time">时间</th>
                              <th className="crm-kb-col-actions">操作</th>
                            </tr>
                          </thead>
                          <tbody>
                            {memberFileDocs.map((d) => {
                              const dId = String(d.id);
                              const isSelected = selectedMedDocIds.includes(dId);
                              return (
                                <tr key={d.id} className={isSelected ? "crm-med-att-row-selected" : undefined}>
                                  {!customer.read_only && (
                                    <td className="crm-kb-col-check">
                                      <input
                                        type="checkbox"
                                        checked={isSelected}
                                        data-testid={`crm-med-att-check-${dId}`}
                                        aria-label={`选择 ${d.file_name || d.title}`}
                                        onChange={() => toggleMedDocSelect(dId)}
                                      />
                                    </td>
                                  )}
                                  <td className="crm-kb-col-name">
                                    {d.crm_file_id && String(d.file_name || d.title || "").toLowerCase().endsWith(".pdf") ? (
                                      <a
                                        href={`/api/crm/files/${encodeURIComponent(d.crm_file_id)}?inline=1`}
                                        target="_blank"
                                        rel="noreferrer"
                                        style={{ color: "#1d4ed8", fontWeight: 600, textDecoration: "none" }}
                                        title="点击在新窗口打开 PDF 原件"
                                      >
                                        {d.file_name || d.title}
                                      </a>
                                    ) : (
                                      <strong>{d.file_name || d.title}</strong>
                                    )}
                                    {d.context_note && <div className="crm-row-sub">{d.context_note}</div>}
                                  </td>
                                  <td className="crm-kb-col-time">{d.sent_at || fmt(d.updated_at)}</td>
                                  <td className="crm-kb-col-actions">
                                    <div className="crm-kb-actions-row">
                                      {d.crm_file_id && String(d.file_name || d.title || "").toLowerCase().endsWith(".pdf") ? (
                                        <a
                                          className="text-button"
                                          href={`/api/crm/files/${encodeURIComponent(d.crm_file_id)}?inline=1`}
                                          target="_blank"
                                          rel="noreferrer"
                                          style={{ textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}
                                          title="在新窗口直接打开 PDF 报告原件"
                                        >
                                          <ExternalLink size={12} /> 查看原件
                                        </a>
                                      ) : (
                                        <button
                                          type="button"
                                          className="text-button"
                                          onClick={() => void openKbDocPreview(d.id)}
                                        >
                                          查看详情
                                        </button>
                                      )}
                                      {d.crm_file_id && (
                                        <a
                                          className="crm-btn-link small"
                                          href={`/api/crm/files/${encodeURIComponent(d.crm_file_id)}`}
                                          download
                                        >
                                          <Download size={12} /> 下载原件
                                        </a>
                                      )}
                                      {!customer.read_only && (
                                        <button
                                          type="button"
                                          className="crm-med-att-del-text-btn"
                                          data-testid={`crm-med-att-del-${dId}`}
                                          title="删除该检查报告文件"
                                          onClick={() =>
                                            requestDeleteMedAttachments([
                                              { id: dId, name: String(d.file_name || d.title || dId) },
                                            ])
                                          }
                                        >
                                          <Trash2 size={12} /> 删除
                                        </button>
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
                  </div>
                </div>
              )}

              {!customer.read_only && (
                <div className="crm-subform" style={{ marginBottom: 0 }}>
                  <div style={{ fontWeight: 600, fontSize: 13, color: "#334155" }}>
                    补充上传「{activeMedMember.name}（{activeMedMember.relation || "家人"}）」体检报告（支持多选 PDF / Word / Excel / ZIP / 体检照片）
                  </div>
                  <input
                    ref={medFileInputRef}
                    type="file"
                    multiple
                    data-testid="crm-medical-batch-input"
                    accept=".pdf,.docx,.doc,.xlsx,.xls,.zip,.md,.txt,.rtf,.png,.jpg,.jpeg,.webp,.gif,.bmp"
                    onChange={(e) => setMedFiles(e.target.files ? Array.from(e.target.files) : [])}
                  />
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
                    <button
                      type="button"
                      className="primary"
                      onClick={() => void submitMedicalReport(activeMedMember)}
                      disabled={medUploading}
                    >
                      <HeartPulse size={14} />{" "}
                      {medUploading ? "正在识别并合并至该成员时间线…" : "上传并更新体检异常时间线"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          </Modal>
        );
      })()}

      {/* Modal: Create / Edit Customer ("录入新客户") — Added 客户备注, S Grade, Removed 微信私域 + 其他 */}
      {custModal && (
        <Modal
          title={custModal.mode === "create" ? "录入新客户" : "编辑客户档案"}
          onClose={() => {
            setCustModal(null);
            setCustDupConflict(null);
          }}
          className="crm-entry-modal"
        >
          <div style={{ display: "grid", gap: 12 }}>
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
                  value={normalizeSourceDisplay(custModal.data.source)}
                  onChange={(e) => setCustModal({ ...custModal, data: { ...custModal.data, source: e.target.value } })}
                >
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
                    `提示：系统中已存在完全同名客户「${liveDuplicateCustomer?.name || liveDuplicateCustomer?.wechat_name}」（来源：${liveDuplicateCustomer?.source || "未设置"}）。`}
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

            <Field label="客户备注">
              <input
                placeholder="如：微信备注名、客户身份特征或关键提示..."
                value={custModal.data.wechat_remark || ""}
                onChange={(e) =>
                  setCustModal({ ...custModal, data: { ...custModal.data, wechat_remark: e.target.value } })
                }
              />
            </Field>

            <div className="crm-entry-grid-2">
              <Field label="客户属性">
                <select
                  value={normalizeCustomerTypeValue(custModal.data.customer_type)}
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

            <Field label="客户情况描述">
              <textarea
                rows={2}
                placeholder="例如：家庭成员、健康情况、已有保障、预算与重点需求..."
                value={custModal.data.summary || ""}
                onChange={(e) => setCustModal({ ...custModal, data: { ...custModal.data, summary: e.target.value } })}
              />
            </Field>

            <Field label="沟通备注">
              <textarea
                rows={2}
                placeholder="记录需求、健康情况、方案与下一步约定..."
                value={custModal.data.communication_notes || ""}
                onChange={(e) =>
                  setCustModal({ ...custModal, data: { ...custModal.data, communication_notes: e.target.value } })
                }
              />
            </Field>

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
              请先下载系统生成的最新 <strong>CRM客户资料导入模板 (.xlsx)</strong>（与「录入新客户」字段结构完全一致，含客户备注、S~C 等级及渠道下拉选项），填写后上传即可批量建立客户档案及知识库专属目录。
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
              删除后将同步清除该客户的跟进与沟通纪要、家庭成员与体检报告、家庭保单、方案、知识库「客户档案」专属文件夹中的往来文件/图片，以及本地导出目录，且无法恢复。
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" onClick={() => setDeleteTarget(null)} disabled={deleting}>
                取消
              </button>
              <button
                type="button"
                className="primary crm-solid-danger-btn"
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


      {/* Modal: Edit Latest Followup */}
      {editingFu && (
        <Modal title="编辑 / 追加最近一次沟通记录" onClose={() => setEditingFu(null)}>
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
              <button type="button" onClick={() => setEditingFu(null)}>
                取消
              </button>
              <button type="button" className="primary" onClick={() => void submitEditFollowup()}>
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
              <button type="button" onClick={() => setMemberModal(null)}>
                取消
              </button>
              <button type="button" className="primary" onClick={() => void saveFamilyMember()}>
                保存成员
              </button>
            </div>
          </div>
        </Modal>
      )}


      {/* Modal: Confirm Delete Medical Report Attachments (二次删除确认) */}
      {medAttachDeleteConfirm && (
        <Modal
          title="确认删除检查报告附件"
          onClose={() => (medAttachDeleting ? undefined : setMedAttachDeleteConfirm(null))}
          className="crm-topmost-modal"
        >
          <div style={{ display: "grid", gap: 12 }} data-testid="crm-med-att-delete-confirm">
            <div style={{ fontSize: 14, lineHeight: 1.7 }}>
              {medAttachDeleteConfirm.docs.length === 1 ? (
                <>
                  是否确定删除检查报告附件「<strong>{medAttachDeleteConfirm.docs[0].name}</strong>」？
                </>
              ) : (
                <>
                  是否确定批量删除已选中的 <strong>{medAttachDeleteConfirm.docs.length}</strong> 份检查报告附件？
                </>
              )}
            </div>
            {medAttachDeleteConfirm.docs.length > 1 && (
              <ul className="crm-med-att-confirm-list">
                {medAttachDeleteConfirm.docs.map((item) => (
                  <li key={item.id} title={item.name}>
                    {item.name}
                  </li>
                ))}
              </ul>
            )}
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
              删除后将同步移除该客户体检原件及知识库「客户档案」中的对应附件文件，且无法恢复。如需同步更新上方的体检异常时间线总结，删除后可点击「重读原件 / 追加复查」。
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                type="button"
                onClick={() => setMedAttachDeleteConfirm(null)}
                disabled={medAttachDeleting}
              >
                取消
              </button>
              <button
                type="button"
                className="primary crm-solid-danger-btn"
                onClick={() => void confirmDeleteMedAttachments()}
                disabled={medAttachDeleting}
                data-testid="crm-med-att-delete-confirm-btn"
              >
                <Trash2 size={14} />{" "}
                {medAttachDeleting
                  ? "正在删除…"
                  : medAttachDeleteConfirm.docs.length > 1
                    ? `确定删除 (${medAttachDeleteConfirm.docs.length}份)`
                    : "确定删除"}
              </button>
            </div>
          </div>
        </Modal>
      )}


      {/* Modal: Unified Re-read Originals & Incremental Follow-up Refresh */}
      {refreshMedModal && (
        <Modal
          title="重读原件 / 追加复查"
          onClose={() => setRefreshMedModal(null)}
          className="crm-topmost-modal"
        >
          <div style={{ display: "grid", gap: 10 }}>
            <Field label="追加最新复查 / 体检变化记录（选填；留空则直接重读现有归档原件并刷新时间线总结）">
              <textarea
                rows={4}
                value={refreshMedModal.appendText}
                placeholder="例如：2026-12 复查 B 超，甲状腺结节大小无变化，TI-RADS 降为 2 级…（如仅需全量重读原件可留空）"
                onChange={(e) => setRefreshMedModal({ ...refreshMedModal, appendText: e.target.value })}
              />
            </Field>
            {(refreshMedModal.totalFiles ?? 0) > 0 && (
              <label className="crm-checkbox-label" style={{ fontSize: 12.5, color: "#334155" }}>
                <input
                  type="checkbox"
                  checked={Boolean(refreshMedModal.reextractVision)}
                  onChange={(e) => setRefreshMedModal({ ...refreshMedModal, reextractVision: e.target.checked })}
                />
                <span>
                  全量重读全部 {refreshMedModal.totalFiles} 份已归档原件（含超长拼接截图全分段视觉识别；若仅追加文字且旧原件已完整识别，可取消勾选提速）
                </span>
              </label>
            )}
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" onClick={() => setRefreshMedModal(null)}>
                取消
              </button>
              <button type="button" className="primary" onClick={() => void submitRefreshMedical()}>
                {!refreshMedModal.appendText.trim() && refreshMedModal.reextractVision && (refreshMedModal.totalFiles ?? 0) > 0
                  ? `全量重读原件 (${refreshMedModal.totalFiles}份) 并刷新`
                  : "更新复查并刷新总结"}
              </button>
            </div>
          </div>
        </Modal>
      )}


      {/* Modal: Add Family Policy (Batch file upload supported + auto recognition) */}
      {policyModal && (
        <Modal
          title="录入 / 批量上传客户家庭保单"
          onClose={() => (policyUploading ? undefined : setPolicyModal(null))}
        >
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
              <Field label="产品名称（上传保单附件后自动识别，可留空）">
                <input
                  value={policyModal.product_name || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, product_name: e.target.value })}
                />
              </Field>
              <Field label="保险公司（留空自动识别）">
                <input
                  value={policyModal.insurer || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, insurer: e.target.value })}
                />
              </Field>
            </div>
            <div className="crm-form-row-3">
              <Field label="保额（留空自动识别）">
                <input
                  value={policyModal.coverage_amount || ""}
                  placeholder="如：50万 / 400万"
                  onChange={(e) => setPolicyModal({ ...policyModal, coverage_amount: e.target.value })}
                />
              </Field>
              <Field label="年交保费（元，留空自动识别）">
                <input
                  type="number"
                  value={policyModal.annual_premium || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, annual_premium: e.target.value })}
                />
              </Field>
              <Field label="下次续保/到期日（留空自动识别）">
                <input
                  type="date"
                  value={policyModal.renewal_date || ""}
                  onChange={(e) => setPolicyModal({ ...policyModal, renewal_date: e.target.value })}
                />
              </Field>
            </div>
            <Field label="保单附件（支持多选 PDF / 图片 / Excel / Word / ZIP，上传后自动识别保单信息）">
              <input
                type="file"
                multiple
                disabled={policyUploading}
                accept=".pdf,.png,.jpg,.jpeg,.webp,.bmp,.docx,.xlsx,.xls,.csv,.zip"
                onChange={(e) => setPolicyFiles(e.target.files ? Array.from(e.target.files) : [])}
              />
            </Field>
            {policyFiles.length > 0 && (
              <div className="crm-row-sub" style={{ color: "#1d4ed8" }}>
                已选 {policyFiles.length} 份文件（上传后将自动识别保险公司、产品、保额、年交保费及续保日）：
                {policyFiles.map((f) => f.name).join("、")}
              </div>
            )}
            {policyUploading && policyFiles.length > 0 && (
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  fontSize: 12.5,
                  color: "#1d4ed8",
                  background: "#eff6ff",
                  border: "1px solid #bfdbfe",
                  borderRadius: 8,
                  padding: "8px 10px",
                }}
              >
                <RefreshCw size={14} className="crm-spin-icon" />
                <span>正在上传电子保单并自动识别保单字段，请稍候…</span>
              </div>
            )}
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" onClick={() => setPolicyModal(null)} disabled={policyUploading}>
                取消
              </button>
              <button
                type="button"
                className="primary"
                onClick={() => void submitPolicy()}
                disabled={policyUploading}
                data-testid="crm-submit-policy-btn"
              >
                {policyUploading
                  ? policyFiles.length > 0
                    ? "正在上传并识别…"
                    : "保存中…"
                  : policyFiles.length > 0
                    ? "上传并自动识别"
                    : "保存保单"}
              </button>
            </div>
          </div>
        </Modal>
      )}


      {/* POPUP MODAL: Daily WeChat Chat Transcript / Raw Follow-up Minutes (Opened on click) */}
      {chatModalFuId && customer && (() => {
        const followupsWithRaw = followups.filter((f) => Boolean(String(f.raw_content || "").trim()));
        const activeFu = followups.find((f) => String(f.id) === chatModalFuId) || null;
        if (!activeFu) return null;

        const rawText = String(activeFu.raw_content || "").trim();
        const parsedMsgs = parseFollowupChatTranscript(rawText);
        const hasStructuredChat = parsedMsgs.length > 0;
        const effectiveMode = hasStructuredChat ? chatViewMode : "raw";
        const qTrim = chatSearchQuery.trim().toLowerCase();
        const visibleMsgs = qTrim
          ? parsedMsgs.filter(
              (m) =>
                m.body.toLowerCase().includes(qTrim) ||
                m.sender.toLowerCase().includes(qTrim) ||
                m.fileTitle.toLowerCase().includes(qTrim),
            )
          : parsedMsgs;

        const findMatchedKbDoc = (targetName: string): Row | null => {
          const clean = String(targetName || "").trim().toLowerCase();
          if (!clean) return null;
          return (
            kbDocs.find((d) => {
              const fn = String(d.file_name || "").trim().toLowerCase();
              const pth = String(d.path || "").trim().toLowerCase();
              return fn === clean || pth.endsWith(`/${clean}`) || (fn && clean.endsWith(fn));
            }) || null
          );
        };

        const modalTitle =
          activeFu.record_type === "wechat_daily"
            ? `${customer.name || customer.wechat_name} — ${activeFu.contact_date || "当日"} 完整微信聊天记录（含语音转写）`
            : `${customer.name || customer.wechat_name} — ${activeFu.contact_date || fmt(activeFu.created_at)} 原始沟通纪要`;

        return (
          <Modal
            title={modalTitle}
            onClose={() => setChatModalFuId("")}
            closeOnBackdrop={true}
            className="crm-customer-detail-modal crm-chat-record-modal"
          >
            <div style={{ display: "grid", gap: 12 }} data-testid="crm-chat-transcript-modal">
              {followupsWithRaw.length > 1 && (
                <div className="crm-chat-day-pills" role="tablist" aria-label="切换日期聊天记录">
                  <span className="crm-row-sub" style={{ margin: 0 }}>
                    切换日期：
                  </span>
                  {followupsWithRaw.slice(0, 12).map((f) => {
                    const isCur = String(f.id) === String(activeFu.id);
                    return (
                      <button
                        key={f.id}
                        type="button"
                        className={`crm-med-member-pill ${isCur ? "is-active" : ""}`}
                        onClick={() => setChatModalFuId(String(f.id))}
                      >
                        {f.contact_date || fmt(f.created_at)}
                        {f.message_count ? `（${f.message_count}条）` : ""}
                      </button>
                    );
                  })}
                </div>
              )}

              <div className="crm-chat-modal-toolbar">
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", flex: "1 1 240px" }}>
                  <span className="crm-chip teal">
                    {activeFu.contact_date || fmt(activeFu.created_at)}
                    {hasStructuredChat ? ` · 共 ${parsedMsgs.length} 条消息` : ""}
                  </span>
                  {hasStructuredChat && effectiveMode === "bubbles" && (
                    <div className="crm-search-box" style={{ minWidth: 200, flex: "1 1 180px", maxWidth: 300 }}>
                      <Search size={13} />
                      <input
                        placeholder="搜索聊天内容 / 关键词…"
                        value={chatSearchQuery}
                        onChange={(e) => setChatSearchQuery(e.target.value)}
                      />
                    </div>
                  )}
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  {hasStructuredChat && (
                    <div className="crm-med-view-switch" role="group" aria-label="聊天记录展示视图">
                      <button
                        type="button"
                        className={effectiveMode === "bubbles" ? "is-active" : ""}
                        onClick={() => setChatViewMode("bubbles")}
                      >
                        对话视图
                      </button>
                      <button
                        type="button"
                        className={effectiveMode === "raw" ? "is-active" : ""}
                        onClick={() => setChatViewMode("raw")}
                      >
                        原始文本
                      </button>
                    </div>
                  )}

                  <button
                    type="button"
                    onClick={() => {
                      void navigator.clipboard?.writeText(rawText);
                      c.notify(`已复制 ${activeFu.contact_date || "该次"} 完整记录`);
                    }}
                  >
                    <Copy size={12} /> 复制全文
                  </button>
                </div>
              </div>

              {activeFu.summary && (
                <div
                  style={{
                    fontSize: 12.5,
                    background: "#f0fdfa",
                    border: "1px solid #ccfbf1",
                    borderRadius: 8,
                    padding: "8px 12px",
                    color: "#0f766e",
                  }}
                >
                  <strong>当日沟通摘要：</strong>
                  {activeFu.summary}
                </div>
              )}

              {effectiveMode === "bubbles" && hasStructuredChat ? (
                visibleMsgs.length > 0 ? (
                  <div className="crm-chat-stream" data-testid="crm-chat-bubble-stream">
                    {visibleMsgs.map((msg, mIdx) => {
                      const matchedImgDoc = msg.imageFileName ? findMatchedKbDoc(msg.imageFileName) : null;
                      const matchedFileDoc = msg.fileRelName
                        ? findMatchedKbDoc(msg.fileRelName) || findMatchedKbDoc(msg.fileTitle)
                        : null;
                      const avatarChar = msg.isSelf ? "我" : Array.from(msg.sender || "客")[0] || "客";

                      return (
                        <div className={`crm-chat-msg ${msg.isSelf ? "is-self" : "is-peer"}`} key={mIdx}>
                          <div className="crm-chat-avatar" title={msg.sender}>
                            {avatarChar}
                          </div>
                          <div className="crm-chat-content-col">
                            <div className="crm-chat-meta">
                              <strong>{msg.sender}</strong>
                              <span>{msg.time}</span>
                            </div>
                            <div className="crm-chat-bubble">
                              {msg.imageFileName ? (
                                matchedImgDoc?.crm_file_id ? (
                                  <div className="crm-chat-media-card">
                                    <button
                                      type="button"
                                      onClick={() => void openKbDocPreview(matchedImgDoc.id)}
                                      style={{ padding: 0, border: 0, background: "transparent", boxShadow: "none" }}
                                      title="点击查看大图"
                                    >
                                      <img
                                        src={`/api/crm/files/${encodeURIComponent(matchedImgDoc.crm_file_id)}?inline=1&thumb=1`}
                                        alt={msg.imageFileName}
                                        loading="lazy"
                                      />
                                    </button>
                                    <button
                                      type="button"
                                      className="text-button"
                                      style={{ padding: 0, fontSize: 11.5, alignSelf: "flex-start" }}
                                      onClick={() => void openKbDocPreview(matchedImgDoc.id)}
                                    >
                                      查看大图
                                    </button>
                                  </div>
                                ) : (
                                  <span className="crm-chat-file-pill">[图片] {msg.imageFileName}</span>
                                )
                              ) : msg.fileTitle ? (
                                <div className="crm-chat-media-card">
                                  <div className="crm-chat-file-pill">
                                    <FileText size={14} />
                                    <span>
                                      {msg.fileCategory ? `[${msg.fileCategory}] ` : ""}
                                      {msg.fileTitle}
                                    </span>
                                  </div>
                                  {matchedFileDoc && (
                                    <div style={{ display: "flex", gap: 8, fontSize: 11.5 }}>
                                      <button
                                        type="button"
                                        className="text-button"
                                        style={{ padding: 0, fontSize: 11.5 }}
                                        onClick={() => void openKbDocPreview(matchedFileDoc.id)}
                                      >
                                        查看内容
                                      </button>
                                      {matchedFileDoc.crm_file_id && (
                                        <a
                                          className="crm-med-src-link"
                                          href={`/api/crm/files/${encodeURIComponent(matchedFileDoc.crm_file_id)}`}
                                          download
                                        >
                                          下载文件
                                        </a>
                                      )}
                                    </div>
                                  )}
                                </div>
                              ) : (
                                <>
                                  {msg.voiceLabel && <span className="crm-chat-voice-badge">{msg.voiceLabel}</span>}
                                  {msg.body}
                                </>
                              )}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <Empty title="未找到匹配的聊天内容" body="请尝试更换搜索关键词，或清空搜索框查看当日全部消息。" />
                )
              ) : (
                <pre className="crm-code-pre" style={{ maxHeight: "62vh", overflowY: "auto", margin: 0 }}>
                  {rawText}
                </pre>
              )}
            </div>
          </Modal>
        );
      })()}

      {/* Frameless Pure-Image Lightbox with Prev / Next Navigation */}
      {medImgLightbox && medImgLightbox.items[medImgLightbox.index] && (
        <div
          className="crm-frameless-lightbox"
          role="dialog"
          aria-modal="true"
          data-testid="crm-med-frameless-lightbox"
          onClick={() => setMedImgLightbox(null)}
        >
          <button
            type="button"
            className="crm-lightbox-close"
            aria-label="关闭大图"
            onClick={(e) => {
              e.stopPropagation();
              setMedImgLightbox(null);
            }}
          >
            <X size={20} />
          </button>

          {medImgLightbox.items.length > 1 && (
            <button
              type="button"
              className="crm-lightbox-nav is-prev"
              aria-label="上一张"
              data-testid="crm-lightbox-prev"
              onClick={(e) => {
                e.stopPropagation();
                stepLightbox(-1);
              }}
            >
              <ChevronLeft size={28} />
            </button>
          )}

          <div
            ref={lightboxStageRef}
            className="crm-lightbox-stage"
            onClick={(e) => {
              if (e.target === e.currentTarget) setMedImgLightbox(null);
            }}
          >
            <img
              src={medImgLightbox.items[medImgLightbox.index].url}
              alt={medImgLightbox.items[medImgLightbox.index].alt}
              className="crm-lightbox-img"
              onClick={(e) => e.stopPropagation()}
            />
          </div>

          {medImgLightbox.items.length > 1 && (
            <button
              type="button"
              className="crm-lightbox-nav is-next"
              aria-label="下一张"
              data-testid="crm-lightbox-next"
              onClick={(e) => {
                e.stopPropagation();
                stepLightbox(1);
              }}
            >
              <ChevronRight size={28} />
            </button>
          )}

          {medImgLightbox.items.length > 1 && (
            <div className="crm-lightbox-counter" onClick={(e) => e.stopPropagation()}>
              {medImgLightbox.index + 1} / {medImgLightbox.items.length}
            </div>
          )}
        </div>
      )}

      {/* Modal: Preview KB Doc / Non-Image Non-PDF Files */}
      {kbPreview && (() => {
        const fileId = String(kbPreview.crm_file_id || "").trim();
        const fileName = String(kbPreview.file_name || kbPreview.title || "原文件").trim();
        const extLow = String(
          kbPreview.file_ext || (fileName.includes(".") ? `.${fileName.split(".").pop()}` : ""),
        ).toLowerCase();
        const isImgSrc = Boolean(
          fileId &&
            (kbPreview.media_kind === "image" ||
              [".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"].includes(extLow)),
        );
        const isPdfSrc = Boolean(fileId && extLow === ".pdf");
        const isVideoSrc = Boolean(fileId && [".mp4", ".mov", ".webm", ".m4v"].includes(extLow));
        const isAudioSrc = Boolean(fileId && [".mp3", ".wav", ".m4a", ".ogg", ".aac"].includes(extLow));
        const isPlainTextSrc = Boolean([".md", ".txt", ".csv", ".tsv", ".json"].includes(extLow));
        const hasBinarySource = Boolean(fileId && !isPlainTextSrc);
        const inlineUrl = fileId ? `/api/crm/files/${encodeURIComponent(fileId)}?inline=1` : "";
        const downloadUrl = fileId ? `/api/crm/files/${encodeURIComponent(fileId)}` : "";
        const modalCls = isPdfSrc
          ? "crm-topmost-modal crm-pdf-preview-modal"
          : isImgSrc
            ? "crm-topmost-modal crm-img-preview-modal"
            : "crm-topmost-modal";
        const displayKbPath = String(kbPreview.category_path || "").replace(/^7-客户档案(?=\/|$)/, "客户档案");

        return (
          <Modal
            title={kbPreview.title}
            onClose={() => setKbPreview(null)}
            className={modalCls}
          >
            <div style={{ display: "grid", gap: 12 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                <div className="crm-row-sub">
                  知识库路径：<span className="crm-ui-path-text">{displayKbPath}</span>
                  {kbPreview.file_category_label ? ` · 分类：${kbPreview.file_category_label}` : ""}
                  {kbPreview.sender_label ? ` · ${kbPreview.sender_label}` : ""}
                  {kbPreview.sent_at ? ` · ${kbPreview.sent_at}` : ""}
                </div>
                {fileId && (
                  <div style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    {(isPdfSrc || isImgSrc) && (
                      <a
                        className="crm-btn-link"
                        href={inlineUrl}
                        target="_blank"
                        rel="noreferrer"
                        style={{
                          padding: "6px 11px",
                          borderRadius: 7,
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 5,
                          fontSize: 12,
                        }}
                      >
                        <ExternalLink size={13} /> 新窗口打开原件
                      </a>
                    )}
                    <a
                      className="crm-btn-link primary"
                      href={downloadUrl}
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
                      <Download size={13} /> 下载原文件（{fileName}）
                    </a>
                  </div>
                )}
              </div>
              {isImgSrc ? (
                <div
                  className="crm-img-preview-scroll"
                  data-testid="crm-kb-image-only-preview"
                  style={{
                    background: "#f8fafc",
                    border: "1px solid #e2e8f0",
                    borderRadius: 10,
                    padding: 10,
                    textAlign: "center",
                    maxHeight: "76vh",
                    overflowY: "auto",
                  }}
                >
                  <img
                    src={`/api/crm/files/${encodeURIComponent(fileId)}?inline=1&preview=1`}
                    alt={fileName}
                    style={{
                      width: "100%",
                      maxWidth: "100%",
                      height: "auto",
                      borderRadius: 6,
                      display: "block",
                      margin: "0 auto",
                    }}
                  />
                </div>
              ) : isPdfSrc ? (
                <div className="crm-source-file-fallback" data-testid="crm-kb-pdf-newtab-preview">
                  <FileText size={36} color="#2563eb" />
                  <strong style={{ fontSize: 14.5 }}>{fileName}</strong>
                  <a
                    className="crm-btn-link primary"
                    href={inlineUrl}
                    target="_blank"
                    rel="noreferrer"
                    style={{
                      background: "#2563eb",
                      color: "#fff",
                      borderColor: "#1d4ed8",
                      padding: "8px 16px",
                      borderRadius: 8,
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                      fontSize: 13,
                      marginTop: 4,
                    }}
                  >
                    <ExternalLink size={14} /> 在新窗口打开 PDF 原件
                  </a>
                </div>
              ) : isVideoSrc ? (
                <div
                  data-testid="crm-kb-video-source-preview"
                  style={{
                    background: "#0f172a",
                    borderRadius: 10,
                    padding: 8,
                    textAlign: "center",
                  }}
                >
                  <video
                    src={inlineUrl}
                    controls
                    style={{ maxWidth: "100%", maxHeight: "70vh", borderRadius: 6 }}
                  />
                </div>
              ) : isAudioSrc ? (
                <div className="crm-source-file-fallback" data-testid="crm-kb-audio-source-preview">
                  <FileText size={32} color="#2563eb" />
                  <strong style={{ fontSize: 14 }}>{fileName}</strong>
                  <audio src={inlineUrl} controls style={{ width: "min(480px, 100%)" }} />
                </div>
              ) : hasBinarySource ? (
                <div className="crm-source-file-fallback" data-testid="crm-kb-binary-source-preview">
                  <FileText size={36} color="#2563eb" />
                  <strong style={{ fontSize: 14.5 }}>{fileName}</strong>
                  <div style={{ fontSize: 12.5, color: "#64748b" }}>
                    该文件格式（{extLow || "二进制原件"}）暂不支持浏览器内嵌渲染，请点击下方按钮直接下载打开原文件查看。
                  </div>
                  <a
                    className="crm-btn-link primary"
                    href={downloadUrl}
                    download
                    style={{
                      background: "#2563eb",
                      color: "#fff",
                      borderColor: "#1d4ed8",
                      padding: "8px 16px",
                      borderRadius: 8,
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                      fontSize: 13,
                      marginTop: 4,
                    }}
                  >
                    <Download size={14} /> 下载并打开原文件
                  </a>
                </div>
              ) : (
                <pre className="crm-code-pre">{kbPreview.text}</pre>
              )}
            </div>
          </Modal>
        );
      })()}

    </>
  );
}
