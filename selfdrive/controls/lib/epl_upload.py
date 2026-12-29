"""EasyPilot 功能日志的上传端 —— gzip + HTTP PUT，只依赖 requests（可注入 session 便于测试）。

服务端是 `server/epl_backend.py`（v2，设备自注册）：

    POST {url}/_register                        {"dongle_id"} -> {"token"}
    PUT  {url}/logs/{device}/{name}.jsonl.gz     body = gzip(jsonl)，Bearer 鉴权
    GET  {url}/_list?device=&since=              JSON: {"files": [{"name","size","mtime"}]}
    GET  {url}/_file/{device}/{name}             下载

**用户视角**：只开一个开关。地址、根证书都内置在代码里，token 由设备自己换。
`EplLogUploadUrl` / `EplLogUploadToken` / `EplLogUploadCa` 三个参数仍然保留，
只作为覆盖项（自建服务器、或想手工贴 token 时用）。

设计取向：**绝不重试到死、绝不阻塞控制回路**。上传失败就留着文件等下一轮，
磁盘超过上限就删最老的 —— 宁可丢日志，不可拖累车。
"""

import gzip
import os
import time

from epl_log import READY_SUFFIX

DEFAULT_TIMEOUT = 20.0
DEFAULT_CHUNK = 8 * 1024 * 1024
MAX_PENDING_FILES = 200
MAX_PENDING_BYTES = 200 * 1024 * 1024


def list_pending(root: str) -> list:
  """已封口、等待上传的文件，按修改时间从旧到新。"""
  try:
    names = os.listdir(root)
  except OSError:
    return []
  out = []
  for name in names:
    if not name.endswith(READY_SUFFIX):
      continue
    path = os.path.join(root, name)
    try:
      out.append((os.path.getmtime(path), path))
    except OSError:
      continue
  out.sort()
  return [p for _, p in out]


def total_size(paths) -> int:
  total = 0
  for p in paths:
    try:
      total += os.path.getsize(p)
    except OSError:
      pass
  return total


def prune(root: str, max_files: int = MAX_PENDING_FILES, max_bytes: int = MAX_PENDING_BYTES) -> int:
  """磁盘兜底：超限时删最老的文件。返回删除个数。"""
  paths = list_pending(root)
  dropped = 0
  while paths and (len(paths) > max_files or total_size(paths) > max_bytes):
    try:
      os.remove(paths.pop(0))
      dropped += 1
    except OSError:
      break
  return dropped


def gzip_file(path: str) -> bytes:
  with open(path, "rb") as f:
    return gzip.compress(f.read(), compresslevel=6, mtime=0)


def _is_html(resp) -> bool:
  """2xx 但回的是网页 —— 说明请求被站点的 catch-all 接走了，不是我们存下了。

  真实踩到的场景：nginx 上还有一个 SPA 在提供 443，任何未知路径都回 index.html + 200。
  如果只看状态码，设备会把日志删掉却什么也没传上去。宁可当失败重试。
  """
  try:
    ctype = (resp.headers.get("Content-Type") or "").lower()
  except Exception:      # noqa: BLE001 - headers 缺失也要能继续判断
    return False
  return "text/html" in ctype


class EplUploader:
  """把封口文件 PUT 到自建服务器。`session` 需要 `.put(url, data=, headers=, timeout=)`。

  `ca` 是给自签证书用的：服务器用 Caddy 的 internal CA（公网 IP 拿不到公共证书）时，
  把那张 root.crt 放到设备上，这里指定路径，requests 就会用它校验。
  留空则走系统默认信任链——正常有域名+Let's Encrypt 的部署不需要它。
  """

  def __init__(self, url: str, token: str = "", device: str = "unknown", session=None,
               timeout: float = DEFAULT_TIMEOUT, ca: str = "", model: str = "",
               chunk: int = DEFAULT_CHUNK) -> None:
    self.url = url.rstrip("/")
    self.token = token
    self.device = device
    self.model = model
    self.timeout = timeout
    self.ca = ca
    self.chunk = max(1, int(chunk))
    if session is None:
      import requests
      session = requests.Session()
    self.session = session

  def _extra(self) -> dict:
    return {"verify": self.ca} if self.ca else {}

  def register(self) -> str:
    """没有 token 时换一个。成功返回 token 并记住，失败返回空串（不抛异常）。

    服务端按 DongleId 幂等发 token：同一台车重复注册拿到的是同一个，
    所以进程重启、param 被清掉都不用担心漂移。
    """
    payload = {"dongle_id": self.device}
    if self.model:
      payload["device"] = self.model
    try:
      post = getattr(self.session, "post", None)
      if post is not None:
        resp = post(f"{self.url}/_register", json=payload, timeout=self.timeout, **self._extra())
      else:
        import requests
        resp = requests.post(f"{self.url}/_register", json=payload,
                             timeout=self.timeout, **self._extra())
    except Exception:      # 网络不通/被拦，下次再说
      return ""
    if not (200 <= resp.status_code < 300):
      return ""
    try:
      token = str(resp.json().get("token", "") or "")
    except Exception:
      return ""
    if token:
      self.token = token
    return token

  def headers(self) -> dict:
    h = {
      "Content-Type": "application/x-ndjson",
      "Content-Encoding": "gzip",
      "User-Agent": "EasyPilot-telemetry/2",
    }
    if self.token:
      h["Authorization"] = "Bearer " + self.token
    return h

  def target_url(self, name: str) -> str:
    # 文件名已经由写端 sanitize 过，这里只做最小转义
    safe = name.replace(" ", "%20")
    return f"{self.url}/logs/{self.device}/{safe}.gz"

  def upload(self, path: str) -> bool:
    """分块 PUT，成功返回 True 并删除本地文件；失败保留（下一轮再试）。

    分块是为了回放日志（rlog/qlog 动辄几十 MB）：断在 4G 上再起时，
    服务端用 X-Epl-Offset 告诉我们应该从哪儿续，409 就按它说的跳过去。
    """
    try:
      body = gzip_file(path)
    except OSError:
      return False
    name = os.path.basename(path).replace(READY_SUFFIX, ".jsonl")
    url = self.target_url(name)
    total = len(body)
    offset = 0
    guard = 0
    while True:
      guard += 1
      if guard > 10000:              # 防御：服务端反复回同一个偏移就放弃
        return False
      chunk = body[offset:offset + self.chunk]
      last = offset + len(chunk) >= total
      h = self.headers()
      h["X-Epl-Offset"] = str(offset)
      h["X-Epl-Final"] = "1" if last else "0"
      try:
        resp = self.session.put(url, data=chunk, headers=h, timeout=self.timeout, **self._extra())
      except Exception:      # 网络异常一律当成"下次再说"，绝不冒泡到控制回路
        return False

      if resp.status_code == 409:
        try:
          want = int(resp.json().get("expect_offset", -1))
        except Exception:
          return False
        if want < 0 or want == offset:
          return False
        offset = want
        continue

      if not (200 <= resp.status_code < 300) or _is_html(resp):
        return False
      if last:
        break
      offset += len(chunk)

    try:
      os.remove(path)
    except OSError:
      pass
    return True

  def pump(self, root: str, limit: int = 5) -> int:
    """上传最多 `limit` 个文件，遇到第一个失败就停（网络多半已经不通了）。"""
    sent = 0
    for path in list_pending(root)[:limit]:
      if not self.upload(path):
        break
      sent += 1
    prune(root)
    return sent


def pending_summary(root: str) -> dict:
  paths = list_pending(root)
  return {"files": len(paths), "bytes": total_size(paths), "oldest_age_s":
          round(time.time() - os.path.getmtime(paths[0]), 1) if paths else None}