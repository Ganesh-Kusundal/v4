import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, test } from "node:test";
import { readUploadedFile, saveUploadedFile } from "../services/uploadStore.ts";

// Spec 0007 P4: upload reads stay confined to the upload directory,
// including through symlinks planted inside it.

const tempDirs: string[] = [];

afterEach(() => {
  delete process.env.UPLOAD_DIR;
  for (const dir of tempDirs.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
});

test("a symlink inside the upload dir cannot escape it", () => {
  const uploadDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-in-"));
  const outsideDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-out-"));
  tempDirs.push(uploadDir, outsideDir);
  process.env.UPLOAD_DIR = uploadDir;

  const secretPath = path.join(outsideDir, "secret.txt");
  fs.writeFileSync(secretPath, "SECRET-OUTSIDE", "utf-8");
  fs.symlinkSync(secretPath, path.join(uploadDir, "link_secret.txt"));

  const escaped = readUploadedFile("link_secret.txt") as Record<string, unknown>;
  assert.equal(escaped.ok, false, "symlink escape must be refused");
  assert.ok(!JSON.stringify(escaped).includes("SECRET-OUTSIDE"));

  const legit = saveUploadedFile(Buffer.from("a,b\n1,2\n", "utf8"), "prices.csv", "text/csv");
  const read = readUploadedFile(legit.file_path) as Record<string, unknown>;
  assert.equal(read.ok, true);
  assert.equal(read.row_count, 1);
});

test("traversal and absolute paths are refused", () => {
  const uploadDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-in-"));
  const outsideDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-out-"));
  tempDirs.push(uploadDir, outsideDir);
  process.env.UPLOAD_DIR = uploadDir;
  const secretPath = path.join(outsideDir, "secret.txt");
  fs.writeFileSync(secretPath, "SECRET-OUTSIDE", "utf-8");

  for (const probe of ["../secret.txt", "..\\secret.txt", secretPath, "uploads/../secret.txt"]) {
    const read = readUploadedFile(probe) as Record<string, unknown>;
    assert.equal(read.ok, false, `${probe} must be refused`);
    assert.ok(!JSON.stringify(read).includes("SECRET-OUTSIDE"));
  }
});
