"""EasyPilot 功能日志的上传端 —— gzip + HTTP PUT，只依赖 requests（可注入 session 便于测试）。

服务端只需要做三件事：鉴权、按路径存文件、列出/下载。参考实现见 `server/epl_log_server.py`，
路径约定与这里一一对应：

    PUT  {url}/{device}/{name}.jsonl.gz        body = gzip(jsonl)
    GET  {url}/_list?device=&since=            JSON: {"files": [{"name","size","mtime"}]}
    GET  {url}/_file/{device}/{name}           下载

设计取向：**绝不重试到死、绝不阻塞控制回路**。上传失败就留着文件等下一轮，
磁盘超过上限就删最老的 —— 宁可丢日志，不可拖累车。
"""

import gzip
import os
import time

from epl_log import READY_SUFFIX

DEFAULT_TIMEOUT = 20.0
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
               timeout: float = DEFAULT_TIMEOUT, ca: str = "") -> None:
    self.url = url.rstrip("/")
    self.token = token
    self.device = device
    self.timeout = timeout
    self.ca = ca
    if session is None:
      import requests
      session = requests.Session()
    self.session = session

  def headers(self) -> dict:
    h = {
      "Content-Type": "application/x-ndjson",
      "Content-Encoding": "gzip",
      "User-Agent": "EasyPilot-telemetry/1",
    }
    if self.token:
      h["Authorization"] = "Bearer " + self.token
    return h

  def target_url(self, name: str) -> str:
    # 文件名已经由写端 sanitize 过，这里只做最小转义
    safe = name.replace(" ", "%20")
    return f"{self.url}/{self.device}/{safe}.gz"

  def upload(self, path: str) -> bool:
    """成功返回 True 并删除本地文件；失败保留（下一轮再试）。"""
    try:
      body = gzip_file(path)
    except OSError:
      return False
    name = os.path.basename(path).replace(READY_SUFFIX, ".jsonl")
    extra = {"verify": self.ca} if self.ca else {}
    try:
      resp = self.session.put(self.target_url(name), data=body, headers=self.headers(),
                              timeout=self.timeout, **extra)
      ok = 200 <= resp.status_code < 300 and not _is_html(resp)
    except Exception:      # 网络异常一律当成"下次再说"，绝不冒泡到控制回路
      return False
    if ok:
      try:
        os.remove(path)
      except OSError:
        pass
    return ok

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