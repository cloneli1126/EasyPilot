#!/usr/bin/env python3
"""EasyPilot 功能日志的参考接收端 —— 只用标准库，丢到自己服务器上就能跑。

    python3 epl_log_server.py --dir /srv/epl --token '一串随机' --port 8787

设备侧的对应参数（openpilot 的 Params）：

    param set EplLogEnabled   1
    param set EplLogUploadUrl  'http://<你的服务器>:8787/epl'
    param set EplLogUploadToken '一串随机'
    param set EplLogUploadNow 1          # 立刻推一次，不用等 60s

协议（和 src/features/telemetry/epl_upload.py 一一对应，改一处要改两处）：

    PUT  /<url path>/<device>/<name>.jsonl.gz     body=gzip(jsonl)，Bearer 鉴权
    GET  /<url path>/_list?device=&since=         {"files":[{"name","size","mtime"}]}
    GET  /<url path>/_file/<device>/<name>        解压后的 JSONL（浏览器里直接能看）
    GET  /<url path>/_raw/<device>/<name>         原始 .gz
    GET  /                                        文件列表页

安全：给了 `--token` 就要求 `Authorization: Bearer <token>`（PUT 与两个 GET 都要求）。
反向代理上 HTTPS 请自己配 nginx/caddy；设备端只发明文 HTTP 时，token 会在链路上可见，
建议只在内网或 VPN 里这么用。

生产部署见 `server/deploy/README.md`：默认只监听 127.0.0.1，由 Caddy 在 443 上反代，
设备端用 `https://<host>/epl` + 自签 CA（`EplLogUploadCa` 指向那张 root.crt）。
"""

import argparse
import gzip
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

MAX_BODY = 64 * 1024 * 1024
SAFE = re.compile(r"[^A-Za-z0-9._-]")

CONFIG = {"dir": ".", "token": "", "prefix": ""}


def safe_part(name: str) -> str:
  """只允许文件名安全字符，顺便挡掉 `..`。"""
  return SAFE.sub("_", name)[:200]


def store_path(rel_path: str) -> str:
  parts = [safe_part(p) for p in rel_path.split("/") if p and p not in (".", "..")]
  return os.path.join(CONFIG["dir"], *parts)


class Handler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"

  # ---------------------------------------------------------------- 工具

  def _auth_ok(self) -> bool:
    if not CONFIG["token"]:
      return True
    got = self.headers.get("Authorization", "")
    return got == "Bearer " + CONFIG["token"]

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

  def _strip_prefix(self) -> str:
    path = unquote(urlparse(self.path).path)
    prefix = CONFIG["prefix"]
    if prefix and path.startswith(prefix):
      path = path[len(prefix):]
    return path.lstrip("/")

  def log_message(self, fmt, *args):   # 少点噪音，只留一行
    print(f"{self.address_string()} {fmt % args}")

  # ---------------------------------------------------------------- 动词

  def do_PUT(self):  # noqa: N802
    if not self._auth_ok():
      return self._text(401, "bad token\n")
    rel = self._strip_prefix()
    if not rel or rel.endswith("/"):
      return self._text(400, "need /<device>/<name>\n")
    length = int(self.headers.get("Content-Length", "0"))
    if length <= 0 or length > MAX_BODY:
      return self._text(413, "bad length\n")
    body = self.rfile.read(length)

    dest = store_path(rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    with open(tmp, "wb") as f:
      f.write(body)
    os.replace(tmp, dest)
    print(f"stored {rel} ({len(body)} bytes)")

    # 顺手校验一下确实是 gzip，避免上传端配错编码后默默存垃圾
    try:
      with gzip.open(dest, "rb") as f:
        f.read(1)
    except OSError:
      print(f"WARN {rel} 不是合法 gzip")
    return self._text(201, "ok\n")

  def do_GET(self):  # noqa: N802
    url = urlparse(self.path)
    qs = parse_qs(url.query)
    rel = self._strip_prefix()

    if rel in ("", "_index"):
      return self._index_page()

    if rel == "_list":
      if not self._auth_ok():
        return self._text(401, "bad token\n")
      return self._list(qs)

    for kind in ("_file", "_raw"):
      if rel.startswith(kind + "/"):
        if not self._auth_ok():
          return self._text(401, "bad token\n")
        return self._serve(kind == "_raw", rel[len(kind) + 1:])

    return self._not_found()

  # ---------------------------------------------------------------- 实现

  def _list(self, qs) -> None:
    want = safe_part(qs.get("device", [""])[0])
    since = qs.get("since", [""])[0]
    roots = []
    if want:
      roots.append((want, os.path.join(CONFIG["dir"], want)))
    elif os.path.isdir(CONFIG["dir"]):
      for name in sorted(os.listdir(CONFIG["dir"])):
        path = os.path.join(CONFIG["dir"], name)
        if os.path.isdir(path):
          roots.append((name, path))
    files = []
    for device, root in roots:
      if not os.path.isdir(root):
        continue
      for name in sorted(os.listdir(root)):
        if not name.endswith(".jsonl.gz"):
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
    return self._json(200, {"files": files, "device": want})

  def _serve(self, raw: bool, rel: str) -> None:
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
    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8" if not raw else
                     "application/gzip")
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def _index_page(self) -> None:
    rows = []
    for device in sorted(os.listdir(CONFIG["dir"])) if os.path.isdir(CONFIG["dir"]) else []:
      droot = os.path.join(CONFIG["dir"], device)
      if not os.path.isdir(droot):
        continue
      for name in sorted(os.listdir(droot)):
        if not name.endswith(".jsonl.gz"):
          continue
        st = os.stat(os.path.join(droot, name))
        link = f"{CONFIG['prefix']}/_file/{device}/{name}"
        rows.append(f"<li><a href=\"{link}\">{device}/{name}</a> "
                    f"<small>{st.st_size}B {time.strftime('%m-%d %H:%M', time.localtime(st.st_mtime))}</small></li>")
    html = ("<!doctype html><meta charset=utf-8><title>EasyPilot logs</title>"
            "<h3>EasyPilot 功能日志</h3><ul>" + ("".join(rows) or "<li>（空）</li>") + "</ul>")
    return self._text(200, html, "text/html; charset=utf-8")


def main() -> int:
  ap = argparse.ArgumentParser(description="EasyPilot 功能日志接收端（标准库实现）")
  ap.add_argument("--dir", default="./epl-logs", help="文件落盘目录（默认 ./epl-logs）")
  ap.add_argument("--token", default=os.environ.get("EPL_TOKEN", ""),
                  help="Bearer token；留空则不鉴权（仅限内网）")
  ap.add_argument("--port", type=int, default=8787)
  ap.add_argument("--host", default="0.0.0.0")
  ap.add_argument("--prefix", default="",
                  help="URL 前缀，例如 /epl 时设备端填 http://host:8787/epl")
  args = ap.parse_args()

  CONFIG["dir"] = os.path.abspath(args.dir)
  CONFIG["token"] = args.token
  CONFIG["prefix"] = args.prefix.rstrip("/")
  os.makedirs(CONFIG["dir"], exist_ok=True)

  srv = ThreadingHTTPServer((args.host, args.port), Handler)
  print(f"listening on http://{args.host}:{args.port}{CONFIG['prefix'] or '/'} -> {CONFIG['dir']}")
  print("auth:", "bearer" if CONFIG["token"] else "OFF (内网才这么用)")
  try:
    srv.serve_forever()
  except KeyboardInterrupt:
    pass
  return 0


if __name__ == "__main__":
  raise SystemExit(main())