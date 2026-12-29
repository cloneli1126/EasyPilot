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

模型发布（公开只读，设备下载模型不需要 token；见 docs/25）：

    GET  /<prefix>/models.json            模型列表（<models_dir>/models.json）
    GET  /<prefix>/models/<id>/<file>     模型文件，支持单段 Range 断点续传

    更新发布（公开只读，设备在线更新不需要 token；见 docs/42）：

    GET  /<prefix>/updates/latest.json    最新补丁清单（<updates_dir>/latest.json）
    GET  /<prefix>/updates/files/<version>/<path>  补丁文件，支持单段 Range 续传

存储：

    <dir>/<device>/<name>            正式文件
    <dir>/<device>/<name>.part       上传中的分块
    <dir>/_state/tokens.json         dongle_id -> token（原子写）
    <dir>/<device>/_quota.json       用量缓存（可选，缺了会重算）
    <models_dir>/models.json         模型列表（默认 <dir>/_models）
    <models_dir>/models/<id>/<file>  模型文件
    <updates_dir>/latest.json        最新补丁清单（默认 <dir>/_updates）
    <updates_dir>/files/<version>/... 补丁文件

配额/保留：--quota-mb 每设备上限（默认 4096），--retention-days 保留天数（默认 30）。
超配额按 mtime 从旧到新删；启动和每次写完都会跑一遍。
"""

import argparse
import errno
import gzip
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

try:                                  # 复用白名单读写，别写第二份
  import epl_admin
except ImportError:                   # 单文件运行时的退化路径
  epl_admin = None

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
  # 模型发布目录：<models_dir>/models.json + <models_dir>/models/<id>/<file>。
  # 留空 = <dir>/_models（下划线开头，不会被当成设备目录）。
  "models_dir": "",
  # 补丁发布目录：<updates_dir>/latest.json + <updates_dir>/files/<version>/<path>。
  # 留空 = <dir>/_updates（下划线开头，不会被当成设备目录）。
  "updates_dir": "",
}

MODEL_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
UPDATE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
UPDATE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_@+-][A-Za-z0-9._@+-]{0,127}$")


# ---------------------------------------------------------------- 小工具

def safe_part(name: str) -> str:
  """只允许文件名安全字符，顺便挡掉 `..`。"""
  return SAFE.sub("_", name)[:200]


def store_path(rel_path: str) -> str:
  parts = [safe_part(p) for p in rel_path.split("/") if p and p not in (".", "..")]
  return os.path.join(CONFIG["dir"], *parts)


def models_root() -> str:
  return CONFIG["models_dir"] or os.path.join(CONFIG["dir"], "_models")


def updates_root() -> str:
  return CONFIG["updates_dir"] or os.path.join(CONFIG["dir"], "_updates")


def model_file_path(rel: str) -> str | None:
  """把 `models/<id>/<file>` 映射到磁盘路径；任何不合法形状/越界都返回 None。

  只接受恰好两段、每段都过 MODEL_PART_RE 的相对路径，所以 `..`、斜杠、空段
  和隐藏文件（`.` 开头）都进不来；最后再用 realpath 兜一层符号链接。
  """
  parts = rel.strip("/").split("/")
  if len(parts) != 2 or not all(MODEL_PART_RE.match(p) for p in parts):
    return None
  base = os.path.realpath(os.path.join(models_root(), "models"))
  path = os.path.realpath(os.path.join(base, parts[0], parts[1]))
  try:
    if os.path.commonpath([base, path]) != base or path == base:
      return None
  except ValueError:
    return None
  return path


def update_file_path(rel: str) -> str | None:
  """把 `files/<version>/<path...>` 映射到补丁目录；越界/隐藏/非法段都返回 None。"""
  parts = rel.strip("/").split("/")
  if len(parts) < 3 or parts[0] != "files":
    return None
  version = parts[1]
  paths = parts[2:]
  if not UPDATE_VERSION_RE.match(version):
    return None
  if any((not p) or p.startswith(".") or (not UPDATE_SEGMENT_RE.match(p)) for p in paths):
    return None
  base = os.path.realpath(os.path.join(updates_root(), "files", version))
  path = os.path.realpath(os.path.join(base, *paths))
  try:
    if os.path.commonpath([base, path]) != base or path == base:
      return None
  except ValueError:
    return None
  return path


def parse_range(header: str, size: int):
  """解析单段 `Range: bytes=...`，返回闭区间 (start, end)；不合法/越界返回 None。"""
  if not header or not header.lower().startswith("bytes="):
    return None
  spec = header[6:].strip()
  if "," in spec or "-" not in spec:
    return None
  first, _, last = spec.partition("-")
  first, last = first.strip(), last.strip()
  try:
    if first == "":
      # bytes=-N：最后 N 个字节
      if not last:
        return None
      n = int(last)
      if n <= 0 or size <= 0:
        return None
      return max(0, size - n), size - 1
    start = int(first)
    end = size - 1 if last == "" else int(last)
  except ValueError:
    return None
  if start < 0 or end < start or start >= size:
    return None
  return start, min(end, size - 1)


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


# ---------------------------------------------------------------- 管理员账号

DEFAULT_USER = "admin"
DEFAULT_PASS = "admin123"
PBKDF2_ITER = 200_000
SESSION_TTL = 7 * 24 * 3600
SESSIONS = {}          # sid -> (user, expires_at)
LOGIN_FAILS = {}       # ip -> [失败次数, 解锁时间]
MAX_FAILS = 5
LOCKOUT_SECS = 60


def _auth_file() -> str:
  return os.path.join(CONFIG["dir"], STATE_DIR, "admin.json")


def _hash_pass(password: str, salt: str, iterations: int) -> str:
  dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                           bytes.fromhex(salt), iterations)
  return dk.hex()


def load_auth() -> dict:
  """读管理员账号；文件不存在或损坏返回 {}。"""
  try:
    with open(_auth_file(), "r", encoding="utf-8") as f:
      data = json.load(f)
    if data.get("user") and data.get("salt") and data.get("hash"):
      return data
  except (OSError, ValueError):
    pass
  return {}


def save_auth(user: str, password: str) -> dict:
  salt = secrets.token_hex(16)
  rec = {"user": user, "salt": salt,
         "hash": _hash_pass(password, salt, PBKDF2_ITER),
         "iter": PBKDF2_ITER, "updated": int(time.time())}
  path = _auth_file()
  os.makedirs(os.path.dirname(path), exist_ok=True)
  tmp = path + ".tmp"
  with open(tmp, "w", encoding="utf-8") as f:
    json.dump(rec, f, ensure_ascii=False, indent=1)
    f.flush()
    os.fsync(f.fileno())
  os.chmod(tmp, 0o600)
  os.replace(tmp, path)
  return rec


def ensure_auth() -> None:
  """首次启动落一个默认账号 admin/admin123，之后绝不覆盖。"""
  with LOCK:
    if load_auth():
      return
    save_auth(DEFAULT_USER, DEFAULT_PASS)
  print("!! 已创建默认管理员 admin / admin123 —— 登录后台后请立刻改密码")


def check_password(user: str, password: str) -> bool:
  rec = load_auth()
  if not rec:
    return False
  if not hmac.compare_digest((user or "").strip(), str(rec["user"])):
    return False
  got = _hash_pass(password, rec["salt"], int(rec.get("iter", PBKDF2_ITER)))
  return hmac.compare_digest(got, rec["hash"])


def using_default_password() -> bool:
  return check_password(DEFAULT_USER, DEFAULT_PASS)


def new_session(user: str) -> str:
  sid = secrets.token_urlsafe(32)
  with LOCK:
    now = time.time()
    for key, (_, exp) in list(SESSIONS.items()):
      if exp < now:
        SESSIONS.pop(key, None)
    SESSIONS[sid] = (user, now + SESSION_TTL)
  return sid


def session_user(sid: str) -> str:
  if not sid:
    return ""
  with LOCK:
    rec = SESSIONS.get(sid)
    if not rec:
      return ""
    user, exp = rec
    if exp < time.time():
      SESSIONS.pop(sid, None)
      return ""
    return user


def drop_session(sid: str) -> None:
  with LOCK:
    SESSIONS.pop(sid or "", None)


def drop_other_sessions(keep: str) -> None:
  with LOCK:
    for key in list(SESSIONS):
      if key != keep:
        SESSIONS.pop(key, None)


def login_locked_for(ip: str) -> int:
  """还要等多少秒才能再试；0 = 没被锁。"""
  rec = LOGIN_FAILS.get(ip)
  if not rec:
    return 0
  left = int(rec[1] - time.time())
  return left if left > 0 else 0


def note_login_fail(ip: str) -> None:
  with LOCK:
    count, until = LOGIN_FAILS.get(ip, [0, 0.0])
    if until > time.time():
      return
    count += 1
    if count >= MAX_FAILS:
      LOGIN_FAILS[ip] = [0, time.time() + LOCKOUT_SECS]
    else:
      LOGIN_FAILS[ip] = [count, 0.0]


def clear_login_fail(ip: str) -> None:
  with LOCK:
    LOGIN_FAILS.pop(ip, None)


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

  def _admin_cookie(self) -> str:
    raw = self.headers.get("Cookie", "")
    for item in raw.split(";"):
      key, _, val = item.strip().partition("=")
      if key == "epl_admin":
        return val.strip()
    return ""

  def _admin_ok(self) -> bool:
    """两把钥匙：Authorization: Bearer <EPL_TOKEN>（脚本/应急），

    或者浏览器会话 cookie（登录账号密码换来的 sid）。
    """
    if self._is_admin():
      return True
    return bool(session_user(self._admin_cookie()))

  def _admin_user(self) -> str:
    if self._is_admin():
      return "token"
    return session_user(self._admin_cookie())

  def _client_ip(self) -> str:
    """nginx 反代时 socket 对端永远是 127.0.0.1，只能靠 X-Real-IP 区分来源。

    nginx 那边是 `proxy_set_header X-Real-IP $remote_addr`（覆盖写），
    客户端自带的同名头会被冲掉，可以信。后端只监听回环，伪造无从下手。
    """
    real = (self.headers.get("X-Real-IP") or "").strip()
    if real:
      return real[:64]
    return self.client_address[0] if self.client_address else "?"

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
    if rel == "_admin":
      return self._admin_post()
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
    if rel == "_admin":
      if not self._admin_ok():
        return self._login_page()
      return self._admin_page()
    if rel == "_list":
      return self._list()
    for kind in ("_file", "_raw"):
      if rel.startswith(kind + "/"):
        return self._serve(kind == "_raw", rel[len(kind) + 1:])
    if rel == "_me":
      dongle = self._device_of_token(self._bearer())
      return self._json(200 if dongle else 401, {"device": dongle} if dongle else {"error": "bad token"})
    # 模型发布目录是公开只读的：设备下载模型不带 token
    if rel == "models.json":
      return self._serve_models_catalog()
    if rel.startswith("models/"):
      return self._serve_model_file(rel[len("models/"):])
    # 更新补丁同样公开只读：设备拉清单/下载补丁不带 token
    if rel == "updates/latest.json":
      return self._serve_updates_manifest()
    if rel.startswith("updates/files/"):
      return self._serve_update_file(rel[len("updates/"):])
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

  # -------------------------------------------------------------- 模型发布

  def _serve_models_catalog(self) -> None:
    path = os.path.join(models_root(), "models.json")
    if not os.path.isfile(path):
      return self._not_found("no models catalog")
    self._serve_file(path, "application/json; charset=utf-8", allow_range=False)

  def _serve_model_file(self, rel: str) -> None:
    path = model_file_path(rel)
    if path is None:
      return self._not_found("no such model file")
    if not os.path.isfile(path):
      return self._not_found("no such model file")
    self._serve_file(path, "application/octet-stream", allow_range=True)

  # -------------------------------------------------------------- 更新补丁

  def _serve_updates_manifest(self) -> None:
    path = os.path.join(updates_root(), "latest.json")
    if not os.path.isfile(path):
      return self._not_found("no update manifest")
    self._serve_file(path, "application/json; charset=utf-8", allow_range=False)

  def _serve_update_file(self, rel: str) -> None:
    path = update_file_path(rel)
    if path is None or not os.path.isfile(path):
      return self._not_found("no such update file")
    self._serve_file(path, "application/octet-stream", allow_range=True)

  def _serve_file(self, path: str, ctype: str, allow_range: bool = True) -> None:
    """发文件，支持单段 Range（设备断点续传用 `Range: bytes=N-`）。"""
    try:
      size = os.path.getsize(path)
    except OSError:
      return self._not_found("no such file")

    start, end, status = 0, max(0, size - 1), 200
    rng = (self.headers.get("Range") or "").strip()
    if allow_range and rng.lower().startswith("bytes="):
      parsed = parse_range(rng, size)
      if parsed is None:
        self.send_response(416)
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return
      start, end = parsed
      status = 206

    length = max(0, end - start + 1) if size > 0 else 0
    self.send_response(status)
    self.send_header("Content-Type", ctype)
    if allow_range:
      self.send_header("Accept-Ranges", "bytes")
    if status == 206:
      self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    self.send_header("Content-Length", str(length))
    self.end_headers()
    if length <= 0:
      return
    try:
      with open(path, "rb") as f:
        f.seek(start)
        remaining = length
        while remaining > 0:
          block = f.read(min(64 * 1024, remaining))
          if not block:
            break
          self.wfile.write(block)
          remaining -= len(block)
    except (BrokenPipeError, ConnectionResetError):
      pass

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

  # -------------------------------------------------------------- 管理后台

  def _redirect(self, where: str) -> None:
    self.send_response(303)
    self.send_header("Location", where)
    self.send_header("Content-Length", "0")
    self.end_headers()

  def _admin_url(self, msg: str = "", err: str = "") -> str:
    base = (CONFIG["prefix"] or "") + "/_admin"
    qs = []
    if msg:
      qs.append("msg=" + quote(msg))
    if err:
      qs.append("err=" + quote(err))
    return base + ("?" + "&".join(qs) if qs else "")

  def _admin_post(self) -> None:
    length = int(self.headers.get("Content-Length", "0") or 0)
    if length <= 0 or length > 65536:
      return self._text(400, "bad form\n")
    try:
      form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
    except Exception:
      return self._text(400, "bad form\n")

    def field(key: str) -> str:
      return (form.get(key) or [""])[0].strip()

    ip = self._client_ip()

    # ------------------------------------------------------------ 登录
    if field("username") or field("password") or field("token"):
      left = login_locked_for(ip)
      if left:
        return self._login_page(err=f"失败次数太多，{left} 秒后再试")
      # 应急/脚本通道：直接给管理员 token 也算登录（忘记密码时用）
      if not field("username") and not field("password"):
        if CONFIG["admin_token"] and hmac.compare_digest(field("token"), CONFIG["admin_token"]):
          return self._login_success("token", ip)
        return self._login_page(err="token 不对")
      if check_password(field("username"), field("password")):
        return self._login_success(field("username"), ip)
      note_login_fail(ip)
      return self._login_page(err="用户名或密码不对", username=field("username"))

    if not self._admin_ok():
      return self._login_page(err="请先登录")

    action = field("action")
    dongle = field("dongle_id")

    if action == "logout":
      drop_session(self._admin_cookie())
      self.send_response(303)
      self.send_header("Location", self._admin_url(msg="已退出"))
      self.send_header("Set-Cookie", f"epl_admin=; Path={CONFIG['prefix'] or '/'}; "
                                     "Max-Age=0; HttpOnly; SameSite=Strict")
      self.send_header("Content-Length", "0")
      self.end_headers()
      return

    if action == "passwd":
      rec = load_auth()
      if not rec:
        return self._redirect(self._admin_url(err="管理员账号未初始化"))
      left = login_locked_for(ip)
      if left:
        return self._redirect(self._admin_url(err=f"失败次数太多，{left} 秒后再试"))
      if not check_password(rec["user"], field("old")):
        note_login_fail(ip)
        return self._redirect(self._admin_url(err="当前密码不对"))
      clear_login_fail(ip)
      new1, new2 = field("new1"), field("new2")
      if len(new1) < 8:
        return self._redirect(self._admin_url(err="新密码至少 8 位"))
      if new1 != new2:
        return self._redirect(self._admin_url(err="两次输入的新密码不一致"))
      if new1 == DEFAULT_PASS:
        return self._redirect(self._admin_url(err="不能用默认密码 admin123"))
      try:
        save_auth(rec["user"], new1)
      except OSError as exc:
        return self._redirect(self._admin_url(err=f"写账号文件失败：{exc}"))
      drop_other_sessions(self._admin_cookie())
      print(f"admin: password changed for {rec['user']}")
      return self._redirect(self._admin_url(msg="密码已更新，其他浏览器/设备需要重新登录"))

    if action in ("add", "remove"):
      if not CONFIG["allowlist"]:
        return self._redirect(self._admin_url(err="未配置 --allowlist，白名单不可用"))
      if not epl_admin:
        return self._redirect(self._admin_url(err="epl_admin.py 不在同目录，无法读写白名单"))
      if not dongle:
        return self._redirect(self._admin_url(err="请填 DongleId"))
      clean = epl_admin.safe_part(dongle)
      if clean != dongle:
        # 静默替换字符会把 ID 写坏，宁可直接拒绝
        return self._redirect(self._admin_url(err=f"DongleId 只能含字母数字和 ._-：{dongle}"))
      try:
        lines = epl_admin.read_allow(CONFIG["allowlist"])
        ids = epl_admin.ids_of(lines)
        if action == "add":
          if clean in ids:
            return self._redirect(self._admin_url(err=f"{clean} 已在白名单里"))
          note = field("note")
          lines.append(clean + (f"   # {note}" if note else ""))
          epl_admin.write_allow(CONFIG["allowlist"], lines)
          print(f"admin: allow {clean}")
          return self._redirect(self._admin_url(
            msg=f"已加入白名单：{clean}（设备下次上传自动注册）"))
        kept = [ln for ln in lines if ln.split("#", 1)[0].strip() != clean]
        if len(kept) == len(lines):
          return self._redirect(self._admin_url(err=f"{clean} 不在白名单里"))
        epl_admin.write_allow(CONFIG["allowlist"], kept)
        print(f"admin: disallow {clean}")
        return self._redirect(self._admin_url(
          msg=f"已移出白名单：{clean}（已签发的 token 仍有效，要立刻断就用「吊销」）"))
      except OSError as exc:
        # 最常见的是 systemd 沙箱只读 / unit 少了 ReadWritePaths
        print(f"admin: write allowlist failed: {exc}")
        return self._redirect(self._admin_url(
          err=f"写白名单失败：{exc}（检查 /etc/epl-log 属主与 unit 的 ReadWritePaths）"))

    if action == "revoke":
      if not dongle:
        return self._redirect(self._admin_url(err="请填 DongleId"))
      with LOCK:
        tokens = load_tokens()
        if dongle not in tokens:
          return self._redirect(self._admin_url(err=f"{dongle} 还没注册过"))
        tokens.pop(dongle)
        save_tokens(tokens)
      print(f"admin: revoke {dongle}")
      return self._redirect(self._admin_url(msg=f"已吊销 {dongle} 的 token"))

    if action == "prune":
      removed = 0
      for device in self._all_devices():
        removed += prune_device(device)
      print(f"admin: prune {removed} bytes")
      return self._redirect(self._admin_url(msg=f"清理完成，释放 {removed / 1024 / 1024:.1f} MB"))

    return self._redirect(self._admin_url(err=f"未知操作：{action or '(空)'}"))

  def _all_devices(self) -> list:
    if not os.path.isdir(CONFIG["dir"]):
      return []
    return [d for d in sorted(os.listdir(CONFIG["dir"]))
            if not d.startswith("_") and os.path.isdir(os.path.join(CONFIG["dir"], d))]

  def _device_usage(self) -> dict:
    """device -> (文件数, 字节, 最后上传时间)"""
    out = {}
    for device in self._all_devices():
      root = device_dir(device)
      count = 0
      size = 0
      newest = 0.0
      for name in os.listdir(root):
        path = os.path.join(root, name)
        if not os.path.isfile(path) or name.endswith(".part"):
          continue
        st = os.stat(path)
        count += 1
        size += st.st_size
        newest = max(newest, st.st_mtime)
      out[device] = (count, size, newest)
    return out

  def _page(self, title: str, body: str, msg: str = "", err: str = "") -> None:
    flash = ""
    if msg:
      flash += f'<div class="msg ok">{html.escape(msg)}</div>'
    if err:
      flash += f'<div class="msg err">{html.escape(err)}</div>'
    doc = f"""<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root{{color-scheme:light dark}}
body{{font:14px/1.6 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:0;padding:2rem;max-width:1080px}}
h1{{font-size:1.25rem;font-weight:600;font-style:normal;letter-spacing:0;margin:0}}
.sub{{opacity:.6;margin:.3rem 0 1.2rem}}
table{{width:100%;border-collapse:collapse;margin:.8rem 0 1.5rem}}
th,td{{text-align:left;padding:.5rem .6rem;border-bottom:1px solid #8884;vertical-align:middle}}
th{{font-weight:600;opacity:.7;font-size:.82rem;text-transform:uppercase;letter-spacing:.03em}}
tr:hover td{{background:#8881}}
input,button{{font:inherit;font-family:system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;padding:.42rem .6rem;border-radius:7px;border:1px solid #8886;background:transparent;color:inherit}}
input{{min-width:12rem}}
button{{cursor:pointer}}
button:hover{{border-color:#888c}}
button.primary{{background:#2563eb;border-color:#2563eb;color:#fff}}
button.danger{{color:#dc2626;border-color:#dc262655}}
form.inline{{display:inline}}
.row{{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap;margin:.6rem 0}}
.tag{{font-size:.75rem;padding:.1rem .45rem;border-radius:999px;background:#8882}}
.tag.ok{{background:#16a34a22;color:#15803d}}
.tag.no{{color:#71717a}}
.msg{{padding:.6rem .85rem;border-radius:8px;margin-bottom:1rem}}
.msg.ok{{background:#16a34a1a;border:1px solid #16a34a55}}
.msg.err{{background:#dc26261a;border:1px solid #dc262655}}
.msg.warn{{background:#f59e0b1a;border:1px solid #f59e0b55}}
details{{margin-top:.6rem}}
summary{{cursor:pointer;padding:.5rem 0;font-weight:600}}
code{{background:#8882;padding:.1rem .35rem;border-radius:5px}}
.muted{{opacity:.55;font-size:.85rem}}
</style>
<body>{flash}{body}</body></html>"""
    self._text(200, doc, "text/html; charset=utf-8")

  def _login_success(self, user: str, ip: str = "") -> None:
    clear_login_fail(ip or "")
    sid = new_session(user)
    self.send_response(303)
    self.send_header("Location", self._admin_url(msg=f"已登录：{user}"))
    self.send_header("Set-Cookie",
                     f"epl_admin={sid}; Path={CONFIG['prefix'] or '/'}; "
                     f"Max-Age={SESSION_TTL}; HttpOnly; SameSite=Strict")
    self.send_header("Content-Length", "0")
    self.end_headers()

  def _login_page(self, err: str = "", username: str = "") -> None:
    body = f"""
<h1>EasyPilot 日志后台</h1>
<div class="sub">登录后可增删白名单、吊销 token、清理配额</div>
<form method="post" action="_admin" class="row">
  <input type="text" name="username" placeholder="用户名"
         value="{html.escape(username)}" autocomplete="username" autofocus>
  <input type="password" name="password" placeholder="密码" autocomplete="current-password">
  <button class="primary" type="submit">登录</button>
</form>
<div class="muted">首次使用：<code>admin</code> / <code>admin123</code>，
登录后在页面底部「修改密码」里换掉。</div>
"""
    self._page("登录 · EasyPilot 日志后台", body, err=err)

  def _admin_page(self) -> None:
    qs = parse_qs(urlparse(self.path).query)
    msg = (qs.get("msg") or [""])[0]
    err = (qs.get("err") or [""])[0]

    allow_ids = []
    notes = {}
    if CONFIG["allowlist"] and epl_admin:
      lines = epl_admin.read_allow(CONFIG["allowlist"])
      allow_ids = epl_admin.ids_of(lines)
      for ln in lines:
        body, _, comment = ln.partition("#")
        if body.strip() and comment.strip():
          notes[body.strip()] = comment.strip()

    tokens = load_tokens()
    usage = self._device_usage()
    everyone = sorted(set(allow_ids) | set(tokens) | set(usage))
    total_bytes = sum(v[1] for v in usage.values())

    rows = []
    for dev in everyone:
      count, size, newest = usage.get(dev, (0, 0, 0.0))
      registered = dev in tokens
      allowed = dev in allow_ids
      when = time.strftime("%Y-%m-%d %H:%M", time.localtime(newest)) if newest else "—"
      note = html.escape(notes.get(dev, ""))
      if allowed and not registered:
        state = '<span class="tag no">待首次上传</span>'
      elif registered:
        state = '<span class="tag ok">已注册</span>'
      else:
        state = '<span class="tag no">不在白名单</span>'
      buttons = []
      if allowed:
        buttons.append(
          f'<form class="inline" method="post" action="_admin">'
          f'<input type="hidden" name="action" value="remove">'
          f'<input type="hidden" name="dongle_id" value="{html.escape(dev)}">'
          f'<button class="danger" type="submit">移出白名单</button></form>')
      else:
        buttons.append(
          f'<form class="inline" method="post" action="_admin">'
          f'<input type="hidden" name="action" value="add">'
          f'<input type="hidden" name="dongle_id" value="{html.escape(dev)}">'
          f'<button type="submit">加入白名单</button></form>')
      if registered:
        buttons.append(
          f'<form class="inline" method="post" action="_admin">'
          f'<input type="hidden" name="action" value="revoke">'
          f'<input type="hidden" name="dongle_id" value="{html.escape(dev)}">'
          f'<button class="danger" type="submit" '
          f'onclick="return confirm(\'吊销后该设备要重新注册，确定？\')">吊销 token</button></form>')
      rows.append(
        f"<tr><td><code>{html.escape(dev)}</code></td><td class=\"muted\">{note}</td>"
        f"<td>{state}</td><td>{count}</td><td>{size / 1024 / 1024:.1f} MB</td>"
        f"<td class=\"muted\">{when}</td><td>{''.join(buttons)}</td></tr>")

    warn = ""
    if not CONFIG["allowlist"]:
      warn = ('<div class="msg err">未配置 <code>--allowlist</code>：任何人都能注册，'
              '这里的添加/移除按钮不可用。要在 unit 里加上这个参数再重启。</div>')

    pwd_warn = ""
    if using_default_password():
      pwd_warn = ('<div class="msg warn">还在用默认密码 <code>admin123</code>，'
                  '在下面的「修改密码」里换掉之前，谁都能进这个后台。</div>')

    table = ("<table><tr><th>DongleId</th><th>备注</th><th>状态</th><th>文件</th>"
             "<th>占用</th><th>最后上传</th><th>操作</th></tr>" + "".join(rows) + "</table>"
             if rows else '<div class="muted">还没有任何设备。</div>')

    body = f"""
{warn}{pwd_warn}
<h1>EasyPilot 日志后台</h1>
<div class="sub">已登录 <b>{html.escape(self._admin_user() or "?")}</b> ·
白名单 {len(allow_ids)} 台 · 已注册 {len(tokens)} 台 ·
已用 {total_bytes / 1024 / 1024:.1f} MB · 配额 {CONFIG["quota_bytes"] / 1024 ** 3:.1f} GB/设备 ·
保留 {CONFIG["retention_days"]} 天</div>

<form method="post" action="_admin" class="row">
  <input type="hidden" name="action" value="add">
  <input name="dongle_id" placeholder="DongleId" required autocomplete="off">
  <input name="note" placeholder="备注，例如 虫师的唐（可空）">
  <button class="primary" type="submit">加入白名单</button>
</form>
<div class="muted">DongleId 在车上查：<code>param get DongleId</code> 或看设备「设置 → 软件」。
加完不用碰车：设备下次上传会自动 <code>POST /_register</code> 换 token。</div>

{table}

<div class="row">
  <form class="inline" method="post" action="_admin">
    <input type="hidden" name="action" value="prune">
    <button type="submit">清理过期 / 超配额</button>
  </form>
  <form class="inline" method="post" action="_admin">
    <input type="hidden" name="action" value="logout">
    <button type="submit">退出登录</button>
  </form>
</div>

<details>
  <summary>修改密码</summary>
  <form method="post" action="_admin" class="row">
    <input type="hidden" name="action" value="passwd">
    <input type="password" name="old" placeholder="当前密码" autocomplete="current-password">
    <input type="password" name="new1" placeholder="新密码（至少 8 位）" autocomplete="new-password">
    <input type="password" name="new2" placeholder="再输一次" autocomplete="new-password">
    <button type="submit">保存新密码</button>
  </form>
  <div class="muted">改完其他浏览器/设备上的登录会失效，包括你自己在别处的窗口。</div>
</details>
"""
    self._page("EasyPilot 日志后台", body, msg=msg, err=err)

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
            "<p><a href=\"_admin\">管理后台 →</a></p>"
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
  ap.add_argument("--models-dir", default="",
                  help="模型发布目录（models.json + models/<id>/*.pkl）；留空=<dir>/_models")
  ap.add_argument("--updates-dir", default="",
                  help="更新补丁目录（latest.json + files/<version>/...）；留空=<dir>/_updates")
  args = ap.parse_args()

  CONFIG.update({
    "dir": args.dir,
    "prefix": args.prefix.rstrip("/"),
    "admin_token": args.admin_token,
    "allowlist": args.allowlist,
    "quota_bytes": args.quota_mb * 1024 * 1024,
    "retention_days": args.retention_days,
    "max_body": args.max_body_mb * 1024 * 1024,
    "models_dir": args.models_dir,
    "updates_dir": args.updates_dir,
  })
  os.makedirs(os.path.join(CONFIG["dir"], STATE_DIR), exist_ok=True)
  ensure_auth()

  srv = ThreadingHTTPServer((args.host, args.port), Handler)
  allow = load_allowlist()
  mode = f"白名单 {len(allow)} 个设备" if allow else "开放注册（无白名单）"
  admin = "默认 admin/admin123" if using_default_password() else "已改过密码"
  print(f"listening on http://{args.host}:{args.port}{CONFIG['prefix'] or '/'} -> "
        f"{os.path.abspath(CONFIG['dir'])} [{mode}, 配额 {args.quota_mb}MB, "
        f"保留 {args.retention_days} 天, 后台账号 {admin}]")
  print(f"models: {os.path.abspath(models_root())} "
        f"({'有' if os.path.isfile(os.path.join(models_root(), 'models.json')) else '无'} models.json)")
  print(f"updates: {os.path.abspath(updates_root())} "
        f"({'有' if os.path.isfile(os.path.join(updates_root(), 'latest.json')) else '无'} latest.json)")
  try:
    srv.serve_forever()
  except KeyboardInterrupt:
    pass


if __name__ == "__main__":
  main()
