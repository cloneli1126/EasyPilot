#!/usr/bin/env python3
"""生成 EasyPilot 在线更新补丁（累积补丁）到发布目录。

补丁只包含相对基线 commit 有变化的运行时文件（不包含 epl/、.git/、缓存等），
写到 `<out>/files/<version>/<path>`，并生成 `<out>/latest.json` 供设备拉取。
默认只演练打印，加 `--apply` 才落盘；`--check` 校验已发布目录的完整性。

用法（在 EasyPilot 开发仓根目录）：
  python epl/tools/make_update_patch.py --base <基线commit> --version 20261229.1 \
      --title "修复示例" --notes "改动说明" --out D:/publish --apply

  python epl/tools/make_update_patch.py --check --out D:/publish

之后把 `<out>/latest.json` 与 `<out>/files/` 同步到服务器的 updates 目录
（默认 `<server 数据目录>/_updates`，见 epl_backend.py 的 `--updates-dir`）。
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_EPL = os.path.dirname(HERE)
REPO = os.path.dirname(REPO_EPL)
sys.path.insert(0, os.path.join(REPO_EPL, "src", "features", "update"))

from epl_updater import (  # noqa: E402
  PRODUCT, SCHEMA, VERSION_RE, UpdateError, needs_rebuild_path, safe_rel_path,
  sha256_file, write_json_atomic,
)


def _run(repo: str, args: list[str]) -> bytes:
  proc = subprocess.run(["git", "-C", repo, *args], capture_output=True)
  if proc.returncode != 0:
    err = (proc.stderr or b"").decode("utf-8", "replace").strip()
    raise SystemExit(f"git {' '.join(args)} 失败：{err}")
  return proc.stdout


def _git_commit(repo: str, ref: str) -> str:
  out = _run(repo, ["rev-parse", "--verify", f"{ref}^{{commit}}"]).decode("ascii", "replace").strip()
  if not out:
    raise SystemExit(f"无法解析基线 commit：{ref}")
  return out


def _runtime_rel(path: str) -> str | None:
  try:
    rel = safe_rel_path(path)
  except UpdateError:
    return None
  if rel.split("/", 1)[0] == "epl":
    return None
  return rel


def _parse_name_status(data: bytes) -> list[tuple[str, str, str]]:
  fields = data.split(b"\0")
  out = []
  i = 0
  while i < len(fields):
    status_b = fields[i]
    if not status_b:
      i += 1
      continue
    status = status_b.decode("ascii", "replace")
    i += 1
    if i >= len(fields):
      break
    if status[:1] in ("R", "C"):
      if i + 1 >= len(fields):
        break
      old = fields[i].decode("utf-8", "replace")
      new = fields[i + 1].decode("utf-8", "replace")
      i += 2
      out.append((status[:1], old, new))
    else:
      path = fields[i].decode("utf-8", "replace")
      i += 1
      out.append((status[:1], "", path))
  return out


def collect_changes(repo: str, base: str) -> tuple[list[str], list[str], str]:
  """返回 (修改/新增的运行时文件, 删除的运行时文件, base 完整 SHA)。"""
  base_sha = _git_commit(repo, base)
  diff = _run(repo, ["diff", "--name-status", "-z", "--find-renames", base_sha, "--"])
  changed: set[str] = set()
  removed: set[str] = set()

  for kind, old, new in _parse_name_status(diff):
    if kind == "D":
      rel = _runtime_rel(new)
      if rel:
        removed.add(rel)
    elif kind in ("R", "C"):
      old_rel = _runtime_rel(old)
      new_rel = _runtime_rel(new)
      if kind == "R" and old_rel:
        removed.add(old_rel)
      if new_rel:
        changed.add(new_rel)
    else:
      rel = _runtime_rel(new)
      if rel:
        changed.add(rel)

  untracked = _run(repo, ["ls-files", "--others", "--exclude-standard", "-z"])
  for raw in untracked.split(b"\0"):
    if not raw:
      continue
    rel = _runtime_rel(raw.decode("utf-8", "replace"))
    if rel:
      changed.add(rel)

  removed -= changed
  return sorted(changed), sorted(removed), base_sha


def build_manifest(repo: str, version: str, changed: list[str], removed: list[str],
                   base_sha: str, title: str, notes: str) -> dict:
  files = []
  total = 0
  for rel in changed:
    src = os.path.join(repo, *rel.split("/"))
    if not os.path.isfile(src):
      raise SystemExit(f"预期补丁文件不存在：{rel}")
    if os.path.islink(src):
      raise SystemExit(f"不支持符号链接补丁文件：{rel}")
    size = os.path.getsize(src)
    total += size
    files.append({
      "path": rel,
      "url": f"files/{version}/{rel}",
      "sha256": sha256_file(src),
      "size": size,
    })
  needs_rebuild = any(needs_rebuild_path(f["path"]) for f in files) or \
      any(needs_rebuild_path(p) for p in removed)
  return {
    "schema": SCHEMA,
    "product": PRODUCT,
    "version": version,
    "title": title or f"EasyPilot 补丁 {version}",
    "notes": notes,
    "created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "base": base_sha,
    "total_size": total,
    "needs_rebuild": needs_rebuild,
    "files": files,
    "removed": removed,
  }


def apply_patch(repo: str, out_dir: str, manifest: dict) -> None:
  version = manifest["version"]
  version_dir = os.path.join(out_dir, "files", version)
  os.makedirs(version_dir, exist_ok=True)
  for entry in manifest["files"]:
    src = os.path.join(repo, *entry["path"].split("/"))
    dst = os.path.join(version_dir, *entry["path"].split("/"))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    if os.path.getsize(dst) != entry["size"] or sha256_file(dst) != entry["sha256"]:
      raise SystemExit(f"写入补丁文件校验失败：{entry['path']}")
  write_json_atomic(os.path.join(out_dir, "latest.json"), manifest)


def check_published(out_dir: str) -> tuple[bool, list[str]]:
  errors = []
  manifest_path = os.path.join(out_dir, "latest.json")
  try:
    with open(manifest_path, "r", encoding="utf-8") as f:
      manifest = json.load(f)
  except (OSError, ValueError) as exc:
    return False, [f"读不到 latest.json：{exc}"]
  if manifest.get("schema") != SCHEMA or manifest.get("product") != PRODUCT:
    errors.append("latest.json schema/product 不对")
  version = manifest.get("version", "")
  if not VERSION_RE.match(str(version)):
    errors.append(f"version 非法：{version!r}")
  for entry in manifest.get("files", []):
    rel = entry.get("path", "")
    try:
      safe_rel_path(rel)
    except UpdateError as exc:
      errors.append(str(exc))
      continue
    path = os.path.join(out_dir, *entry["url"].split("/"))
    if not os.path.isfile(path):
      errors.append(f"缺文件：{entry['url']}")
      continue
    if os.path.getsize(path) != int(entry.get("size", -1)):
      errors.append(f"大小不符：{rel}")
    if sha256_file(path).lower() != str(entry.get("sha256", "")).lower():
      errors.append(f"SHA256 不符：{rel}")
  for rel in manifest.get("removed", []):
    try:
      safe_rel_path(rel)
    except UpdateError as exc:
      errors.append(str(exc))
  return not errors, errors


def _resolve_base(repo: str, base: str) -> str:
  if base:
    return base
  baseline_path = os.path.join(repo, "epl", "updates", "baseline.json")
  try:
    with open(baseline_path, "r", encoding="utf-8") as f:
      obj = json.load(f)
    base = str(obj.get("base_commit", "")).strip()
  except (OSError, ValueError):
    base = ""
  if not base:
    raise SystemExit("请用 --base 指定基线 commit（或先写 epl/updates/baseline.json）")
  return base


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(
    description="生成 EasyPilot 在线更新补丁（默认演练，--apply 才写文件）",
  )
  ap.add_argument("--repo", default=REPO, help="EasyPilot 开发仓根（默认自动识别）")
  ap.add_argument("--base", default="", help="基线 commit/ref（默认读 epl/updates/baseline.json）")
  ap.add_argument("--version", default="", help="补丁版本号，例如 20261229.1")
  ap.add_argument("--title", default="", help="更新标题")
  ap.add_argument("--notes", default="", help="更新说明")
  ap.add_argument("--notes-file", default="", help="从文件读取更新说明")
  ap.add_argument("--out", default="", help="发布目录（写 latest.json + files/<version>/）")
  ap.add_argument("--apply", action="store_true", help="真正写入发布目录")
  ap.add_argument("--check", action="store_true", help="只校验发布目录完整性")
  args = ap.parse_args(argv)

  repo = os.path.abspath(args.repo)
  if args.check:
    if not args.out:
      raise SystemExit("--check 需要 --out")
    ok, errors = check_published(os.path.abspath(args.out))
    if ok:
      print("OK")
      return 0
    print("FAIL")
    for err in errors:
      print("  -", err)
    return 1

  if not args.version:
    raise SystemExit("需要 --version")
  version = args.version.strip()
  if not VERSION_RE.match(version):
    raise SystemExit(f"版本号非法：{version!r}（只允许字母数字 . _ -）")
  if not args.out:
    raise SystemExit("需要 --out")

  base = _resolve_base(repo, args.base)
  changed, removed, base_sha = collect_changes(repo, base)
  notes = args.notes
  if args.notes_file:
    with open(args.notes_file, "r", encoding="utf-8") as f:
      notes = f.read().strip()

  manifest = build_manifest(repo, version, changed, removed, base_sha, args.title, notes)
  print(f"base: {base_sha[:12]}")
  print(f"version: {version}")
  print(f"files: {len(changed)} ({manifest['total_size']} bytes), removed: {len(removed)}, "
        f"needs_rebuild: {manifest['needs_rebuild']}")
  for entry in manifest["files"]:
    print(f"  M/A {entry['path']} ({entry['size']} bytes)")
  for rel in removed:
    print(f"  D   {rel}")

  if not args.apply:
    print("dry-run：未写入（加 --apply 落盘）")
    return 0

  out_dir = os.path.abspath(args.out)
  apply_patch(repo, out_dir, manifest)
  ok, errors = check_published(out_dir)
  if not ok:
    print("发布校验失败：")
    for err in errors:
      print("  -", err)
    return 1
  print(f"written: {os.path.join(out_dir, 'latest.json')}")
  return 0


if __name__ == "__main__":
  sys.exit(main())
