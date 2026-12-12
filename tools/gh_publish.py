#!/usr/bin/env python3
"""Create the GitHub repo and push v1.

    python tools/gh_publish.py                 # 默认：EasyPilot，私有，推 main + tags
    python tools/gh_publish.py --name Foo --public

Needs `gh auth login` to have happened (see tools/gh_device_login.py). Idempotent: if the
repo already exists it only adds the remote and pushes.
"""
from __future__ import annotations

import argparse
import pathlib
import shutil
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]


def gh() -> str:
    exe = shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"
    return exe


def run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    print("$", " ".join(args[:4]), "...")
    return subprocess.run(args, cwd=REPO, text=True, check=check)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="EasyPilot")
    ap.add_argument("--public", action="store_true")
    ap.add_argument("--description", default="BYD Tang DM-i 2021 车辆层，基于官方 openpilot v0.10.3")
    args = ap.parse_args()

    exe = gh()
    if not pathlib.Path(exe).exists():
        print("找不到 gh，先装 GitHub CLI")
        return 1

    who = subprocess.run([exe, "api", "user", "--jq", ".login"], text=True, capture_output=True)
    if who.returncode != 0:
        print("gh 还没登录：python tools/gh_device_login.py start")
        return 1
    login = who.stdout.strip()
    print(f"账号: {login}")

    exists = subprocess.run([exe, "repo", "view", f"{login}/{args.name}"], capture_output=True).returncode == 0
    if exists:
        print(f"仓库已存在: {login}/{args.name}，只补远端并推送")
        remotes = subprocess.run(["git", "remote"], cwd=REPO, text=True, capture_output=True).stdout.split()
        if "origin" not in remotes:
            run(["git", "remote", "add", "origin", f"https://github.com/{login}/{args.name}.git"])
        run(["git", "push", "-u", "origin", "HEAD:main"])
    else:
        cmd = [exe, "repo", "create", args.name, "--source", ".", "--remote", "origin",
               "--description", args.description, "--push"]
        cmd.append("--public" if args.public else "--private")
        run(cmd)

    # 分支名对齐 + 标签
    run(["git", "branch", "-M", "main"], check=False)
    run(["git", "push", "-u", "origin", "main"], check=False)
    run(["git", "push", "origin", "--tags"], check=False)
    print(f"\n完成: https://github.com/{login}/{args.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())