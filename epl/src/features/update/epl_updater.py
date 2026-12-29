"""EasyPilot 在线增量补丁更新核心。

服务端静态文件（默认 https://119.29.232.132:8787/epl/updates/latest.json）：

    GET /epl/updates/latest.json
        单个最新发布的清单，列出相对基线有变化的文件（累积补丁）：
        {"schema": 1, "product": "easypilot", "version": "...",
         "files": [{"path": "selfdrive/...", "url": "files/<version>/...",
                    "sha256": "...", "size": 123}],
         "removed": ["old/path.py"], "needs_rebuild": false,
         "title": "...", "notes": "..."}

    GET /epl/updates/files/<version>/<path>
        单个补丁文件，支持 Range 断点续传。

设备侧流程（全部在 epl_updaterd 守护进程里做，UI 只读写 Params）：

    EplUpdateRefresh  -> check()   拉取清单，比较已安装版本
    EplUpdateRequest  -> install() 下载全部补丁文件 -> 校验 SHA256 -> 暂存
                                   -> 备份旧文件 -> 原子替换/删除 -> 写 installed.json
                                   -> 需要重启时由 daemon 自动重启；含重编改动时先移除 prebuilt
    EplUpdateRollback -> rollback() 用最近一次备份恢复上一版本（同样自动重启）
    EplUpdateStatus   字符串 JSON，给 UI 展示（state/installed/latest/progress/message）

安全约束：只接受相对路径；禁止 `..`、绝对路径、`epl/`、`.git/`、隐藏文件、
`__pycache__` / .pyc；只允许清单同源 URL；所有文件先完整下载校验再动树；
应用失败自动回滚；行车中（IsOnroad）拒绝应用；车辆启动后延迟到停车再重启。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import stat
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_MANIFEST_URL = "https://119.29.232.132:8787/epl/updates/latest.json"
UA = "EasyPilot-updater/1"
SCHEMA = 1
PRODUCT = "easypilot"
STATE_SCHEMA = 1
MAX_MANIFEST_BYTES = 256 * 1024
MAX_FILES = 2000
MAX_TOTAL_BYTES = 512 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 20.0
DEFAULT_CHUNK = 64 * 1024
PROGRESS_MIN_INTERVAL_S = 0.2
BACKUP_KEEP = 3

VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SEGMENT_RE = re.compile(r"^[A-Za-z0-9_@+-][A-Za-z0-9._@+-]{0,127}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REBUILD_SUFFIXES = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx")

STATUS_KEY = "EplUpdateStatus"
URL_KEY = "EplUpdateUrl"
REFRESH_KEY = "EplUpdateRefresh"
REQUEST_KEY = "EplUpdateRequest"
ROLLBACK_KEY = "EplUpdateRollback"
CA_KEY = "EplLogUploadCa"
ONROAD_KEY = "IsOnroad"

DEFAULT_IDLE_MESSAGE = "尚未检查更新"


class UpdateError(Exception):
  """更新过程中的可预期错误（网络/校验/路径/应用失败）。"""


class MemoryParams:
  """给命令行/单元测试用的内存 Params 替身；真实守护进程注入 openpilot Params。"""

  def __init__(self, data=None):
    self.kv = dict(data or {})

  def get(self, key, *args, **kwargs):
    value = self.kv.get(key)
    if value is None:
      return None
    if isinstance(value, (bytes, bytearray)):
      return bytes(value)
    if isinstance(value, bool):
      return b"1" if value else b"0"
    return str(value).encode("utf-8")

  def put(self, key, value, *args, **kwargs):
    self.kv[key] = value

  def get_bool(self, key, *args, **kwargs):
    value = self.kv.get(key, False)
    if isinstance(value, (bytes, bytearray)):
      value = value.decode("ascii", "ignore")
    if isinstance(value, str):
      return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)

  def put_bool(self, key, value, *args, **kwargs):
    self.kv[key] = bool(value)

  def remove(self, key, *args, **kwargs):
    self.kv.pop(key, None)


# --------------------------------------------------------------------------- Params 小工具

def _raw_param(params, key):
  try:
    return params.get(key)
  except Exception:
    return None


def read_str(params, key: str, default: str = "") -> str:
  raw = _raw_param(params, key)
  if raw is None:
    return default
  if isinstance(raw, (bytes, bytearray)):
    return raw.decode("utf-8", "replace").strip()
  return str(raw).strip()


def read_int(params, key: str, default: int = 0) -> int:
  raw = _raw_param(params, key)
  if raw is None:
    return default
  if isinstance(raw, (bytes, bytearray)):
    raw = raw.decode("ascii", "ignore")
  try:
    return int(str(raw).strip() or 0)
  except (TypeError, ValueError):
    return default


def put_str(params, key: str, value: str) -> None:
  try:
    params.put(key, str(value))
  except Exception:
    pass


def put_int(params, key: str, value: int) -> None:
  try:
    params.put(key, int(value))
  except Exception:
    pass


# --------------------------------------------------------------------------- 基础路径 / JSON

def default_tree_root() -> str:
  """设备上本文件位于 <root>/selfdrive/controls/lib/epl_updater.py。"""
  return os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))


def default_state_root() -> str:
  return os.environ.get("EPL_UPDATE_STATE_ROOT", "/data/easypilot/updates")


def safe_rel_path(path) -> str:
  """校验补丁文件路径：只能指向树内普通文件，挡住越界/隐藏/缓存。"""
  if not isinstance(path, str):
    raise UpdateError("路径必须是字符串")
  text = path.strip()
  if not text:
    raise UpdateError("路径为空")
  if "\\" in text or ":" in text or text.startswith("/"):
    raise UpdateError(f"非法路径：{path!r}")
  parts = text.split("/")
  for part in parts:
    if not part or part in (".", "..") or part.startswith("."):
      raise UpdateError(f"非法路径：{path!r}")
    if not SEGMENT_RE.match(part):
      raise UpdateError(f"非法路径：{path!r}")
  if parts[0] in ("epl", ".git") or "__pycache__" in parts:
    raise UpdateError(f"不允许更新的路径：{path!r}")
  if text.endswith((".pyc", ".pyo")):
    raise UpdateError(f"不允许更新缓存文件：{path!r}")
  return "/".join(parts)


def needs_rebuild_path(path: str) -> bool:
  suffix = os.path.splitext(path)[1].lower()
  return suffix in REBUILD_SUFFIXES


def sha256_file(path: str) -> str:
  h = hashlib.sha256()
  with open(path, "rb") as f:
    while True:
      block = f.read(64 * 1024)
      if not block:
        break
      h.update(block)
  return h.hexdigest()


def write_json_atomic(path: str, obj) -> None:
  os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
  tmp = os.path.join(os.path.dirname(os.path.abspath(path)),
                     f".{os.path.basename(path)}.{os.getpid()}.tmp")
  with open(tmp, "w", encoding="utf-8") as f:
    json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    f.flush()
    try:
      os.fsync(f.fileno())
    except OSError:
      pass
  os.replace(tmp, path)


def read_json(path: str):
  try:
    with open(path, "r", encoding="utf-8") as f:
      return json.load(f)
  except (OSError, ValueError, UnicodeDecodeError):
    return None


def _safe_join(root: str, rel: str) -> str:
  path = os.path.join(root, *rel.split("/"))
  root_abs = os.path.abspath(root)
  path_abs = os.path.abspath(path)
  try:
    if os.path.commonpath([root_abs, path_abs]) != root_abs or path_abs == root_abs:
      raise UpdateError(f"路径越界：{rel!r}")
  except ValueError as exc:
    raise UpdateError(f"路径越界：{rel!r}") from exc
  return path_abs


def _resolve_target(root: str, rel: str) -> str:
  """解析树内目标；任何父级/目标本身是符号链接都拒绝（防止写出树外）。"""
  root_real = os.path.realpath(root)
  parts = rel.split("/")
  parent = root_real
  for part in parts[:-1]:
    parent = os.path.join(parent, part)
    if os.path.islink(parent):
      raise UpdateError(f"目标目录是符号链接：{rel}")
  dest = os.path.join(parent, parts[-1])
  if os.path.islink(dest):
    raise UpdateError(f"目标文件是符号链接：{rel}")
  real = os.path.realpath(dest)
  try:
    if os.path.commonpath([root_real, real]) != root_real or real == root_real:
      raise UpdateError(f"路径越界：{rel}")
  except ValueError as exc:
    raise UpdateError(f"路径越界：{rel}") from exc
  if os.path.exists(dest) and not os.path.isfile(dest):
    raise UpdateError(f"目标不是普通文件：{rel}")
  return dest


# --------------------------------------------------------------------------- HTTPS / HTTP

def resolve_ca(params=None) -> str:
  if params is not None:
    ca = read_str(params, CA_KEY)
    if ca:
      return ca
  candidates = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "ca", "root.crt"),
    "/data/easypilot/ca/root.crt",
  ]
  for path in candidates:
    if os.path.isfile(path):
      return path
  return ""


def build_ssl_context(ca: str = "") -> ssl.SSLContext:
  if not ca:
    return ssl.create_default_context()
  if "-----BEGIN CERTIFICATE-----" in ca:
    return ssl.create_default_context(cadata=ca)
  if os.path.isfile(ca):
    return ssl.create_default_context(cafile=ca)
  raise FileNotFoundError(f"CA 文件不存在：{ca}")


def open_url(url: str, timeout: float = DOWNLOAD_TIMEOUT_S, ca: str = "", headers=None):
  h = {"User-Agent": UA, "Accept-Encoding": "identity"}
  if headers:
    h.update(headers)
  req = urllib.request.Request(url, headers=h)
  kwargs = {"timeout": timeout}
  if url.lower().startswith("https://"):
    kwargs["context"] = build_ssl_context(ca)
  return urllib.request.urlopen(req, **kwargs)


def friendly_error(exc: BaseException) -> str:
  if isinstance(exc, urllib.error.HTTPError):
    return f"HTTP {exc.code}"
  if isinstance(exc, urllib.error.URLError):
    return f"网络不可达（{exc.reason}）"
  if isinstance(exc, (socket.timeout, TimeoutError)):
    return "请求超时"
  if isinstance(exc, UpdateError):
    return str(exc)
  text = str(exc).strip()
  return text if text else exc.__class__.__name__


# --------------------------------------------------------------------------- 清单解析

def parse_manifest(obj, manifest_url: str) -> dict:
  if not isinstance(obj, dict):
    raise UpdateError("更新清单顶层必须是对象")
  if obj.get("schema") != SCHEMA:
    raise UpdateError(f"不支持的清单版本：{obj.get('schema')!r}")
  if obj.get("product") != PRODUCT:
    raise UpdateError(f"清单产品不匹配：{obj.get('product')!r}")
  version = str(obj.get("version", "") or "").strip()
  if not VERSION_RE.match(version):
    raise UpdateError(f"版本号非法：{version!r}")

  base = urllib.parse.urlparse(manifest_url)
  if base.scheme not in ("http", "https") or not base.netloc:
    raise UpdateError(f"更新地址非法：{manifest_url!r}")

  raw_files = obj.get("files", [])
  if not isinstance(raw_files, list):
    raise UpdateError("files 必须是数组")
  if len(raw_files) > MAX_FILES:
    raise UpdateError(f"补丁文件过多：{len(raw_files)}")

  files = []
  seen = set()
  total = 0
  for raw in raw_files:
    if not isinstance(raw, dict):
      raise UpdateError("文件条目必须是对象")
    path = safe_rel_path(raw.get("path"))
    if path in seen:
      raise UpdateError(f"文件路径重复：{path}")
    seen.add(path)
    sha = str(raw.get("sha256", "") or "").strip().lower()
    if not SHA256_RE.match(sha):
      raise UpdateError(f"文件 SHA256 非法：{path}")
    size = raw.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
      raise UpdateError(f"文件大小非法：{path}")
    url = str(raw.get("url", "") or "").strip()
    if not url:
      raise UpdateError(f"文件地址为空：{path}")
    full = urllib.parse.urljoin(manifest_url, url)
    parsed = urllib.parse.urlparse(full)
    if parsed.scheme != base.scheme or parsed.netloc != base.netloc:
      raise UpdateError(f"文件地址必须与清单同源：{path}")
    files.append({"path": path, "url": full, "sha256": sha, "size": size})
    total += size
    if total > MAX_TOTAL_BYTES:
      raise UpdateError("补丁总大小超过上限")

  raw_removed = obj.get("removed", [])
  if not isinstance(raw_removed, list):
    raise UpdateError("removed 必须是数组")
  removed = []
  for raw in raw_removed:
    path = safe_rel_path(raw)
    if path in seen or path in removed:
      raise UpdateError(f"删除路径重复或与文件冲突：{path}")
    removed.append(path)

  needs_rebuild = bool(obj.get("needs_rebuild")) or \
      any(needs_rebuild_path(f["path"]) for f in files) or \
      any(needs_rebuild_path(p) for p in removed)
  return {
    "version": version,
    "title": str(obj.get("title", "") or ""),
    "notes": str(obj.get("notes", "") or ""),
    "created_at": str(obj.get("created_at", "") or ""),
    "files": files,
    "removed": removed,
    "total_size": total,
    "needs_rebuild": needs_rebuild,
  }


def fetch_manifest(url: str, ca: str = "", timeout: float = DOWNLOAD_TIMEOUT_S) -> dict:
  try:
    with open_url(url, timeout=timeout, ca=ca, headers={"Accept": "application/json"}) as resp:
      data = resp.read(MAX_MANIFEST_BYTES + 1)
  except Exception as exc:
    raise UpdateError(friendly_error(exc)) from exc
  if len(data) > MAX_MANIFEST_BYTES:
    raise UpdateError("更新清单超过大小上限")
  try:
    obj = json.loads(data.decode("utf-8"))
  except (ValueError, UnicodeDecodeError) as exc:
    raise UpdateError(f"更新清单不是合法 JSON：{exc}") from exc
  return parse_manifest(obj, url)


# --------------------------------------------------------------------------- 下载

def _file_ok(path: str, sha256: str, size: int) -> bool:
  try:
    if not os.path.isfile(path) or os.path.getsize(path) != int(size):
      return False
    return sha256_file(path).lower() == str(sha256).lower()
  except OSError:
    return False


def download_file(url: str, dest: str, expected_sha: str, expected_size: int,
                  ca: str = "", timeout: float = DOWNLOAD_TIMEOUT_S,
                  chunk_size: int = DEFAULT_CHUNK, progress_cb=None) -> str:
  """下载到 `<dest>.part`（支持 Range 续传），校验大小与 SHA256 后原子改名为 dest。"""
  expected_size = int(expected_size)
  expected_sha = str(expected_sha).lower()
  os.makedirs(os.path.dirname(os.path.abspath(dest)) or ".", exist_ok=True)
  part = dest + ".part"

  have = os.path.getsize(part) if os.path.isfile(part) else 0
  if have > expected_size:
    try:
      os.remove(part)
    except OSError:
      pass
    have = 0

  headers = {"Range": f"bytes={have}-"} if have > 0 else None
  try:
    with open_url(url, timeout=timeout, ca=ca, headers=headers) as resp:
      status = getattr(resp, "status", None) or getattr(resp, "code", 200) or 200
      if have > 0 and status == 206:
        mode = "ab"
      else:
        have = 0
        mode = "wb"
      with open(part, mode) as f:
        while True:
          block = resp.read(chunk_size)
          if not block:
            break
          f.write(block)
          have += len(block)
          if have > expected_size:
            f.close()
            try:
              os.remove(part)
            except OSError:
              pass
            raise UpdateError("服务器返回的数据比预期大")
          if progress_cb:
            progress_cb(have)
  except UpdateError:
    raise
  except Exception as exc:
    raise UpdateError(f"下载失败：{friendly_error(exc)}") from exc

  actual = os.path.getsize(part) if os.path.isfile(part) else 0
  if actual != expected_size:
    raise UpdateError(f"文件大小不符：{actual}/{expected_size}")
  if sha256_file(part).lower() != expected_sha:
    try:
      os.remove(part)
    except OSError:
      pass
    raise UpdateError("SHA256 校验失败")
  os.replace(part, dest)
  return dest


# --------------------------------------------------------------------------- 安装状态 / 备份

def _installed_path(state_root: str) -> str:
  return os.path.join(state_root, "installed.json")


def load_installed(state_root: str) -> dict:
  data = read_json(_installed_path(state_root))
  if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
    return {}
  if not isinstance(data.get("version"), str) or not data["version"]:
    return {}
  return data


def save_installed(state_root: str, data: dict) -> None:
  record = dict(data or {})
  record["schema"] = STATE_SCHEMA
  write_json_atomic(_installed_path(state_root), record)


def _backup_path(backup_dir: str, rel: str) -> str:
  return _safe_join(os.path.join(backup_dir, "files"), rel)


def _backup_targets(root: str, backup_dir: str, paths: list[str]) -> list[dict]:
  entries = []
  for rel in paths:
    dest = _resolve_target(root, rel)
    existed = os.path.isfile(dest)
    entry = {"path": rel, "existed": existed}
    if existed:
      bpath = _backup_path(backup_dir, rel)
      os.makedirs(os.path.dirname(bpath), exist_ok=True)
      shutil.copy2(dest, bpath)
      entry["mode"] = stat.S_IMODE(os.stat(dest).st_mode)
    entries.append(entry)
  return entries


def _restore_backup(root: str, backup_dir: str, meta: dict) -> list[str]:
  errors = []
  for entry in reversed(meta.get("entries", [])):
    try:
      rel = safe_rel_path(entry.get("path"))
      dest = _resolve_target(root, rel)
      if entry.get("existed"):
        bpath = _backup_path(backup_dir, rel)
        if not os.path.isfile(bpath):
          raise UpdateError(f"备份文件缺失：{rel}")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + f".epl_restore_{os.getpid()}"
        shutil.copyfile(bpath, tmp)
        os.chmod(tmp, int(entry.get("mode", 0o644)))
        os.replace(tmp, dest)
      elif os.path.isfile(dest):
        os.remove(dest)
    except Exception as exc:
      errors.append(f"{entry.get('path')}: {friendly_error(exc)}")
  return errors


def _prune_backups(state_root: str, keep: int = BACKUP_KEEP) -> None:
  backups_root = os.path.join(state_root, "backups")
  if not os.path.isdir(backups_root):
    return
  referenced = ""
  try:
    referenced = os.path.abspath(load_installed(state_root).get("backup_dir", "") or "")
  except Exception:
    referenced = ""
  dirs = []
  for name in os.listdir(backups_root):
    path = os.path.join(backups_root, name)
    if os.path.isdir(path):
      try:
        dirs.append((os.path.getmtime(path), path))
      except OSError:
        pass
  dirs.sort(reverse=True)
  for _, path in dirs[keep:]:
    if referenced and os.path.abspath(path) == referenced:
      continue
    shutil.rmtree(path, ignore_errors=True)


def _remove_prebuilt_marker(root: str) -> None:
  """移除编译标记，让重启后的 launch_chffrplus.sh 自动执行 ./build.py。"""
  marker = os.path.join(root, "prebuilt")
  try:
    if os.path.lexists(marker):
      os.remove(marker)
  except OSError as exc:
    raise UpdateError(f"移除 prebuilt 标记失败：{friendly_error(exc)}") from exc


def apply_staged(manifest: dict, root: str, state_root: str, stage_root: str,
                 previous: dict, now: float) -> dict:
  """把已校验的暂存文件应用到树，失败自动恢复。返回新的 installed 记录。"""
  version = manifest["version"]
  files = manifest["files"]
  removed = manifest["removed"]
  union = [f["path"] for f in files] + list(removed)

  stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
  backup_dir = os.path.join(state_root, "backups", f"{version}-{stamp}-{os.getpid()}")
  n = 1
  while os.path.exists(backup_dir):
    backup_dir += f"-{n}"
    n += 1
  os.makedirs(backup_dir, exist_ok=True)

  try:
    entries = _backup_targets(root, backup_dir, union)
    meta = {
      "schema": STATE_SCHEMA,
      "version": version,
      "created_at": now,
      "entries": entries,
      "previous": previous or {},
    }
    write_json_atomic(os.path.join(backup_dir, "meta.json"), meta)
  except Exception:
    shutil.rmtree(backup_dir, ignore_errors=True)
    raise

  touched = []
  try:
    for rel in removed:
      dest = _resolve_target(root, rel)
      touched.append(rel)
      if os.path.isfile(dest):
        os.remove(dest)

    for entry in files:
      rel = entry["path"]
      src = _safe_join(stage_root, rel)
      if not os.path.isfile(src):
        raise UpdateError(f"暂存文件缺失：{rel}")
      dest = _resolve_target(root, rel)
      parent = os.path.dirname(dest)
      os.makedirs(parent, exist_ok=True)
      mode = 0o644
      if os.path.isfile(dest):
        mode = stat.S_IMODE(os.stat(dest).st_mode)
      tmp = dest + f".epl_new_{os.getpid()}"
      touched.append(rel)
      shutil.copyfile(src, tmp)
      os.chmod(tmp, mode)
      os.replace(tmp, dest)

    if manifest.get("needs_rebuild"):
      _remove_prebuilt_marker(root)
  except Exception as exc:
    # 清理可能残留的临时文件
    for rel in touched:
      try:
        dest = _resolve_target(root, rel)
        tmp = dest + f".epl_new_{os.getpid()}"
        if os.path.exists(tmp):
          os.remove(tmp)
      except Exception:
        pass
    errors = _restore_backup(root, backup_dir, meta)
    if errors:
      raise UpdateError(f"应用失败且回滚不完整：{friendly_error(exc)}；{'; '.join(errors[:3])}") from exc
    shutil.rmtree(backup_dir, ignore_errors=True)
    raise UpdateError(f"应用失败，已回滚：{friendly_error(exc)}") from exc

  record = {
    "schema": STATE_SCHEMA,
    "version": version,
    "installed_at": now,
    "backup_dir": backup_dir,
    "files": [f["path"] for f in files],
    "removed": list(removed),
    "needs_rebuild": bool(manifest.get("needs_rebuild")),
  }
  save_installed(state_root, record)
  _prune_backups(state_root)
  return record


# --------------------------------------------------------------------------- 管理器

class UpdateManager:
  def __init__(self, params=None, root: str = "", state_root: str = "",
               timeout: float = DOWNLOAD_TIMEOUT_S, chunk_size: int = DEFAULT_CHUNK,
               now_fn=time.time, manifest_url_override: str = ""):
    self.params = params if params is not None else MemoryParams()
    self.root = os.path.abspath(root or default_tree_root())
    self.state_root = os.path.abspath(state_root or default_state_root())
    self.timeout = float(timeout)
    self.chunk_size = max(1024, int(chunk_size))
    self.now = now_fn or time.time
    self._manifest_url_override = (manifest_url_override or "").strip()

  # ------------------------------------------------------------ 状态

  def manifest_url(self) -> str:
    if self._manifest_url_override:
      return self._manifest_url_override
    return read_str(self.params, URL_KEY) or DEFAULT_MANIFEST_URL

  def _ca(self) -> str:
    return resolve_ca(self.params)

  def is_onroad(self) -> bool:
    try:
      if hasattr(self.params, "get_bool"):
        return bool(self.params.get_bool(ONROAD_KEY))
    except Exception:
      pass
    return read_str(self.params, ONROAD_KEY).lower() in ("1", "true", "yes", "on")

  def _read_status(self) -> dict:
    raw = read_str(self.params, STATUS_KEY)
    if not raw:
      return {}
    try:
      obj = json.loads(raw)
      return obj if isinstance(obj, dict) else {}
    except ValueError:
      return {}

  def _publish(self, state: str, message: str = "", progress: int = 0, **fields) -> dict:
    installed = load_installed(self.state_root)
    prev = self._read_status()
    status = {
      "state": state,
      "installed": installed.get("version", ""),
      "latest": prev.get("latest", ""),
      "title": prev.get("title", ""),
      "notes": prev.get("notes", ""),
      "progress": max(0, min(100, int(progress))),
      "message": str(message or ""),
      "files": int(prev.get("files", 0) or 0),
      "size": int(prev.get("size", 0) or 0),
      "needs_rebuild": bool(prev.get("needs_rebuild", False)),
      "needs_reboot": False,
      "can_rollback": False,
      "updated_at": int(self.now()),
    }
    for key, value in fields.items():
      status[key] = value
    backup_dir = installed.get("backup_dir", "") or ""
    status["can_rollback"] = bool(backup_dir and os.path.isdir(backup_dir))
    put_str(self.params, STATUS_KEY, json.dumps(status, ensure_ascii=False, sort_keys=True))
    return status

  def set_message(self, message: str, state: str = "") -> dict:
    prev = self._read_status()
    return self._publish(
      state or prev.get("state", "done") or "done",
      message=message,
      progress=int(prev.get("progress", 0) or 0),
      needs_reboot=bool(prev.get("needs_reboot", False)),
    )

  def ensure_status(self) -> dict:
    current = self._read_status()
    if current:
      installed = load_installed(self.state_root)
      if current.get("installed", "") == installed.get("version", ""):
        return current
    installed = load_installed(self.state_root)
    msg = DEFAULT_IDLE_MESSAGE
    if installed:
      msg = f"已安装版本 {installed['version']}"
      if installed.get("needs_rebuild"):
        msg += "（含需重新编译的改动，重启时自动处理）"
    return self._publish("idle", message=msg, progress=0)

  # ------------------------------------------------------------ 检查

  def check(self) -> dict:
    self._publish("checking", message="正在检查更新…", progress=0)
    try:
      manifest = fetch_manifest(self.manifest_url(), ca=self._ca(), timeout=self.timeout)
    except Exception as exc:
      msg = f"检查失败：{friendly_error(exc)}"
      self._publish("error", message=msg, progress=0)
      return {"ok": False, "state": "error", "message": msg}

    try:
      write_json_atomic(os.path.join(self.state_root, "latest_manifest.json"), manifest)
    except Exception:
      pass

    installed = load_installed(self.state_root)
    same = bool(installed.get("version")) and installed.get("version") == manifest["version"]
    state = "up_to_date" if same else "available"
    if same:
      message = f"已是最新版本（{manifest['version']}）"
    else:
      message = f"发现新版本 {manifest['version']}"
      if manifest["files"] or manifest["removed"]:
        message += f"，{len(manifest['files'])} 个文件 / {manifest['total_size'] / 1024:.1f} KB"
    status = self._publish(
      state, message=message, progress=0,
      latest=manifest["version"], title=manifest.get("title", ""),
      notes=manifest.get("notes", ""), files=len(manifest["files"]),
      size=manifest["total_size"], needs_rebuild=manifest["needs_rebuild"],
    )
    return {"ok": True, "state": state, "message": message, "status": status}

  # ------------------------------------------------------------ 安装

  def install(self) -> dict:
    if self.is_onroad():
      msg = "行车中不可更新，请停车后操作"
      self._publish("error", message=msg, progress=0)
      return {"ok": False, "state": "error", "message": msg}

    self._publish("checking", message="正在获取更新信息…", progress=0)
    try:
      manifest = fetch_manifest(self.manifest_url(), ca=self._ca(), timeout=self.timeout)
    except Exception as exc:
      msg = f"获取更新信息失败：{friendly_error(exc)}"
      self._publish("error", message=msg, progress=0)
      return {"ok": False, "state": "error", "message": msg}

    installed = load_installed(self.state_root)
    if installed.get("version") and installed.get("version") == manifest["version"]:
      msg = f"已是最新版本（{manifest['version']}）"
      status = self._publish(
        "up_to_date", message=msg, progress=0,
        latest=manifest["version"], title=manifest.get("title", ""),
        notes=manifest.get("notes", ""), files=len(manifest["files"]),
        size=manifest["total_size"], needs_rebuild=manifest["needs_rebuild"],
      )
      return {"ok": True, "state": "up_to_date", "message": msg, "status": status}

    version = manifest["version"]
    total = manifest["total_size"]
    files = manifest["files"]
    staging = os.path.join(self.state_root, "staging", version)
    os.makedirs(staging, exist_ok=True)

    base_fields = dict(
      latest=version, title=manifest.get("title", ""), notes=manifest.get("notes", ""),
      files=len(files), size=total, needs_rebuild=manifest["needs_rebuild"],
    )
    self._publish("downloading", message="准备下载补丁…", progress=0, **base_fields)

    done = 0
    last_publish = [0.0]

    def maybe_progress(force: bool = False):
      now = time.monotonic()
      if not force and now - last_publish[0] < PROGRESS_MIN_INTERVAL_S:
        return
      last_publish[0] = now
      pct = int(done / total * 100) if total > 0 else 0
      self._publish("downloading", message=f"正在下载补丁：{done / 1024:.1f}/{total / 1024:.1f} KB",
                    progress=min(99, pct), **base_fields)

    try:
      for idx, entry in enumerate(files):
        rel = entry["path"]
        dest = _safe_join(staging, rel)
        if _file_ok(dest, entry["sha256"], entry["size"]):
          done += entry["size"]
          maybe_progress(True)
          continue
        self._publish(
          "downloading",
          message=f"正在下载补丁 {idx + 1}/{len(files)}：{rel}",
          progress=int(done / total * 100) if total > 0 else 0,
          **base_fields,
        )

        def on_chunk(have, base=done, path=rel):
          done_now = base + have
          now = time.monotonic()
          if now - last_publish[0] < PROGRESS_MIN_INTERVAL_S:
            return
          last_publish[0] = now
          pct = int(done_now / total * 100) if total > 0 else 0
          self._publish("downloading",
                        message=f"正在下载补丁：{path}（{done_now / 1024:.1f}/{total / 1024:.1f} KB）",
                        progress=min(99, pct), **base_fields)

        download_file(entry["url"], dest, entry["sha256"], entry["size"],
                      ca=self._ca(), timeout=self.timeout, chunk_size=self.chunk_size,
                      progress_cb=on_chunk)
        done += entry["size"]
        maybe_progress(True)

      if self.is_onroad():
        raise UpdateError("检测到车辆已启动，已取消应用补丁")
      self._publish("installing", message="正在应用补丁…", progress=100, **base_fields)
      record = apply_staged(manifest, self.root, self.state_root, staging, installed, self.now())
    except Exception as exc:
      msg = f"更新失败：{friendly_error(exc)}"
      self._publish("error", message=msg, progress=0, **base_fields)
      return {"ok": False, "state": "error", "message": msg}

    shutil.rmtree(staging, ignore_errors=True)
    needs_reboot = bool(files or manifest["removed"])
    if not needs_reboot:
      msg = "已记录版本，无需重启"
    elif manifest.get("needs_rebuild"):
      msg = "更新完成，设备将自动重启并重新编译"
    else:
      msg = "更新完成，设备将自动重启生效"
    status = self._publish("done", message=msg, progress=100,
                           needs_reboot=needs_reboot, **base_fields)
    return {
      "ok": True, "state": "done", "message": msg, "status": status,
      "installed": record, "needs_reboot": needs_reboot,
    }

  # ------------------------------------------------------------ 回滚

  def rollback(self) -> dict:
    if self.is_onroad():
      msg = "行车中不可回滚，请停车后操作"
      self._publish("error", message=msg, progress=0)
      return {"ok": False, "state": "error", "message": msg}

    installed = load_installed(self.state_root)
    backup_dir = installed.get("backup_dir", "") or ""
    meta = read_json(os.path.join(backup_dir, "meta.json")) if backup_dir else None
    if not isinstance(meta, dict) or not isinstance(meta.get("entries"), list):
      msg = "没有可回滚的备份"
      self._publish("error", message=msg, progress=0)
      return {"ok": False, "state": "error", "message": msg}

    try:
      errors = _restore_backup(self.root, backup_dir, meta)
      if errors:
        raise UpdateError("；".join(errors[:3]))
      if installed.get("needs_rebuild"):
        _remove_prebuilt_marker(self.root)
      previous = meta.get("previous") or {}
      if isinstance(previous, dict) and previous.get("version"):
        save_installed(self.state_root, previous)
      else:
        try:
          os.remove(_installed_path(self.state_root))
        except OSError:
          pass
      _prune_backups(self.state_root)
    except Exception as exc:
      msg = f"回滚失败：{friendly_error(exc)}"
      self._publish("error", message=msg, progress=0)
      return {"ok": False, "state": "error", "message": msg}

    now_installed = load_installed(self.state_root)
    prev_version = now_installed.get("version", "") or "基础版本"
    msg = f"已回滚到 {prev_version}，设备将自动重启生效"
    status = self._publish("done", message=msg, progress=100, needs_reboot=True)
    return {"ok": True, "state": "done", "message": msg, "status": status,
            "needs_reboot": True}
