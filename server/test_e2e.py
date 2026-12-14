#!/usr/bin/env python3
"""本机端到端验证：真的起服务端、真的跑上传端、真的把文件传过去再读回来。

这不是单测——两边的协议要在这里对一次真账：`epl_upload.py` 发的是
`PUT <url>/<device>/<name>.jsonl.gz` + `Bearer`，服务端存成同名文件并能
`_list` / `_file` 读回来。任何一侧改协议，这里会先炸。

    python3 test_e2e.py            # 需要 requests（设备上本来就有）
    python3 test_e2e.py -v

覆盖：
  1. 正确 token → 201、本地文件删除、服务端落盘、gzip 内容一致
  2. _list 能查到、_file 能原样读回 JSONL
  3. 错误 token → 401、上传返回 False、本地文件保留（等待下轮重试）
  4. 没有待传文件时 pump 返回 0，不报错
"""

import argparse
import gzip
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
TELEMETRY = os.path.join(REPO, "src", "features", "telemetry")
sys.path.insert(0, TELEMETRY)

from epl_log import READY_SUFFIX  # noqa: E402
from epl_upload import EplUploader, list_pending  # noqa: E402

TOKEN = "test-token-please-change"
DEVICE = "test-dev"
PREFIX = "/epl"
VERBOSE = False


def free_port() -> int:
  s = socket.socket()
  s.bind(("127.0.0.1", 0))
  port = s.getsockname()[1]
  s.close()
  return port


def wait_port(port: int, timeout: float = 10.0) -> bool:
  deadline = time.time() + timeout
  while time.time() < deadline:
    with socket.socket() as s:
      s.settimeout(0.3)
      if s.connect_ex(("127.0.0.1", port)) == 0:
        return True
    time.sleep(0.1)
  return False


def http_get(url: str, token: str = "") -> tuple[int, bytes]:
  req = urllib.request.Request(url)
  if token:
    req.add_header("Authorization", "Bearer " + token)
  try:
    with urllib.request.urlopen(req, timeout=10) as r:
      return r.status, r.read()
  except urllib.error.HTTPError as e:
    return e.code, e.read()


def write_ready(root: str, name: str, rows: list[dict]) -> str:
  path = os.path.join(root, name + READY_SUFFIX)
  with open(path, "w", encoding="utf-8") as f:
    for r in rows:
      f.write(json.dumps(r, ensure_ascii=False) + "\n")
  return path


def main() -> int:
  global VERBOSE
  ap = argparse.ArgumentParser(description="日志上传端到端验证（本机）")
  ap.add_argument("-v", "--verbose", action="store_true")
  ap.add_argument("--keep", action="store_true", help="保留临时目录，便于查文件")
  args = ap.parse_args()
  VERBOSE = args.verbose

  tmp = tempfile.mkdtemp(prefix="epl-e2e-")
  store = os.path.join(tmp, "server")
  root = os.path.join(tmp, "device")
  os.makedirs(root, exist_ok=True)
  port = free_port()
  base = f"http://127.0.0.1:{port}{PREFIX}"

  # v2 后端（epl_backend.py）：管理员 token 可以写任意设备目录，
  # 正好对上这里"单 token 上传到 test-dev"的用法。旧的 epl_log_server.py
  # 是 v1 参考实现，路径规则没有 /logs/<dev>/ 这一层，用它跑这条 e2e 必红。
  proc = subprocess.Popen(
    [sys.executable, os.path.join(HERE, "epl_backend.py"),
     "--dir", store, "--admin-token", TOKEN, "--port", str(port), "--host", "127.0.0.1",
     "--prefix", PREFIX],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
  )

  failed = []

  def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
      failed.append(name)

  try:
    if not wait_port(port):
      print("FAIL 服务端没有起来")
      return 1

    # ---------------------------------------------------------- 1 正常上传
    rows = [{"t": 1, "mads": "enabled"}, {"t": 2, "alc": "laneChangeStarting"}]
    src = write_ready(root, "2026-12-13T12-00-00.000000", rows)

    up = EplUploader(base, token=TOKEN, device=DEVICE)
    sent = up.pump(root, limit=5)
    check("pump 上传 1 个文件", sent == 1, f"sent={sent}")
    check("本地待传文件已清理", not os.path.exists(src))
    check("本地队列为空", list_pending(root) == [])

    stored = os.path.join(store, DEVICE, "2026-12-13T12-00-00.000000.jsonl.gz")
    check("服务端已落盘同名文件", os.path.isfile(stored), stored)

    if os.path.isfile(stored):
      with gzip.open(stored, "rt", encoding="utf-8") as f:
        got = [json.loads(line) for line in f]
      check("gzip 内容与原始一致", got == rows, str(got))

    # ---------------------------------------------------------- 2 列表/读取
    code, body = http_get(f"{base}/_list?device={DEVICE}", TOKEN)
    check("_list 返回 200", code == 200, f"code={code}")
    listing = json.loads(body) if code == 200 else {"files": []}
    check("_list 里有 1 个文件", len(listing.get("files", [])) == 1, str(listing))

    code, body = http_get(f"{base}/_file/{DEVICE}/2026-12-13T12-00-00.000000.jsonl.gz", TOKEN)
    check("_file 返回 200", code == 200, f"code={code}")
    check("_file 解压后可解析", b"laneChangeStarting" in body, body[:80].decode("utf-8", "replace"))

    code, _ = http_get(f"{base}/_list", "")
    check("无 token 被拒 401", code == 401, f"code={code}")

    # ---------------------------------------------------------- 3 错 token
    src2 = write_ready(root, "2026-12-13T12-01-00.000000", [{"t": 3}])
    bad = EplUploader(base, token="wrong", device=DEVICE)
    check("错 token 上传失败", bad.upload(src2) is False)
    check("失败后本地文件保留", os.path.exists(src2))

    # ---------------------------------------------------------- 4 空队列
    os.remove(src2)
    check("空队列 pump 返回 0", EplUploader(base, token=TOKEN, device=DEVICE).pump(root) == 0)

  finally:
    proc.terminate()
    try:
      proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
      proc.kill()
    if args.keep:
      print(f"临时目录保留：{tmp}")
    else:
      shutil.rmtree(tmp, ignore_errors=True)

  print()
  if failed:
    print(f"{len(failed)} 项失败: " + ", ".join(failed))
    return 1
  print("端到端全部通过")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
