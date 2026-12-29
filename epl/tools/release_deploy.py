#!/usr/bin/env python3
"""把 EasyPilot 开发仓的运行源码发布到 elp-deploy 部署仓。

新仓库结构（2026-12-29 起）：

  H:\\Openpilot\\EasyPilot\\        开发仓：完整 openpilot 0.10.3 运行树 + epl/ 开发资料
  H:\\Openpilot\\elp-deploy\\        部署仓：只含可以拉到车机上的运行源码

epl/ 下的 docs、design、apps、server、device、shots、tools、src 都不会进入部署仓。
脚本只比较并复制文件，不执行 git add/commit/push；默认演练，加 --apply 才写入。

用法：
  python epl/tools/release_deploy.py                  # 演练，只列出差异
  python epl/tools/release_deploy.py --apply          # 复制差异到 ..\\elp-deploy
  python epl/tools/release_deploy.py --apply --delete # 同时删除部署仓里源树已不存在的文件
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]  # epl/tools -> epl -> EasyPilot
DEFAULT_DEPLOY = REPO_ROOT.parent / "elp-deploy"

# 只跳过开发/构建产物；顶层 epl/ 是开发资料，不走发布。
SKIP_TOP = {
    ".git", "epl", "prebuilt", ".github", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".venv", "venv", "dist", "build", "node_modules",
    "__pycache__", ".sconsign.dblite",
}
SKIP_DIR_NAMES = {
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "node_modules", "prebuilt",
}
SKIP_FILE_NAMES = {".gh_token", "_push.log", ".DS_Store"}
SKIP_SUFFIXES = (".pyc", ".pyo", ".log")


def _skip_file(rel: str) -> bool:
    parts = rel.split("/")
    if any(p in SKIP_DIR_NAMES for p in parts[:-1]):
        return True
    name = parts[-1]
    if name in SKIP_FILE_NAMES or name.startswith(".tmp"):
        return True
    if name.endswith(SKIP_SUFFIXES):
        return True
    return False


def _iter_source_files(src: Path):
    for root, dirs, files in os.walk(src, followlinks=False):
        rel_root = Path(root).relative_to(src)
        parts = rel_root.parts
        if not parts:
            dirs[:] = [d for d in dirs if d not in SKIP_TOP]
        else:
            dirs[:] = [d for d in dirs if d not in SKIP_DIR_NAMES]
        dirs.sort()
        for name in sorted(files):
            full = Path(root) / name
            rel = (rel_root / name).as_posix()
            if rel == ".":
                continue
            if _skip_file(rel):
                continue
            yield rel, full


def _same_file(a: Path, b: Path) -> bool:
    if not b.is_file():
        return False
    try:
        raw_a = a.read_bytes()
        raw_b = b.read_bytes()
        if raw_a == raw_b:
            return True
        # Windows 下两个仓库的工作区换行可能一个 LF 一个 CRLF，按 LF 归一后再比，
        # 避免把换行差异当成源码改动。
        return raw_a.replace(b"\r\n", b"\n") == raw_b.replace(b"\r\n", b"\n")
    except OSError:
        return False


def _git(deploy: Path, *args: str) -> str:
    try:
        out = subprocess.check_output(["git", "-C", str(deploy), *args], stderr=subprocess.DEVNULL)
        return out.decode("utf-8", "replace")
    except Exception:
        return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把 EasyPilot 运行源码发布到 elp-deploy（默认演练）")
    ap.add_argument("--deploy", default=str(DEFAULT_DEPLOY), help=f"部署仓库路径（默认 {DEFAULT_DEPLOY}）")
    ap.add_argument("--apply", action="store_true", help="真正复制差异文件；默认只打印")
    ap.add_argument("--delete", action="store_true", help="配合 --apply：删除部署仓里源树已不存在的文件")
    args = ap.parse_args(argv)

    src = REPO_ROOT
    deploy = Path(args.deploy).resolve()
    if not (src / "selfdrive" / "controls" / "lib" / "desire_helper.py").is_file():
        print(f"错误：源不是完整的 openpilot 0.10.3 树：{src}", file=sys.stderr)
        return 2
    if not (deploy / ".git").exists():
        print(f"错误：部署目录不是 git 仓库：{deploy}", file=sys.stderr)
        return 2
    if src.resolve() == deploy:
        print("错误：源仓与部署仓不能是同一个目录", file=sys.stderr)
        return 2

    changes: list[tuple[str, Path, Path]] = []
    source_rels: set[str] = set()
    for rel, full in _iter_source_files(src):
        source_rels.add(rel)
        dst = deploy / rel
        if not _same_file(full, dst):
            changes.append((rel, full, dst))

    extra: list[str] = []
    tracked = [p for p in _git(deploy, "ls-files", "-z").split("\0") if p]
    for rel in tracked:
        if rel not in source_rels and not _skip_file(rel):
            extra.append(rel)

    print(f"源仓: {src}")
    print(f"部署仓: {deploy}")
    print(f"需复制 {len(changes)} 个文件；部署仓多余 {len(extra)} 个文件。")
    for rel, _, _ in changes[:80]:
        print(f"  [copy] {rel}")
    if len(changes) > 80:
        print(f"  ... 其余 {len(changes) - 80} 个")
    for rel in extra[:40]:
        print(f"  [extra] {rel}")
    if len(extra) > 40:
        print(f"  ... 其余 {len(extra) - 40} 个")

    if not args.apply:
        print("未写入。加 --apply 复制；需要清理多余文件时再加 --delete。")
        return 0

    for rel, full, dst in changes:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(full, dst)

    if args.delete:
        for rel in extra:
            p = deploy / rel
            if p.is_file():
                p.unlink()
                # 顺手清掉空目录，但不动部署仓顶层
                parent = p.parent
                while parent != deploy and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent

    print(f"已复制 {len(changes)} 个文件" + (f"，删除 {len(extra)} 个文件" if args.delete else ""))
    status = _git(deploy, "status", "--short").strip()
    if status:
        print("部署仓 git status:")
        print(status)
    print("未执行 git add/commit/push，请到部署仓检查后手动提交。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
