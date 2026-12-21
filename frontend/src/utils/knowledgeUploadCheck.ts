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
export const KB_MAX_BATCH_FILES = 10;

export const KB_DOC_EXTENSIONS = new Set([".md", ".txt", ".csv", ".json", ".pdf", ".docx"]);
export const KB_IMAGE_EXTENSIONS = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"]);
export const KB_ALLOWED_EXTENSIONS = new Set([...KB_DOC_EXTENSIONS, ...KB_IMAGE_EXTENSIONS]);
export const KB_INPUT_ACCEPT = ".md,.txt,.pdf,.docx,.csv,.json,.png,.jpg,.jpeg,.webp,.gif,.bmp,.zip";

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
  if (ext === ".json") {
    try {
      JSON.parse(text.replace(/^\uFEFF/, ""));
    } catch {
      return `${path}：JSON 格式无效`;
    }
  }
  return null;
}

async function inflateRaw(compressed: Uint8Array, expectedLimit: number): Promise<Uint8Array> {
  if (typeof DecompressionStream === "undefined") {
    throw new Error("NO_DECOMPRESSION_STREAM");
  }
  const ds = new DecompressionStream("deflate-raw");
  const writer = ds.writable.getWriter();
  const copy = new Uint8Array(compressed.byteLength);
  copy.set(compressed);
  const writePromise = writer.write(copy).then(() => writer.close());
  const reader = ds.readable.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value) {
        total += value.byteLength;
        if (total > expectedLimit) {
          await reader.cancel().catch(() => {});
          throw new Error("SIZE_EXCEEDED");
        }
        chunks.push(value);
      }
    }
    await writePromise;
  } finally {
    reader.releaseLock();
  }
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

function findEocdOffset(data: Uint8Array): number {
  const minPos = Math.max(0, data.length - 65557);
  for (let i = data.length - 22; i >= minPos; i--) {
    if (
      data[i] === 0x50 &&
      data[i + 1] === 0x4b &&
      data[i + 2] === 0x05 &&
      data[i + 3] === 0x06
    ) {
      return i;
    }
  }
  return -1;
}

async function inspectZipArchive(
  zipName: string,
  zipFile: File,
  currentTotalCount: number,
): Promise<{ count: number; violations: string[] }> {
  const violations: string[] = [];
  const buf = await zipFile.arrayBuffer();
  const data = new Uint8Array(buf);
  const view = new DataView(buf);
  const eocdOffset = findEocdOffset(data);
  if (eocdOffset < 0) {
    return { count: 0, violations: [`${zipName}：ZIP 压缩包无效或已损坏`] };
  }

  const totalEntries = view.getUint16(eocdOffset + 10, true);
  const cdSize = view.getUint32(eocdOffset + 12, true);
  const cdOffset = view.getUint32(eocdOffset + 16, true);
  if (cdOffset + cdSize > data.length) {
    return { count: 0, violations: [`${zipName}：ZIP 压缩包目录结构异常`] };
  }

  const utf8Decoder = new TextDecoder("utf-8", { fatal: false });
  let pos = cdOffset;
  let validMemberCount = 0;

  for (let i = 0; i < totalEntries; i++) {
    if (pos + 46 > data.length || view.getUint32(pos, true) !== 0x02014b50) {
      violations.push(`${zipName}：ZIP 文件目录项损坏`);
      break;
    }
    const generalFlags = view.getUint16(pos + 8, true);
    const method = view.getUint16(pos + 10, true);
    const compressedSize = view.getUint32(pos + 20, true);
    const uncompressedSize = view.getUint32(pos + 24, true);
    const nameLen = view.getUint16(pos + 28, true);
    const extraLen = view.getUint16(pos + 30, true);
    const commentLen = view.getUint16(pos + 32, true);
    const externalAttr = view.getUint32(pos + 38, true);
    const localHeaderOffset = view.getUint32(pos + 42, true);

    const nameBytes = data.subarray(pos + 46, pos + 46 + nameLen);
    const entryPath = utf8Decoder.decode(nameBytes);
    pos += 46 + nameLen + extraLen + commentLen;

    if (entryPath.endsWith("/")) continue;
    if (isUnsafePath(entryPath)) {
      violations.push(`${zipName} -> ${entryPath}：包含非法路径穿越`);
      continue;
    }
    if (isOsMetadata(entryPath)) continue;

    validMemberCount += 1;
    // Unix symlink mode check (0o120000)
    if (((externalAttr >>> 16) & 0o170000) === 0o120000) {
      violations.push(`${entryPath}：禁止包含符号链接`);
      continue;
    }
    if ((generalFlags & 0x01) !== 0) {
      violations.push(`${entryPath}：不支持加密 ZIP 压缩包`);
      continue;
    }
    const ext = extOf(entryPath);
    if (!KB_ALLOWED_EXTENSIONS.has(ext)) {
      violations.push(`${entryPath}：不支持的文件格式（禁止导入非规范文件）`);
      continue;
    }
    if (uncompressedSize === 0) {
      violations.push(`${entryPath}：文件内容为空`);
      continue;
    }
    if (uncompressedSize > KB_MAX_FILE_BYTES) {
      violations.push(`${entryPath}：解压后超过单文件 50MB 上限`);
      continue;
    }
    if (currentTotalCount + validMemberCount > KB_MAX_BATCH_FILES) {
      violations.push(`压缩包解压后总文件数超过单批 ${KB_MAX_BATCH_FILES} 个上限`);
      break;
    }

    // Decompress entry and validate file bytes before uploading into system
    if (localHeaderOffset + 30 > data.length || view.getUint32(localHeaderOffset, true) !== 0x04034b50) {
      violations.push(`${entryPath}：压缩包内容头损坏`);
      continue;
    }
    const lNameLen = view.getUint16(localHeaderOffset + 26, true);
    const lExtraLen = view.getUint16(localHeaderOffset + 28, true);
    const dataStart = localHeaderOffset + 30 + lNameLen + lExtraLen;
    const dataEnd = dataStart + compressedSize;
    if (dataEnd > data.length) {
      violations.push(`${entryPath}：压缩数据不完整`);
      continue;
    }
    const compressedSlice = data.subarray(dataStart, dataEnd);
    let extracted: Uint8Array | null = null;
    if (method === 0) {
      extracted = compressedSlice;
    } else if (method === 8) {
      try {
        extracted = await inflateRaw(compressedSlice, KB_MAX_FILE_BYTES);
      } catch (err) {
        const msg = err instanceof Error ? err.message : "";
        if (msg === "SIZE_EXCEEDED") {
          violations.push(`${entryPath}：解压后超过单文件 50MB 上限`);
          continue;
        }
        if (msg !== "NO_DECOMPRESSION_STREAM") {
          violations.push(`${entryPath}：ZIP 解压失败，文件可能已损坏`);
          continue;
        }
      }
    } else {
      violations.push(`${entryPath}：不支持的 ZIP 压缩方式`);
      continue;
    }
    if (extracted) {
      const contentErr = validateFileBytes(entryPath, ext, extracted);
      if (contentErr) violations.push(contentErr);
    }
  }

  if (validMemberCount === 0 && violations.length === 0) {
    violations.push(`${zipName}：ZIP 压缩包内没有可导入的文件`);
  }
  return { count: validMemberCount, violations };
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
    if (ext === ".zip") {
      const zipRes = await inspectZipArchive(relPath, file, totalValidFiles);
      totalValidFiles += zipRes.count;
      violations.push(...zipRes.violations);
      continue;
    }

    if (!KB_ALLOWED_EXTENSIONS.has(ext)) {
      violations.push(`${relPath}：不支持的文件格式（仅支持 MD/TXT/PDF/DOCX/CSV/JSON 及 PNG/JPG/JPEG/WebP/GIF/BMP 图片）`);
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
