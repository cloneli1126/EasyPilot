#!/usr/bin/env python3
"""把设备上传到自建服务器的功能日志拉到本机，并给一份"人眼先看"的摘要。

    python tools/fetch_epl_logs.py --url http://192.168.1.20:8787/epl --token 'xxx' --out logs
    python tools/fetch_epl_logs.py ... --since 2026-12-01T00:00:00Z --device <dongle>
    python tools/fetch_epl_logs.py ... --summary-only

只依赖标准库（Windows 上直接双击命令行跑即可，不需要 WSL）。行为：

1. 调 `/_list` 拿文件清单（可选 `--since` 过滤）；
2. 逐个下 `/_file`，落到 `--out/<device>/<name>`；已存在且大小一致就跳过；
3. `--summary`（默认开）打印每个文件的：时长、事件计数、MADS 跃迁、blocked 秒数。

协议对应 `server/epl_log_server.py`，上传端是 `src/features/telemetry/epl_upload.py`。
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 30


def http_get(url: str, token: str) -> bytes:
  req = urllib.request.Request(url)
  if token:
    req.add_header("Authorization", "Bearer " + token)
  with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
    return resp.read()


def list_files(base: str, token: str, device: str = "", since: str = "") -> list:
  q = {}
  if device:
    q["device"] = device
  if since:
    q["since"] = since
  url = base.rstrip("/") + "/_list"
  if q:
    url += "?" + urllib.parse.urlencode(q)
  data = json.loads(http_get(url, token).decode("utf-8"))
  return data.get("files", [])


def download(base: str, token: str, device: str, name: str, out_root: str) -> str:
  dest_dir = os.path.join(out_root, device or "unknown")
  os.makedirs(dest_dir, exist_ok=True)
  # 服务端 `_file` 返回的是解压后的 JSONL，落盘时去掉 .gz 才不误导
  local_name = name[:-3] if name.endswith(".gz") else name
  dest = os.path.join(dest_dir, local_name)
  data = http_get(f"{base.rstrip('/')}/_file/{urllib.parse.quote(device)}/{urllib.parse.quote(name)}",
                  token)
  if os.path.exists(dest) and os.path.getsize(dest) == len(data):
    return dest
  with open(dest, "wb") as f:
    f.write(data)
  return dest


def summarize(path: str) -> str:
  """读一个 JSONL，输出一眼能看懂的摘要。解析失败的行直接跳过（设备断电会写半个行）。"""
  kinds = {}
  transitions = []
  blocked_secs = 0.0
  first_t = last_t = None
  with open(path, encoding="utf-8", errors="replace") as f:
    for line in f:
      line = line.strip()
      if not line:
        continue
      try:
        rec = json.loads(line)
      except json.JSONDecodeError:
        continue
      k = rec.get("k", "?")
      kinds[k] = kinds.get(k, 0) + 1
      t = rec.get("t")
      if isinstance(t, (int, float)):
        first_t = t if first_t is None else min(first_t, t)
        last_t = t if last_t is None else max(last_t, t)
      if k == "mads":
        transitions.append(f"{rec.get('frm')}→{rec.get('to')}({rec.get('alert')})")
      elif k == "blocked":
        blocked_secs += float(rec.get("secs", 0) or 0)
  dur = (last_t - first_t) if (first_t is not None and last_t is not None) else 0.0
  parts = [f"{os.path.basename(path)}: {dur:.0f}s", ", ".join(f"{k}×{v}" for k, v in sorted(kinds.items()))]
  if transitions:
    parts.append("mads: " + " ".join(transitions[:8]) + (" …" if len(transitions) > 8 else ""))
  if blocked_secs:
    parts.append(f"panda 拦了 {blocked_secs:.0f}s")
  return " | ".join(parts)


def main() -> int:
  ap = argparse.ArgumentParser(description="拉取并摘要 EasyPilot 功能日志")
  ap.add_argument("--url", required=True, help="服务器基址，如 http://host:8787/epl")
  ap.add_argument("--token", default=os.environ.get("EPL_TOKEN", ""), help="Bearer token")
  ap.add_argument("--out", default="logs", help="本地保存目录（默认 logs/）")
  ap.add_argument("--device", default="", help="只拉某台设备（dongle id）")
  ap.add_argument("--since", default="", help="只拉该时间之后的文件，ISO 如 2026-12-01T00:00:00Z")
  ap.add_argument("--summary-only", action="store_true", help="不下文件，只列远端清单")
  ap.add_argument("--no-summary", action="store_true", help="下载后不打印摘要")
  args = ap.parse_args()

  try:
    files = list_files(args.url, args.token, args.device, args.since)
  except urllib.error.HTTPError as e:
    print(f"list failed: HTTP {e.code} {e.reason}", file=sys.stderr)
    return 2
  except urllib.error.URLError as e:
    print(f"list failed: {e.reason}", file=sys.stderr)
    return 2

  if not files:
    print("远端没有文件（检查 --url / token / since）")
    return 0

  print(f"远端 {len(files)} 个文件")
  if args.summary_only:
    for f in files:
      print(f"  {f['mtime']}  {f['size']:>8}B  {f['name']}")
    return 0

  got = []
  for f in files:
    device = f.get("device") or args.device or "unknown"
    try:
      path = download(args.url, args.token, device, f["name"], args.out)
      got.append(path)
    except urllib.error.HTTPError as e:
      print(f"  skip {f['name']}: HTTP {e.code}", file=sys.stderr)
  print(f"落盘 {len(got)} 个 -> {os.path.abspath(args.out)}")
  if not args.no_summary:
    for path in got:
      print(" ", summarize(path))
  return 0


if __name__ == "__main__":
  raise SystemExit(main())