import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

export interface UploadedFileRecord {
  id: string;
  filename: string;
  stored_name: string;
  file_path: string;
  mime_type: string;
  size_bytes: number;
  uploaded_at: string;
}

const DEFAULT_UPLOAD_DIR = path.resolve(import.meta.dirname, "../../.uploads");
const registry = new Map<string, UploadedFileRecord>();

function getUploadDir(): string {
  const dir = process.env.UPLOAD_DIR?.trim() || DEFAULT_UPLOAD_DIR;
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function sanitizeFilename(raw: string): string {
  const base = path.basename(raw || "uploaded_file").replace(/[^a-zA-Z0-9._-]/g, "_");
  return base.slice(0, 120) || "uploaded_file";
}

export function saveUploadedFile(
  buffer: Buffer,
  originalName: string,
  mimeType = "application/octet-stream",
): UploadedFileRecord {
  const dir = getUploadDir();
  const safeName = sanitizeFilename(originalName);
  const id = crypto.randomBytes(4).toString("hex");
  const storedName = `${id}_${safeName}`;
  const fullPath = path.join(dir, storedName);
  fs.writeFileSync(fullPath, buffer);

  const record: UploadedFileRecord = {
    id,
    filename: safeName,
    stored_name: storedName,
    file_path: `/uploads/${storedName}`,
    mime_type: mimeType || "application/octet-stream",
    size_bytes: buffer.byteLength,
    uploaded_at: new Date().toISOString(),
  };
  registry.set(record.file_path, record);
  registry.set(storedName, record);
  return record;
}

export function listUploadedFiles(): UploadedFileRecord[] {
  const dir = getUploadDir();
  const seen = new Map<string, UploadedFileRecord>();
  for (const rec of registry.values()) {
    seen.set(rec.stored_name, rec);
  }
  try {
    for (const name of fs.readdirSync(dir)) {
      if (seen.has(name)) continue;
      const fullPath = path.join(dir, name);
      const stat = fs.statSync(fullPath);
      if (!stat.isFile()) continue;
      if (!confinedDiskPath(fullPath)) continue;
      const idx = name.indexOf("_");
      const id = idx > 0 ? name.slice(0, idx) : name;
      const filename = idx > 0 ? name.slice(idx + 1) : name;
      seen.set(name, {
        id,
        filename,
        stored_name: name,
        file_path: `/uploads/${name}`,
        mime_type: filename.endsWith(".csv")
          ? "text/csv"
          : filename.endsWith(".json")
            ? "application/json"
            : "text/plain",
        size_bytes: stat.size,
        uploaded_at: stat.mtime.toISOString(),
      });
    }
  } catch {
    // ignore read errors
  }
  return Array.from(seen.values()).sort((a, b) => Date.parse(b.uploaded_at) - Date.parse(a.uploaded_at));
}

/** Realpath confinement: the resolved file must live inside the upload dir. */
function confinedDiskPath(candidate: string): string | null {
  try {
    const dirReal = fs.realpathSync(getUploadDir());
    const real = fs.realpathSync(candidate);
    if (real === dirReal || real.startsWith(dirReal + path.sep)) return real;
  } catch {
    // Missing/unresolvable candidate: not readable.
  }
  return null;
}

function resolveUploadDiskPath(input: string): string | null {
  const cleaned = input.trim().replace(/^\/+/, "");
  const name = cleaned.startsWith("uploads/") ? cleaned.slice("uploads/".length) : cleaned;
  if (!name || name.includes("..") || name.includes("/") || name.includes("\\")) {
    return null;
  }
  const dir = getUploadDir();
  const exact = path.join(dir, name);
  if (fs.existsSync(exact) && fs.statSync(exact).isFile()) {
    return confinedDiskPath(exact);
  }
  // Fallback: match by suffix original filename if unique/latest
  const match = listUploadedFiles().find((f) => f.filename === name || f.stored_name === name);
  if (match) {
    const candidate = path.join(dir, match.stored_name);
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return confinedDiskPath(candidate);
    }
  }
  return null;
}

function summarizeCsv(text: string, maxRows: number) {
  const lines = text.split(/\r?\n/).filter((l) => l.trim().length > 0);
  if (lines.length === 0) {
    return { format: "csv", row_count: 0, columns: [], preview_rows: [] };
  }
  const headers = lines[0].split(",").map((h) => h.trim().replace(/^"|"$/g, ""));
  const dataLines = lines.slice(1);
  const previewRows = dataLines.slice(0, maxRows).map((line) => {
    const cols = line.split(",").map((c) => c.trim().replace(/^"|"$/g, ""));
    const obj: Record<string, string> = {};
    headers.forEach((h, i) => {
      obj[h || `col_${i}`] = cols[i] ?? "";
    });
    return obj;
  });

  // Basic numeric summary on first 500 rows for quick quant inspection
  const sampleLimit = Math.min(dataLines.length, 500);
  const numericStats: Record<string, { count: number; min: number; max: number; last: number }> = {};
  for (let r = 0; r < sampleLimit; r++) {
    const cols = dataLines[r].split(",").map((c) => c.trim().replace(/^"|"$/g, ""));
    headers.forEach((h, idx) => {
      const val = Number(cols[idx]);
      if (!Number.isFinite(val) || cols[idx] === "") return;
      const cur = numericStats[h];
      if (!cur) {
        numericStats[h] = { count: 1, min: val, max: val, last: val };
      } else {
        cur.count += 1;
        cur.min = Math.min(cur.min, val);
        cur.max = Math.max(cur.max, val);
        cur.last = val;
      }
    });
  }

  return {
    format: "csv",
    row_count: dataLines.length,
    columns: headers,
    numeric_summary: numericStats,
    preview_rows: previewRows,
    tail_rows: dataLines.length > maxRows ? dataLines.slice(-5) : undefined,
  };
}

export function readUploadedFile(filePathOrName: string, maxRows = 25, maxChars = 12_000) {
  const diskPath = resolveUploadDiskPath(filePathOrName);
  if (!diskPath) {
    return {
      ok: false,
      error: `Uploaded file not found: ${filePathOrName}`,
      available_files: listUploadedFiles().slice(0, 10).map((f) => f.file_path),
    };
  }
  const stat = fs.statSync(diskPath);
  const ext = path.extname(diskPath).toLowerCase();
  const binaryExts = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".xlsx", ".xls", ".zip"]);
  if (binaryExts.has(ext)) {
    return {
      ok: true,
      file_path: `/uploads/${path.basename(diskPath)}`,
      size_bytes: stat.size,
      format: ext.slice(1),
      note: `Binary ${ext} file stored (${stat.size} bytes). Text extraction is available for CSV, TSV, JSON, TXT, and Markdown files.`,
    };
  }

  const raw = fs.readFileSync(diskPath, "utf8");
  if (ext === ".csv" || ext === ".tsv") {
    const normalized = ext === ".tsv" ? raw.replace(/\t/g, ",") : raw;
    return {
      ok: true,
      file_path: `/uploads/${path.basename(diskPath)}`,
      size_bytes: stat.size,
      ...summarizeCsv(normalized, maxRows),
    };
  }

  const truncated = raw.length > maxChars;
  return {
    ok: true,
    file_path: `/uploads/${path.basename(diskPath)}`,
    size_bytes: stat.size,
    format: ext ? ext.slice(1) : "text",
    truncated,
    content: raw.slice(0, maxChars),
  };
}
