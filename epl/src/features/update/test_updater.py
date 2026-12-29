#!/usr/bin/env python3
"""EasyPilot 在线补丁更新核心与守护进程测试（不依赖 openpilot 运行时）。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from epl_updater import (  # noqa: E402
  MemoryParams, REFRESH_KEY, REQUEST_KEY, ROLLBACK_KEY, STATUS_KEY,
  UpdateError, UpdateManager, download_file, fetch_manifest, load_installed,
  parse_manifest, safe_rel_path,
)
from epl_updaterd import UpdateDaemon  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
  routes: dict[str, bytes] = {}

  def do_GET(self):
    path = urllib.parse.urlparse(self.path).path
    data = self.routes.get(path)
    if data is None:
      self.send_response(404)
      self.end_headers()
      return
    start = 0
    total = len(data)
    status = 200
    rng = self.headers.get("Range")
    if rng and rng.startswith("bytes="):
      spec = rng[len("bytes="):].split("-", 1)[0]
      try:
        start = int(spec)
      except ValueError:
        start = 0
      if 0 <= start < total:
        status = 206
      else:
        self.send_response(416)
        self.send_header("Content-Range", f"bytes */{total}")
        self.end_headers()
        return
    body = data[start:]
    self.send_response(status)
    self.send_header("Content-Length", str(len(body)))
    if status == 206:
      self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
    self.end_headers()
    self.wfile.write(body)

  def log_message(self, fmt, *args):
    pass


class UpdaterTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="epl_update_test_")
    self.root = os.path.join(self.tmp, "tree")
    self.state = os.path.join(self.tmp, "state")
    os.makedirs(os.path.join(self.root, "selfdrive", "ui"), exist_ok=True)
    self.write_tree("selfdrive/ui/existing.py", "OLD\n")
    self.write_tree("selfdrive/legacy.py", "DELETE ME\n")
    _Handler.routes = {}
    self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    self.port = self.server.server_address[1]
    self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
    self.thread.start()
    self.manifest_url = f"http://127.0.0.1:{self.port}/epl/updates/latest.json"

  def tearDown(self):
    self.server.shutdown()
    self.server.server_close()
    self.thread.join(timeout=5)
    shutil.rmtree(self.tmp, ignore_errors=True)

  def write_tree(self, rel, content):
    path = os.path.join(self.root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
      f.write(content)

  def read_tree(self, rel):
    path = os.path.join(self.root, *rel.split("/"))
    with open(path, "r", encoding="utf-8") as f:
      return f.read()

  def publish(self, version, files: dict[str, str], removed=None, title="测试补丁", notes="说明",
              needs_rebuild=None, base_path="/epl/updates"):
    manifest_files = []
    for rel, content in files.items():
      data = content.encode("utf-8")
      _Handler.routes[f"{base_path}/files/{version}/{rel}"] = data
      manifest_files.append({
        "path": rel,
        "url": f"files/{version}/{rel}",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
      })
    obj = {
      "schema": 1,
      "product": "easypilot",
      "version": version,
      "title": title,
      "notes": notes,
      "created_at": "2026-12-29T00:00:00Z",
      "files": manifest_files,
      "removed": list(removed or []),
    }
    if needs_rebuild is not None:
      obj["needs_rebuild"] = needs_rebuild
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    url = f"http://127.0.0.1:{self.port}{base_path}/latest.json"
    _Handler.routes[urllib.parse.urlparse(url).path] = raw
    return url

  def manager(self, params=None):
    return UpdateManager(
      params or MemoryParams(), root=self.root, state_root=self.state,
      manifest_url_override=self.manifest_url, timeout=5, chunk_size=4096,
      now_fn=lambda: 1700000000.0,
    )

  # ---------------------------------------------------------------- 路径/清单

  def test_safe_path_validation(self):
    self.assertEqual(safe_rel_path("selfdrive/ui/a.py"), "selfdrive/ui/a.py")
    for bad in ("", "/abs.py", "../x.py", "a/../b.py", "a\\b.py", "epl/x.py",
                ".git/config", ".hidden", "a/__pycache__/x.py", "a/x.pyc",
                "a//b.py", "./a.py", "C:/x.py"):
      with self.assertRaises(UpdateError, msg=bad):
        safe_rel_path(bad)

  def test_manifest_validation(self):
    url = self.manifest_url
    good = {
      "schema": 1, "product": "easypilot", "version": "20261229.1",
      "files": [{"path": "selfdrive/a.py", "url": "files/20261229.1/selfdrive/a.py",
                 "sha256": "0" * 64, "size": 3}],
      "removed": ["selfdrive/old.py"], "needs_rebuild": False,
    }
    m = parse_manifest(good, url)
    self.assertEqual(m["total_size"], 3)
    self.assertFalse(m["needs_rebuild"])

    bad_cases = []
    obj = dict(good); obj["schema"] = 2; bad_cases.append(obj)
    obj = dict(good); obj["product"] = "other"; bad_cases.append(obj)
    obj = dict(good); obj["version"] = "../evil"; bad_cases.append(obj)
    obj = dict(good); obj["files"] = [dict(good["files"][0], path="../x.py")]; bad_cases.append(obj)
    obj = dict(good); obj["files"] = [dict(good["files"][0], path="epl/x.py")]; bad_cases.append(obj)
    obj = dict(good); obj["files"] = [dict(good["files"][0], sha256="xyz")]; bad_cases.append(obj)
    obj = dict(good); obj["files"] = [dict(good["files"][0], size=-1)]; bad_cases.append(obj)
    obj = dict(good); obj["files"] = [dict(good["files"][0], url="https://evil.example/x")]; bad_cases.append(obj)
    obj = dict(good); obj["files"] = [good["files"][0], good["files"][0]]; bad_cases.append(obj)
    obj = dict(good); obj["removed"] = ["selfdrive/a.py"]; bad_cases.append(obj)
    for bad in bad_cases:
      with self.assertRaises(UpdateError):
        parse_manifest(bad, url)

    obj = dict(good, files=[dict(good["files"][0], path="common/params_keys.h")])
    self.assertTrue(parse_manifest(obj, url)["needs_rebuild"])

  # ---------------------------------------------------------------- 主流程

  def test_check_install_up_to_date_rollback(self):
    self.manifest_url = self.publish(
      "20261229.1",
      {
        "selfdrive/ui/existing.py": "NEW\n",
        "selfdrive/controls/new.py": "print('new')\n",
      },
      removed=["selfdrive/legacy.py"],
      title="首个补丁", notes="两处改动",
    )
    params = MemoryParams()
    mgr = self.manager(params)

    chk = mgr.check()
    self.assertTrue(chk["ok"])
    self.assertEqual(chk["state"], "available")
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "OLD\n")
    self.assertTrue(os.path.isfile(os.path.join(self.root, "selfdrive", "legacy.py")))
    st = json.loads(params.kv[STATUS_KEY])
    self.assertEqual(st["latest"], "20261229.1")
    self.assertEqual(st["installed"], "")
    self.assertEqual(st["files"], 2)
    self.assertEqual(st["size"], len("NEW\n") + len("print('new')\n"))

    res = mgr.install()
    self.assertTrue(res["ok"], res)
    self.assertEqual(res["state"], "done")
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "NEW\n")
    self.assertEqual(self.read_tree("selfdrive/controls/new.py"), "print('new')\n")
    self.assertFalse(os.path.exists(os.path.join(self.root, "selfdrive", "legacy.py")))
    inst = load_installed(self.state)
    self.assertEqual(inst["version"], "20261229.1")
    self.assertTrue(os.path.isfile(os.path.join(inst["backup_dir"], "meta.json")))
    backup_existing = os.path.join(inst["backup_dir"], "files", "selfdrive", "ui", "existing.py")
    with open(backup_existing, "r", encoding="utf-8") as f:
      self.assertEqual(f.read(), "OLD\n")
    st = json.loads(params.kv[STATUS_KEY])
    self.assertEqual(st["state"], "done")
    self.assertEqual(st["installed"], "20261229.1")
    self.assertTrue(st["can_rollback"])
    self.assertFalse(os.path.exists(os.path.join(self.state, "staging", "20261229.1")))

    chk2 = mgr.check()
    self.assertEqual(chk2["state"], "up_to_date")
    res2 = mgr.install()
    self.assertEqual(res2["state"], "up_to_date")

    rb = mgr.rollback()
    self.assertTrue(rb["ok"], rb)
    self.assertEqual(rb["state"], "done")
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "OLD\n")
    self.assertFalse(os.path.exists(os.path.join(self.root, "selfdrive", "controls", "new.py")))
    self.assertEqual(self.read_tree("selfdrive/legacy.py"), "DELETE ME\n")
    self.assertEqual(load_installed(self.state), {})
    st = json.loads(params.kv[STATUS_KEY])
    self.assertEqual(st["state"], "done")
    self.assertFalse(st["can_rollback"])
    self.assertIn("回滚", st["message"])

  def test_checksum_failure_leaves_tree_untouched(self):
    url = self.publish("20261229.1", {"selfdrive/ui/existing.py": "NEW\n"})
    raw = json.loads(_Handler.routes[urllib.parse.urlparse(url).path])
    raw["files"][0]["sha256"] = "f" * 64
    _Handler.routes[urllib.parse.urlparse(url).path] = json.dumps(raw).encode("utf-8")
    params = MemoryParams()
    res = self.manager(params).install()
    self.assertFalse(res["ok"])
    self.assertIn("SHA256", res["message"])
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "OLD\n")
    self.assertEqual(load_installed(self.state), {})
    st = json.loads(params.kv[STATUS_KEY])
    self.assertEqual(st["state"], "error")

  def test_apply_failure_rolls_back(self):
    # blocked 是普通文件，补丁想把 blocked/b.py 写进去 -> 第二个文件应用失败
    self.write_tree("blocked", "file, not dir\n")
    self.publish("20261229.1", {
      "selfdrive/ui/existing.py": "NEW\n",
      "blocked/b.py": "x\n",
    })
    params = MemoryParams()
    res = self.manager(params).install()
    self.assertFalse(res["ok"])
    self.assertIn("已回滚", res["message"])
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "OLD\n")
    self.assertEqual(load_installed(self.state), {})
    self.assertFalse(os.path.exists(os.path.join(self.root, "blocked", "b.py")))

  def test_onroad_refuses_install(self):
    self.publish("20261229.1", {"selfdrive/ui/existing.py": "NEW\n"})
    params = MemoryParams({"IsOnroad": b"1"})
    res = self.manager(params).install()
    self.assertFalse(res["ok"])
    self.assertIn("行车中", res["message"])
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "OLD\n")

  # ---------------------------------------------------------------- 下载 / 守护

  def test_download_resume(self):
    data = b"0123456789" * 1000
    path = "/epl/updates/files/v1/resume.bin"
    _Handler.routes[path] = data
    url = f"http://127.0.0.1:{self.port}{path}"
    dest = os.path.join(self.tmp, "dl", "resume.bin")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest + ".part", "wb") as f:
      f.write(data[:1234])
    download_file(url, dest, hashlib.sha256(data).hexdigest(), len(data),
                  timeout=5, chunk_size=777)
    with open(dest, "rb") as f:
      self.assertEqual(f.read(), data)
    self.assertFalse(os.path.exists(dest + ".part"))

  def test_daemon_tick_and_initial_idle(self):
    self.publish("20261229.1", {"selfdrive/ui/existing.py": "NEW\n"})
    # 预置计数器不应在守护进程首次启动时触发动作
    params = MemoryParams({REFRESH_KEY: b"3", REQUEST_KEY: b"7", ROLLBACK_KEY: b"0"})
    daemon = UpdateDaemon(params, root=self.root, state_root=self.state,
                          manifest_url_override=self.manifest_url, timeout=5)
    out = daemon.tick()
    self.assertEqual(out["action"], "idle")
    self.assertIn(STATUS_KEY, params.kv)
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "OLD\n")

    params.put(REFRESH_KEY, 4)
    out = daemon.tick()
    self.assertEqual(out["action"], "check")
    self.assertEqual(out["result"]["state"], "available")

    params.put(REQUEST_KEY, 8)
    out = daemon.tick()
    self.assertEqual(out["action"], "install")
    self.assertEqual(out["result"]["state"], "done")
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "NEW\n")

    params.put(ROLLBACK_KEY, 1)
    out = daemon.tick()
    self.assertEqual(out["action"], "rollback")
    self.assertTrue(out["result"]["ok"])
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "OLD\n")

  def test_auto_reboot_after_install_and_rollback(self):
    self.publish("20261229.1", {"selfdrive/ui/existing.py": "NEW\n"})
    params = MemoryParams()
    reboots = []

    def fake_reboot():
      reboots.append(1)
      return True

    daemon = UpdateDaemon(params, root=self.root, state_root=self.state,
                          manifest_url_override=self.manifest_url, timeout=5,
                          reboot_fn=fake_reboot)
    self.assertEqual(daemon.tick()["action"], "idle")
    params.put(REQUEST_KEY, 1)
    out = daemon.tick()
    self.assertEqual(out["action"], "install")
    self.assertTrue(out["result"]["ok"], out)
    self.assertTrue(out["result"]["needs_reboot"])
    self.assertTrue(out.get("reboot"))
    self.assertEqual(len(reboots), 1)
    st = json.loads(params.kv[STATUS_KEY])
    self.assertTrue(st["needs_reboot"])
    self.assertIn("自动重启", st["message"])

    params.put(ROLLBACK_KEY, 1)
    out = daemon.tick()
    self.assertEqual(out["action"], "rollback")
    self.assertTrue(out["result"]["ok"], out)
    self.assertTrue(out.get("reboot"))
    self.assertEqual(len(reboots), 2)
    self.assertEqual(self.read_tree("selfdrive/ui/existing.py"), "OLD\n")

  def test_needs_rebuild_removes_prebuilt_and_skips_reboot_for_empty_patch(self):
    with open(os.path.join(self.root, "prebuilt"), "w", encoding="utf-8") as f:
      f.write("marker\n")
    self.publish("20261229.1", {"common/params_keys.h": "// new key\n"}, needs_rebuild=True)
    params = MemoryParams()
    reboots = []
    daemon = UpdateDaemon(params, root=self.root, state_root=self.state,
                          manifest_url_override=self.manifest_url, timeout=5,
                          reboot_fn=lambda: reboots.append(1) or True)
    daemon.tick()
    params.put(REQUEST_KEY, 1)
    out = daemon.tick()
    self.assertTrue(out["result"]["ok"], out)
    self.assertTrue(out.get("reboot"))
    self.assertIn("重新编译", out["result"]["message"])
    self.assertFalse(os.path.exists(os.path.join(self.root, "prebuilt")))
    self.assertEqual(len(reboots), 1)

    # 回滚同样需要重编：先模拟重启后的构建重新生成标记，再确认回滚会移除它
    with open(os.path.join(self.root, "prebuilt"), "w", encoding="utf-8") as f:
      f.write("marker\n")
    params.put(ROLLBACK_KEY, 1)
    out = daemon.tick()
    self.assertTrue(out["result"]["ok"], out)
    self.assertTrue(out.get("reboot"))
    self.assertFalse(os.path.exists(os.path.join(self.root, "prebuilt")))
    self.assertEqual(len(reboots), 2)

    # 无文件变化的引导清单只记录版本，不重启
    self.publish("20261229.2", {})
    params2 = MemoryParams()
    reboots2 = []
    daemon2 = UpdateDaemon(params2, root=self.root, state_root=os.path.join(self.tmp, "state2"),
                           manifest_url_override=self.manifest_url, timeout=5,
                           reboot_fn=lambda: reboots2.append(1) or True)
    daemon2.tick()
    params2.put(REQUEST_KEY, 1)
    out = daemon2.tick()
    self.assertTrue(out["result"]["ok"], out)
    self.assertFalse(out["result"]["needs_reboot"])
    self.assertNotIn("reboot", out)
    self.assertEqual(reboots2, [])
    self.assertIn("无需重启", out["result"]["message"])

  def test_pure_python_patch_keeps_prebuilt_and_pending_reboot_waits_offroad(self):
    with open(os.path.join(self.root, "prebuilt"), "w", encoding="utf-8") as f:
      f.write("marker\n")
    self.publish("20261229.1", {"selfdrive/ui/existing.py": "NEW\n"})
    params = MemoryParams()
    reboots = []
    daemon = UpdateDaemon(params, root=self.root, state_root=self.state,
                          manifest_url_override=self.manifest_url, timeout=5,
                          reboot_fn=lambda: reboots.append(1) or True)
    daemon.tick()
    params.put(REQUEST_KEY, 1)
    out = daemon.tick()
    self.assertTrue(out.get("reboot"))
    self.assertTrue(os.path.isfile(os.path.join(self.root, "prebuilt")))
    self.assertEqual(len(reboots), 1)

    # 安装完成后发现车辆启动：等待停车后再自动重启
    daemon._pending_reboot = True
    params.kv["IsOnroad"] = b"1"
    out = daemon.tick()
    self.assertEqual(out["action"], "wait_reboot")
    self.assertEqual(len(reboots), 1)
    params.kv["IsOnroad"] = b"0"
    out = daemon.tick()
    self.assertEqual(out["action"], "reboot")
    self.assertEqual(len(reboots), 2)

  def test_fetch_manifest_friendly_error(self):
    with self.assertRaises(UpdateError) as ctx:
      fetch_manifest(f"http://127.0.0.1:{self.port}/missing.json", timeout=2)
    self.assertIn("HTTP 404", str(ctx.exception))


if __name__ == "__main__":
  unittest.main()
