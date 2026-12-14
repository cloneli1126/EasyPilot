#!/usr/bin/env python3
"""EasyPilot 日志后端的管理命令行 —— 管白名单、看用量、清数据。

    python3 epl_admin.py --allowlist /etc/epl-log/allowlist list
    python3 epl_admin.py --allowlist /etc/epl-log/allowlist add <dongle_id> [--note 朋友的唐]
    python3 epl_admin.py --allowlist /etc/epl-log/allowlist remove <dongle_id>
    python3 epl_admin.py --data /var/lib/epl-logs stats
    python3 epl_admin.py --data /var/lib/epl-logs prune --days 30 --quota-mb 4096

说明：
  * add 只写白名单，**不**签发 token —— 设备第一次启动时自己 POST /_register 拿，
    这样 token 不会在聊天记录/命令历史里出现。
  * remove 只是禁止新注册；已经注册的设备 token 仍有效。要立刻断掉，见 revoke。
  * revoke 会从 tokens.json 删掉 token，设备下次上传收到 401 后会自动重新注册，
    若此时它已不在白名单里就注册失败 —— 这才是真正的"踢掉"。
"""

import argparse
import json
import os
import sys
import time

SAFE = __import__("re").compile(r"[^A-Za-z0-9._-]")


def safe_part(name: str) -> str:
  return SAFE.sub("_", name)[:200]


def read_allow(path: str) -> list:
  """保留注释行与顺序，方便人肉维护。"""
  try:
    with open(path, "r", encoding="utf-8") as f:
      return f.read().splitlines()
  except FileNotFoundError:
    return []


def write_allow(path: str, lines: list) -> None:
  os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
  tmp = path + ".tmp"
  with open(tmp, "w", encoding="utf-8") as f:
    f.write("\n".join(lines).rstrip("\n") + "\n")
  os.replace(tmp, path)


def ids_of(lines: list) -> list:
  return [ln.split("#", 1)[0].strip() for ln in lines if ln.split("#", 1)[0].strip()]


def cmd_list(path: str) -> int:
  lines = read_allow(path)
  ids = ids_of(lines)
  notes = {}
  for ln in lines:
    body, _, comment = ln.partition("#")
    if body.strip() and comment.strip():
      notes[body.strip()] = comment.strip()
  if not ids:
    print(f"（{path} 里没有设备 —— 白名单为空时后端默认拒绝所有人）")
    return 0
  print(f"{len(ids)} 个白名单设备（{path}）：")
  for d in ids:
    print(f"  {d}" + (f"   # {notes[d]}" if d in notes else ""))
  return 0


def cmd_add(path: str, dongle: str, note: str) -> int:
  dongle = safe_part(dongle)
  lines = read_allow(path)
  if dongle in ids_of(lines):
    print(f"已存在：{dongle}（未改动）")
    return 0
  lines.append(dongle + (f"   # {note}" if note else ""))
  write_allow(path, lines)
  print(f"已加入白名单：{dongle}")
  print("设备端下次启动/点上传时会自动注册拿到 token。")
  return 0


def cmd_remove(path: str, dongle: str) -> int:
  dongle = safe_part(dongle)
  lines = read_allow(path)
  kept = [ln for ln in lines if ln.split("#", 1)[0].strip() != dongle]
  if len(kept) == len(lines):
    print(f"不在白名单里：{dongle}")
    return 1
  write_allow(path, kept)
  print(f"已移出白名单：{dongle}（已签发的 token 仍有效，必要时用 revoke）")
  return 0


def _tokens_path(data: str) -> str:
  return os.path.join(data, "_state", "tokens.json")


def cmd_revoke(data: str, dongle: str) -> int:
  dongle = safe_part(dongle)
  path = _tokens_path(data)
  try:
    with open(path, "r", encoding="utf-8") as f:
      tokens = json.load(f)
  except (OSError, ValueError):
    print(f"读不到 {path}")
    return 1
  if dongle not in tokens:
    print(f"这个设备没注册过：{dongle}")
    return 1
  tokens.pop(dongle)
  tmp = path + ".tmp"
  with open(tmp, "w", encoding="utf-8") as f:
    json.dump(tokens, f, ensure_ascii=False, indent=1, sort_keys=True)
  os.replace(tmp, path)
  os.chmod(path, 0o600)
  print(f"已吊销 token：{dongle}")
  return 0


def cmd_stats(data: str, quota_mb: int) -> int:
  if not os.path.isdir(data):
    print(f"没有这个目录：{data}")
    return 1
  rows = []
  for dev in sorted(os.listdir(data)):
    root = os.path.join(data, dev)
    if dev.startswith("_") or not os.path.isdir(root):
      continue
    size = count = 0
    newest = 0.0
    for name in os.listdir(root):
      path = os.path.join(root, name)
      if not os.path.isfile(path):
        continue
      st = os.stat(path)
      size += st.st_size
      newest = max(newest, st.st_mtime)
      if not name.endswith(".part"):
        count += 1
    rows.append((dev, count, size, newest))
  if not rows:
    print("还没有任何设备上传。")
    return 0
  print(f"{'设备':<24} {'文件':>6} {'占用':>10} {'配额':>8}  最后上传")
  for dev, count, size, newest in rows:
    pct = 100.0 * size / (quota_mb * 1024 * 1024) if quota_mb else 0
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(newest)) if newest else "-"
    print(f"{dev:<24} {count:>6} {size / 1024 / 1024:>9.1f}M {pct:>7.0f}%  {when}")
  total = sum(r[2] for r in rows)
  print(f"\n合计 {len(rows)} 个设备，{total / 1024 / 1024:.1f} MB")
  return 0


def cmd_prune(data: str, days: int, quota_mb: int) -> int:
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  import epl_backend
  epl_backend.CONFIG.update({"dir": data, "quota_bytes": quota_mb * 1024 * 1024,
                             "retention_days": days})
  removed = 0
  for dev in sorted(os.listdir(data)) if os.path.isdir(data) else []:
    if dev.startswith("_"):
      continue
    removed += epl_backend.prune_device(dev)
  print(f"已清理 {removed / 1024 / 1024:.1f} MB")
  return 0


def main() -> int:
  ap = argparse.ArgumentParser(description="EasyPilot 日志后端管理")
  ap.add_argument("--allowlist", default="/etc/epl-log/allowlist", help="白名单文件路径")
  ap.add_argument("--data", default="/var/lib/epl-logs", help="存储根目录")
  ap.add_argument("--quota-mb", type=int, default=4096)
  sub = ap.add_subparsers(dest="cmd", required=True)

  sub.add_parser("list", help="列白名单")
  p_add = sub.add_parser("add", help="加入白名单")
  p_add.add_argument("dongle_id")
  p_add.add_argument("--note", default="")
  p_rm = sub.add_parser("remove", help="移出白名单")
  p_rm.add_argument("dongle_id")
  p_rv = sub.add_parser("revoke", help="吊销已签发的 token")
  p_rv.add_argument("dongle_id")
  sub.add_parser("stats", help="看各设备用量")
  p_pr = sub.add_parser("prune", help="按保留期与配额清理")
  p_pr.add_argument("--days", type=int, default=30)

  a = ap.parse_args()
  if a.cmd == "list":
    return cmd_list(a.allowlist)
  if a.cmd == "add":
    return cmd_add(a.allowlist, a.dongle_id, a.note)
  if a.cmd == "remove":
    return cmd_remove(a.allowlist, a.dongle_id)
  if a.cmd == "revoke":
    return cmd_revoke(a.data, a.dongle_id)
  if a.cmd == "stats":
    return cmd_stats(a.data, a.quota_mb)
  if a.cmd == "prune":
    return cmd_prune(a.data, a.days, a.quota_mb)
  return 2


if __name__ == "__main__":
  sys.exit(main())
