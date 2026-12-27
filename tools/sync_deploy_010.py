#!/usr/bin/env python3
"""把官方 0.10.3 实车树（含 opendbc_repo）的改动同步到 elp-deploy 部署仓库。

只复制两棵源树 `git status` 里已修改/未跟踪的源码文件，不删除目标目录里的任何文件，
也不碰 .git/.github/__pycache__/prebuilt。opendbc_repo 的改动写进部署仓库的
`opendbc_repo/`；部署仓库根目录的 `opendbc` 是 git 符号链接（Windows 下检出为文本文件），
不能当目录写，运行时由 `opendbc_repo/opendbc` 提供。

默认只打印将要复制的文件；确认无误后加 --apply 才真正写入。不会执行 git add/commit/push。

用法：
  python tools/sync_deploy_010.py                 # 演练，只列文件
  python tools/sync_deploy_010.py --apply         # 复制到 H:\\Openpilot\\elp-deploy
  python tools/sync_deploy_010.py --apply --deploy <路径>
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

DEFAULT_SRC = r"H:\Openpilot\official\openpilot-0.10.3"
DEFAULT_DEPLOY = r"H:\Openpilot\elp-deploy"
SKIP_PREFIXES = (".git/", ".github/", "prebuilt/")
SKIP_PARTS = ("__pycache__",)


def _git(root: str, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", root, *args])


def _changed_files(repo: str) -> list[str]:
    """列出 repo 里已修改/新增的普通源码文件（不区分暂存，跳过 __pycache__）。"""
    raw = _git(repo, "status", "--porcelain", "-uall", "-z")
    files: list[str] = []
    entries = raw.split(b"\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        status = entry[:2].decode("utf-8", "replace")
        path = entry[3:].decode("utf-8", "replace").replace("\\", "/")
        # 重命名/复制条目后紧跟旧路径，跳过它
        if "R" in status or "C" in status:
            i += 1
        if status.strip() == "D":
            continue
        if any(path.startswith(p) for p in SKIP_PREFIXES):
            continue
        if any(part in path.split("/") for part in SKIP_PARTS):
            continue
        if path.endswith((".pyc", ".pyo")):
            continue
        full = os.path.join(repo, path)
        if not os.path.isfile(full):
            continue
        files.append(path)
    return sorted(set(files))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="把 0.10.3 实车树的源码改动同步到 elp-deploy（默认演练，不删除文件）",
    )
    ap.add_argument("--src", default=DEFAULT_SRC, help=f"0.10.3 实车树（默认 {DEFAULT_SRC}）")
    ap.add_argument("--deploy", default=DEFAULT_DEPLOY, help=f"elp-deploy 仓库（默认 {DEFAULT_DEPLOY}）")
    ap.add_argument("--apply", action="store_true", help="真正复制；默认只演练打印")
    args = ap.parse_args(argv)

    src = os.path.abspath(args.src)
    deploy = os.path.abspath(args.deploy)
    if not os.path.isdir(os.path.join(src, ".git")) and not os.path.isfile(os.path.join(src, ".git")):
        print(f"错误：源树不是 git 仓库：{src}", file=sys.stderr)
        return 2
    if not os.path.isdir(os.path.join(deploy, ".git")) and not os.path.isfile(os.path.join(deploy, ".git")):
        print(f"错误：部署目录不是 git 仓库：{deploy}", file=sys.stderr)
        return 2

    pairs: list[tuple[str, str]] = []
    for rel in _changed_files(src):
        if rel.startswith("opendbc_repo/"):
            continue
        if rel == "opendbc_repo":
            continue
        pairs.append((os.path.join(src, rel), os.path.join(deploy, rel)))

    odbc = os.path.join(src, "opendbc_repo")
    if os.path.isdir(os.path.join(odbc, ".git")) or os.path.isfile(os.path.join(odbc, ".git")):
        for rel in _changed_files(odbc):
            pairs.append((os.path.join(odbc, rel), os.path.join(deploy, "opendbc_repo", rel)))

    print(f"源树改动文件 {len(pairs)} 个 → {deploy}")
    if not args.apply:
        for s, d in pairs:
            print(f"  [dry-run] {os.path.relpath(s, src)} -> {os.path.relpath(d, deploy)}")
        print("未写入。加 --apply 执行复制。")
        return 0

    for s, d in pairs:
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copy2(s, d)
    print(f"已复制 {len(pairs)} 个文件；未删除任何目标文件，请到部署仓库检查 git status。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
