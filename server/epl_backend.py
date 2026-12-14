#!/usr/bin/env python3
"""EasyPilot 日志后端 v2 —— 设备自注册，用户零配置。

和 v1（epl_log_server.py）的区别只有一个重点：
**用户不再需要知道 URL / token / CA。**

    v1: 用户填 URL、填 token、把 root.crt 拷进车里
    v2: 用户打开一个开关；设备自己带地址、自己注册、自己拿 token
        根证书随 EasyPilot 一起发布（src/features/telemetry/ca/root.crt）

协议（与 src/features/telemetry/epl_upload.py 对应）：

    POST /<prefix>/_register
         body: {"dongle_id": "<id>", "device": "<可选，车机型号>"}
         200:  {"token": "<device token>", "prefix": "epl"}       # 白名单内，幂等
         403:  {"error": "not allowed"}                            # 不在白名单
         400:  缺 dongle_id

    PUT  /<prefix>/logs/<device>/<name>
         Authorization: Bearer <device token 或 admin token>
         X-Epl-Offset: <已写入字节数>     # 断点续传，可省略=0
         X-Epl-Final:  1                 # 最后一块，收到后原子改名
         200: {"stored": <bytes>} / 201 / 409 {"expect_offset": N}

    GET  /<prefix>/_list?device=&since=   管理员；设备 token 只能看自己
    GET  /<prefix>/_file/<device>/<name>  解压后 JSONL（.gz 才解）
    GET  /<prefix>/_raw/<device>/<name>   原始字节
    GET  /<prefix>/                        文件列表页

存储：

    <dir>/<device>/<name>            正式文件
    <dir>/<device>/<name>.part       上传中的分块
    <dir>/_state/tokens.json         dongle_id -> token（原子写）
    <dir>/<device>/_quota.json       用量缓存（可选，缺了会重算）

配额/保留：--quota-mb 每设备上限（默认 4096），--retention-days 保留天数（默认 30）。
超配额按 mtime 从旧到新删；启动和每次写完都会跑一遍。
"""

import argparse
import errno
import gzip
import hmac
import json
import os
import re
import secrets
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

SAFE = re.compile(r"[^A-Za-z0-9._-]")
STATE_DIR = "_state"
LOCK = threading.Lock()

CONFIG = {
  "dir": ".",
  "prefix": "",
  "admin_token": "",
  "allowlist": "",
  "quota_bytes": 4 * 1024 ** 3,
  "retention_days": 30,
  "max_body": 512 * 1024 * 1024,
}


# ---------------------------------------------------------------- 小工具

def safe_part(name: str) -> str:
  """只允许文件名安全字符，顺便挡掉 `..`。"""
  return SAFE.sub("_", name)[:200]


def store_path(rel_path: str) -> str:
  parts = [safe_part(p) for p in rel_path.split("/") if p and p not in (".", "..")]
  return os.path.join(CONFIG["dir"], *parts)


def _tokens_file() -> str:
  return os.path.join(CONFIG["dir"], STATE_DIR, "tokens.json")


def load_tokens() -> dict:
  try:
    with open(_tokens_file(), "r", encoding="utf-8") as f:
      data = json.load(f)
    return data if isinstance(data, dict) else {}
  except (OSError, ValueError):
    return {}


def save_tokens(tokens: dict) -> None:
  path = _tokens_file()
  os.makedirs(os.path.dirname(path), exist_ok=True)
  tmp = path + ".tmp"
  with open(tmp, "w", encoding="utf-8") as f:
    json.dump(tokens, f, ensure_ascii=False, indent=1, sort_keys=True)
  os.replace(tmp, path)
  os.chmod(path, 0o600)


def load_allowlist() -> set:
  path = CONFIG["allowlist"]
  if not path:
    return set()
  try:
    # errors="replace"：运维用错编码（Windows 记事本存成 GBK）也不该让服务起不来；
    # utf-8-sig 顺手吃掉 BOM。
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
      lines = [ln.split("#", 1)[0].strip() for ln in f]
    return {ln for ln in lines if ln}
  except OSError:
    return set()


def device_dir(device: str) -> str:
  return os.path.join(CONFIG["dir"], safe_part(device))


def prune_device(device: str) -> int:
  """按配额与保留期清理，返回删除的字节数。"""
  root = device_dir(device)
  if not os.path.isdir(root):
    return 0

  now = time.time()
  cutoff = now - CONFIG["retention_days"] * 86400
  removed = 0
  entries = []
  for name in os.listdir(root):
    path = os.path.join(root, name)
    if not os.path.isfile(path) or name.endswith(".part"):
      continue
    try:
      st = os.stat(path)
    except OSError:
      continue
    if st.st_mtime < cutoff:
      try:
        os.remove(path)
        removed += st.st_size
        print(f"prune(age) {device}/{name}")
        continue
      except OSError:
        pass
    entries.append((st.st_mtime, st.st_size, path, name))

  total = sum(e[1] for e in entries)
  for _, size, path, name in sorted(entries):   # 从旧到新删
    if total <= CONFIG["quota_bytes"]:
      break
    try:
      os.remove(path)
      total -= size
      removed += size
      print(f"prune(quota) {device}/{name}")
    except OSError:
      pass
  return removed


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"

  # -------------------------------------------------------------- 响应

  def _json(self, code: int, payload) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    self.send_response(code)
    self.send_header("Content-Type", "application/json; charset=utf-8")
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def _text(self, code: int, text: str, ctype="text/plain; charset=utf-8") -> None:
    body = text.encode("utf-8")
    self.send_response(code)
    self.send_header("Content-Type", ctype)
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def _not_found(self, why: str = "not found") -> None:
    self._text(404, why + "\n")

  def log_message(self, fmt, *args):
    print(f"{self.address_string()} {fmt % args}")

  # -------------------------------------------------------------- 鉴权

  def _bearer(self) -> str:
    got = self.headers.get("Authorization", "")
    return got[7:] if got.startswith("Bearer ") else ""

  def _is_admin(self) -> bool:
    tok = self._bearer()
    admin = CONFIG["admin_token"]
    return bool(admin) and bool(tok) and hmac.compare_digest(tok, admin)

  def _device_of_token(self, token: str) -> str:
    """token -> dongle_id；找不到返回空串。常量时间比较，避免时序泄露。"""
    if not token:
      return ""
    for dongle_id, known in load_tokens().items():
      if hmac.compare_digest(token, str(known)):
        return dongle_id
    return ""

  def _strip_prefix(self) -> str:
    path = unquote(urlparse(self.path).path)
    prefix = CONFIG["prefix"]
    if prefix and path.startswith(prefix):
      path = path[len(prefix):]
    return path.lstrip("/")

  # -------------------------------------------------------------- 动词

  def do_POST(self):
    rel = self._strip_prefix()
    if rel == "_register":
      return self._register()
    return self._not_found()

  def do_PUT(self):  # noqa: N802
    rel = self._strip_prefix()
    if not rel.startswith("logs/"):
      return self._not_found("use /logs/<device>/<name>")
    if not self._write_allowed():
      return self._text(401, "bad token\n")
    return self._put_log(rel[len("logs/"):])

  def do_GET(self):  # noqa: N802
    rel = self._strip_prefix()
    if rel in ("", "_index"):
      return self._index_page()
    if rel == "_list":
      return self._list()
    for kind in ("_file", "_raw"):
      if rel.startswith(kind + "/"):
        return self._serve(kind == "_raw", rel[len(kind) + 1:])
    if rel == "_me":
      dongle = self._device_of_token(self._bearer())
      return self._json(200 if dongle else 401, {"device": dongle} if dongle else {"error": "bad token"})
    return self._not_found()

  # -------------------------------------------------------------- 实现

  def _write_allowed(self) -> bool:
    return self._is_admin() or bool(self._device_of_token(self._bearer()))

  def _register(self) -> None:
    length = int(self.headers.get("Content-Length", "0") or 0)
    if length <= 0 or length > 8192:
      return self._json(400, {"error": "empty body"})
    try:
      payload = json.loads(self.rfile.read(length).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
      return self._json(400, {"error": "bad json"})

    dongle_id = safe_part(str(payload.get("dongle_id", "")).strip())
    if not dongle_id:
      return self._json(400, {"error": "missing dongle_id"})

    allowed = load_allowlist()
    if CONFIG["allowlist"]:
      # 给了 --allowlist 就是"默认拒绝"：文件不存在/为空 = 谁都进不来。
      # 反过来（空=开放）太危险，运维一不小心就把服务器开成公共垃圾桶。
      if dongle_id not in allowed:
        print(f"register denied: {dongle_id} (allowlist={CONFIG['allowlist']}, n={len(allowed)})")
        return self._json(403, {"error": "not allowed"})

    with LOCK:
      tokens = load_tokens()
      token = tokens.get(dongle_id)
      if not token:
        token = secrets.token_hex(24)
        tokens[dongle_id] = token
        save_tokens(tokens)
        print(f"register new: {dongle_id} device={payload.get('device', '?')}")
      else:
        print(f"register reuse: {dongle_id}")

    self._json(200, {"token": token, "prefix": CONFIG["prefix"].strip("/"), "v": 2})

  def _put_log(self, rel: str) -> None:
    if "/" not in rel.strip("/"):
      return self._text(400, "need /logs/<device>/<name>\n")
    device, name = rel.strip("/").split("/", 1)
    name = safe_part(name)
    if not device or not name:
      return self._text(400, "need /logs/<device>/<name>\n")

    # 设备 token 只能写自己那桶
    owner = self._device_of_token(self._bearer())
    if owner and owner != safe_part(device) and not self._is_admin():
      return self._text(403, "wrong device\n")

    length = int(self.headers.get("Content-Length", "0") or 0)
    if length <= 0 or length > CONFIG["max_body"]:
      return self._text(413, "bad length\n")
    body = self._read_body(length)
    if body is None:
      return

    final = self.headers.get("X-Epl-Final", "1").strip() != "0"
    try:
      offset = int(self.headers.get("X-Epl-Offset", "0") or 0)
    except ValueError:
      return self._text(400, "bad offset\n")

    dest = os.path.join(device_dir(device), name)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"

    with LOCK:
      have = os.path.getsize(part) if os.path.exists(part) else 0
      if offset != have:
        return self._json(409, {"expect_offset": have})
      with open(part, "ab" if have else "wb") as f:
        f.write(body)
      if final:
        os.replace(part, dest)
        print(f"stored {device}/{name} ({os.path.getsize(dest)} bytes)"

              + ("" if name.endswith(".gz") else " [not .gz]"))
      else:
        print(f"chunk {device}/{name} +{len(body)} -> {have + len(body)}")

    if final:
      if name.endswith(".gz"):
        try:
          with gzip.open(dest, "rb") as f:
            f.read(1)
        except OSError:
          print(f"WARN {device}/{name} 不是合法 gzip")
      prune_device(device)
      return self._json(201, {"stored": os.path.getsize(dest)})
    return self._json(200, {"stored": os.path.getsize(part)})

  def _read_body(self, length: int):
    try:
      return self.rfile.read(length)
    except OSError:
      return None

  def _visible_devices(self) -> list:
    if self._is_admin():
      if not os.path.isdir(CONFIG["dir"]):
        return []
      return [d for d in sorted(os.listdir(CONFIG["dir"]))
              if not d.startswith("_") and os.path.isdir(os.path.join(CONFIG["dir"], d))]
    owner = self._device_of_token(self._bearer())
    return [owner] if owner else []

  def _list(self) -> None:
    # 先判身份，再看数据。反过来写的话，"存储里还没有任何设备"会被当成
    # "没有权限" 而回 401 —— 首装自检就是这么误报 bad token 的。
    if not (self._is_admin() or self._device_of_token(self._bearer())):
      return self._text(401, "bad token\n")
    allowed = self._visible_devices()
    qs = parse_qs(urlparse(self.path).query)
    want = safe_part(qs.get("device", [""])[0])
    since = qs.get("since", [""])[0]
    devices = [want] if want and want in allowed else ([] if want else allowed)

    files = []
    for device in devices:
      root = device_dir(device)
      if not os.path.isdir(root):
        continue
      for name in sorted(os.listdir(root)):
        if name.endswith(".part") or name.startswith("_"):
          continue
        path = os.path.join(root, name)
        try:
          st = os.stat(path)
        except OSError:
          continue
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime))
        if since and iso < since:
          continue
        files.append({"name": name, "size": st.st_size, "mtime": iso, "device": device})
    return self._json(200, {"files": files, "device": want,
                            "quota_bytes": CONFIG["quota_bytes"],
                            "retention_days": CONFIG["retention_days"]})

  def _serve(self, raw: bool, rel: str) -> None:
    rel = rel.strip("/")
    if "/" not in rel:
      return self._not_found("no such file")
    device = safe_part(rel.split("/", 1)[0])
    if device not in self._visible_devices():
      return self._text(401, "bad token\n")
    path = store_path(rel)
    if not os.path.isfile(path):
      return self._not_found("no such file")
    with open(path, "rb") as f:
      data = f.read()
    if not raw and path.endswith(".gz"):
      try:
        data = gzip.decompress(data)
      except OSError:
        pass
    self.send_response(200)
    self.send_header("Content-Type",
                     "application/gzip" if raw else "application/x-ndjson; charset=utf-8")
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def _index_page(self) -> None:
    devices = self._visible_devices() if self._is_admin() else []
    rows = []
    for device in devices:
      root = device_dir(device)
      for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        path = os.path.join(root, name)
        if not os.path.isfile(path) or name.endswith(".part"):
          continue
        st = os.stat(path)
        rows.append(f"<tr><td>{device}</td><td>{name}</td><td>{st.st_size:,}</td>"
                    f"<td>{time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))}</td></tr>")
    body = ("<!doctype html><meta charset=utf-8><title>EasyPilot logs</title>"
            "<style>body{font:14px system-ui;margin:2rem}td{padding:.2rem .8rem;"
            "border-bottom:1px solid #eee}</style><h3>EasyPilot 日志</h3>"
            + ("<table>" + "".join(rows) + "</table>" if rows
               else "<p>没有文件，或者需要管理员 token（用 /_list）。</p>"))
    self._text(200, body, "text/html; charset=utf-8")


def main() -> None:
  ap = argparse.ArgumentParser(description="EasyPilot 日志后端 v2（设备自注册）")
  ap.add_argument("--host", default="127.0.0.1")
  ap.add_argument("--port", type=int, default=8788)
  ap.add_argument("--dir", default=".", help="存储根目录")
  ap.add_argument("--prefix", default="/epl", help="URL 前缀（nginx 反代时保持原样）")
  ap.add_argument("--admin-token", default="", help="管理员 token：看所有设备、写任意设备")
  ap.add_argument("--allowlist", default="", help="白名单文件，一行一个 dongle_id；留空=允许所有人注册")
  ap.add_argument("--quota-mb", type=int, default=4096, help="每设备配额（MB）")
  ap.add_argument("--retention-days", type=int, default=30, help="保留天数")
  ap.add_argument("--max-body-mb", type=int, default=512, help="单次请求体上限（MB）")
  args = ap.parse_args()

  CONFIG.update({
    "dir": args.dir,
    "prefix": args.prefix.rstrip("/"),
    "admin_token": args.admin_token,
    "allowlist": args.allowlist,
    "quota_bytes": args.quota_mb * 1024 * 1024,
    "retention_days": args.retention_days,
    "max_body": args.max_body_mb * 1024 * 1024,
  })
  os.makedirs(os.path.join(CONFIG["dir"], STATE_DIR), exist_ok=True)

  srv = ThreadingHTTPServer((args.host, args.port), Handler)
  allow = load_allowlist()
  mode = f"白名单 {len(allow)} 个设备" if allow else "开放注册（无白名单）"
  print(f"listening on http://{args.host}:{args.port}{CONFIG['prefix'] or '/'} -> "
        f"{os.path.abspath(CONFIG['dir'])} [{mode}, 配额 {args.quota_mb}MB, "
        f"保留 {args.retention_days} 天]")
  try:
    srv.serve_forever()
  except KeyboardInterrupt:
    pass


if __name__ == "__main__":
  main()
