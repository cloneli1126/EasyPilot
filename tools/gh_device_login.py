#!/usr/bin/env python3
"""GitHub device-flow login without `gh` on PATH (works headless).

Start:

    python tools/gh_device_login.py start

It prints a one-time code and the URL https://github.com/login/device . Enter the code in a
browser, then:

    python tools/gh_device_login.py poll

On success the token is handed to `gh auth login --with-token` (so every later `gh`/`git`
call works) and also written to `.gh_token` (gitignored) for scripts.

Why not `gh auth login --web`: that needs an interactive TTY, which this console has not.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time
import urllib.parse
import urllib.request

REPO = pathlib.Path(__file__).resolve().parents[1]
STATE = REPO / ".gh_device.json"
TOKEN_FILE = REPO / ".gh_token"
GH = pathlib.Path(r"C:\Program Files\GitHub CLI\gh.exe")

# public client id used by the GitHub CLI itself
CLIENT_ID = "178c6fc778ccc68e1d6a"
SCOPE = "repo read:org"
DEVICE_CODE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"
API = "https://api.github.com"


def _post(url: str, data: dict) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def start() -> int:
    info = _post(DEVICE_CODE_URL, {"client_id": CLIENT_ID, "scope": SCOPE})
    if "device_code" not in info:
        print(json.dumps(info, indent=2))
        return 1
    STATE.write_text(json.dumps(info), encoding="utf-8")
    print("1) 打开浏览器访问:", info["verification_uri"])
    print("2) 输入一次性代码:", info["user_code"])
    print(f"3) 代码 {info['expires_in'] // 60} 分钟内有效，授权后回来运行:")
    print("   python tools/gh_device_login.py poll")
    return 0


def poll(max_wait: int | None = None) -> int:
    if not STATE.exists():
        print("先运行 start")
        return 1
    info = json.loads(STATE.read_text(encoding="utf-8"))
    interval = int(info.get("interval", 5))
    deadline = time.time() + (max_wait if max_wait else int(info.get("expires_in", 900)))
    while time.time() < deadline:
        res = _post(TOKEN_URL, {
            "client_id": CLIENT_ID,
            "device_code": info["device_code"],
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        })
        if res.get("access_token"):
            token = res["access_token"]
            TOKEN_FILE.write_text(token, encoding="utf-8")
            print("授权成功，令牌已保存到 .gh_token")
            if GH.exists():
                subprocess.run([str(GH), "auth", "login", "--with-token"], input=token, text=True, check=False)
                subprocess.run([str(GH), "auth", "setup-git"], check=False)
            me = whoami(token)
            print("账号:", me)
            STATE.unlink(missing_ok=True)
            return 0
        err = res.get("error", "")
        if err == "authorization_pending":
            time.sleep(interval)
            continue
        if err == "slow_down":
            interval += 5
            time.sleep(interval)
            continue
        print("失败:", json.dumps(res, ensure_ascii=False))
        return 1
    print("超时，重新 start")
    return 1


def whoami(token: str) -> str:
    req = urllib.request.Request(f"{API}/user", headers={"Authorization": f"Bearer {token}",
                                                        "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read()).get("login", "?")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "start"
    if cmd == "start":
        sys.exit(start())
    if cmd == "poll":
        sys.exit(poll(int(sys.argv[2]) if len(sys.argv) > 2 else None))
    print(__doc__)
    sys.exit(2)