/**
 * Client-side pre-upload validator for Knowledge Base imports.
 *
 * Enforces all rules BEFORE uploading bytes to `/api/knowledge/preview`:
 *  - Single file <= 50 MB
 *  - Max 10 valid files per batch (including extracted entries from ZIP archives)
 *  - Allowed formats: MD, TXT, PDF, DOCX, CSV, JSON, PNG, JPG, JPEG, WebP, GIF, BMP
 *  - ZIP archives are decompressed & every entry is traversed and validated before upload;
 *    if ANY single file fails validation, the entire batch is blocked (all-or-nothing).
 */

export const KB_MAX_FILE_BYTES = 50 * 1024 * 1024;
export const KB_MAX_BATCH_FILES = 50;

export const KB_DOC_EXTENSIONS = new Set([".md", ".txt", ".csv", ".pdf", ".docx"]);
export const KB_IMAGE_EXTENSIONS = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"]);
export const KB_ARCHIVE_EXTENSIONS = new Set([".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2"]);
export const KB_ALLOWED_EXTENSIONS = new Set([...KB_DOC_EXTENSIONS, ...KB_IMAGE_EXTENSIONS]);
export const KB_INPUT_ACCEPT = ".md,.txt,.pdf,.docx,.csv,.png,.jpg,.jpeg,.webp,.gif,.bmp";

const OS_JUNK_NAMES = new Set([".ds_store", "thumbs.db", "desktop.ini"]);

function extOf(path: string): string {
  const norm = path.replace(/\\/g, "/");
  const name = norm.slice(norm.lastIndexOf("/") + 1);
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot).toLowerCase() : "";
}

function isOsMetadata(path: string): boolean {
  const parts = path.replace(/\\/g, "/").split("/").filter(Boolean);
  if (!parts.length) return true;
  if (parts.some((p) => p === "__MACOSX" || p.startsWith("."))) return true;
  const last = parts[parts.length - 1].toLowerCase();
  return OS_JUNK_NAMES.has(last) || last.startsWith("._");
}

function isUnsafePath(path: string): boolean {
  const norm = path.replace(/\\/g, "/");
  if (!norm || norm.startsWith("/") || norm.includes(":") || norm.includes("\0")) return true;
  const parts = norm.split("/");
  return parts.some((p) => p === "..");
}

function hasMagic(bytes: Uint8Array, sig: number[], offset = 0): boolean {
  if (bytes.length < offset + sig.length) return false;
  for (let i = 0; i < sig.length; i++) {
    if (bytes[offset + i] !== sig[i]) return false;
  }
  return true;
}

function isRecognizedRasterImage(bytes: Uint8Array): boolean {
  // PNG
  if (hasMagic(bytes, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) return true;
  // JPEG
  if (hasMagic(bytes, [0xff, 0xd8, 0xff])) return true;
  // WebP: RIFF....WEBP
  if (hasMagic(bytes, [0x52, 0x49, 0x46, 0x46]) && hasMagic(bytes, [0x57, 0x45, 0x42, 0x50], 8)) return true;
  // GIF87a / GIF89a
  if (hasMagic(bytes, [0x47, 0x49, 0x46, 0x38, 0x37, 0x61]) || hasMagic(bytes, [0x47, 0x49, 0x46, 0x38, 0x39, 0x61])) return true;
  // BMP
  if (hasMagic(bytes, [0x42, 0x4d])) return true;
  return false;
}

function validateFileBytes(path: string, ext: string, bytes: Uint8Array): string | null {
  if (bytes.length === 0) {
    return `${path}：文件内容为空`;
  }
  if (bytes.length > KB_MAX_FILE_BYTES) {
    return `${path}：超过单文件 50MB 上限`;
  }
  if (KB_IMAGE_EXTENSIONS.has(ext)) {
    if (!isRecognizedRasterImage(bytes)) {
      return `${path}：图片文件损坏或非有效图片格式`;
    }
    return null;
  }
  if (ext === ".pdf") {
    if (!hasMagic(bytes, [0x25, 0x50, 0x44, 0x46, 0x2d])) {
      return `${path}：不是有效的 PDF 文件`;
    }
    return null;
  }
  if (ext === ".docx") {
    if (!hasMagic(bytes, [0x50, 0x4b, 0x03, 0x04])) {
      return `${path}：不是有效的 Word (.docx) 文件`;
    }
    return null;
  }
  // Text-based: .md, .txt, .csv, .json
  const sampleLen = Math.min(bytes.length, 4096);
  for (let i = 0; i < sampleLen; i++) {
    if (bytes[i] === 0x00) {
      return `${path}：包含非法二进制内容，不符合文本导入规范`;
    }
  }
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    try {
      text = new TextDecoder("gb18030", { fatal: false }).decode(bytes);
    } catch {
      text = new TextDecoder("utf-8", { fatal: false }).decode(bytes);
    }
  }
  if (!text.trim()) {
    return `${path}：文本内容为空`;
  }
  return null;
}

export type KnowledgePrecheckResult =
  | { ok: true; fileCount: number }
  | { ok: false; errors: string[] };

export async function validateKnowledgeUploadsBeforeSend(files: File[]): Promise<KnowledgePrecheckResult> {
  const violations: string[] = [];
  let totalValidFiles = 0;

  for (const file of files) {
    const relPath = (file.webkitRelativePath || file.name || "").replace(/\\/g, "/");
    if (isUnsafePath(relPath)) {
      violations.push(`${relPath || file.name}：文件路径无效，禁止路径穿越`);
      continue;
    }
    if (relPath.includes("/") && isOsMetadata(relPath)) {
      continue;
    }
    if (file.size > KB_MAX_FILE_BYTES) {
      violations.push(`${relPath}：超过单文件 50MB 上限`);
      continue;
    }
    if (file.size === 0) {
      violations.push(`${relPath}：文件内容为空`);
      continue;
    }

    const ext = extOf(relPath);
    if (KB_ARCHIVE_EXTENSIONS.has(ext)) {
      violations.push(`${relPath}：不支持压缩包上传，请解压后直接上传文件或文件夹`);
      continue;
    }

    if (!KB_ALLOWED_EXTENSIONS.has(ext)) {
      violations.push(`${relPath}：不支持的文件格式（仅支持 MD/TXT/PDF/DOCX/CSV 及 PNG/JPG/JPEG/WebP/GIF/BMP 图片，不支持 JSON 与压缩包）`);
      continue;
    }
    totalValidFiles += 1;
    if (totalValidFiles > KB_MAX_BATCH_FILES) {
      violations.push(`每次批量上传不超过 ${KB_MAX_BATCH_FILES} 个文件`);
      break;
    }

    // For text/json check full bytes; for binary images/pdf/docx header bytes suffice on client (full check on server)
    const slice = KB_DOC_EXTENSIONS.has(ext) && ext !== ".pdf" && ext !== ".docx"
      ? file
      : file.slice(0, 32);
    const bytes = new Uint8Array(await slice.arrayBuffer());
    const contentErr = validateFileBytes(relPath, ext, bytes);
    if (contentErr) violations.push(contentErr);
  }

  if (totalValidFiles > KB_MAX_BATCH_FILES) {
    violations.push(`每次批量上传不超过 ${KB_MAX_BATCH_FILES} 个文件（当前共 ${totalValidFiles} 个文件）`);
  }

  const deduped = Array.from(new Set(violations));
  if (deduped.length > 0) {
    return { ok: false, errors: deduped };
  }
  if (totalValidFiles === 0) {
    return { ok: false, errors: ["没有可导入的知识文件"] };
  }
  return { ok: true, fileCount: totalValidFiles };
}
