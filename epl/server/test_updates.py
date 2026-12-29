#!/usr/bin/env python3
"""在线更新补丁测试：服务端 /updates 路由 + make_update_patch.py 生成 + 设备清单解析。"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import epl_backend

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


def free_port() -> int:
  s = socket.socket()
  s.bind(("127.0.0.1", 0))
  port = s.getsockname()[1]
  s.close()
  return port


def _load_tool(name, filename):
  path = os.path.join(REPO, "tools", filename)
  spec = importlib.util.spec_from_file_location(name, path)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


class UpdatesRouteTest(unittest.TestCase):
  FILE_BYTES = b"0123456789abcdef-patch-file"

  @classmethod
  def setUpClass(cls):
    cls.tmp = tempfile.mkdtemp(prefix="epl_updates_route_")
    cls.data_dir = os.path.join(cls.tmp, "data")
    cls.updates_dir = os.path.join(cls.data_dir, "_updates")
    os.makedirs(os.path.join(cls.updates_dir, "files", "20261229.1", "selfdrive"), exist_ok=True)
    with open(os.path.join(cls.updates_dir, "files", "20261229.1", "selfdrive", "a.py"), "wb") as f:
      f.write(cls.FILE_BYTES)
    with open(os.path.join(cls.updates_dir, "latest.json"), "w", encoding="utf-8") as f:
      json.dump({"schema": 1, "product": "easypilot", "version": "20261229.1",
                 "files": [{"path": "selfdrive/a.py",
                            "url": "files/20261229.1/selfdrive/a.py",
                            "sha256": hashlib.sha256(cls.FILE_BYTES).hexdigest(),
                            "size": len(cls.FILE_BYTES)}],
                 "removed": []}, f)
    with open(os.path.join(cls.tmp, "secret.txt"), "w", encoding="utf-8") as f:
      f.write("TOP SECRET")
    cls.port = free_port()
    epl_backend.CONFIG.update({
      "dir": cls.data_dir,
      "prefix": "/epl",
      "admin_token": "ADMIN",
      "allowlist": "",
      "quota_bytes": 10 * 1024 * 1024,
      "retention_days": 30,
      "max_body": 8 * 1024 * 1024,
      "models_dir": "",
      "updates_dir": "",
    })
    cls.srv = epl_backend.ThreadingHTTPServer(("127.0.0.1", cls.port), epl_backend.Handler)
    cls.th = threading.Thread(target=cls.srv.serve_forever, daemon=True)
    cls.th.start()
    time.sleep(0.2)

  @classmethod
  def tearDownClass(cls):
    cls.srv.shutdown()
    cls.srv.server_close()
    shutil.rmtree(cls.tmp, ignore_errors=True)

  def req(self, path, headers=None):
    url = f"http://127.0.0.1:{self.port}/epl{path}"
    r = urllib.request.Request(url, headers=headers or {})
    try:
      with urllib.request.urlopen(r, timeout=10) as resp:
        return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
      return e.code, e.read(), dict(e.headers)

  def test_manifest_public_json(self):
    code, body, hdrs = self.req("/updates/latest.json")
    self.assertEqual(code, 200)
    self.assertIn("application/json", hdrs.get("Content-Type", ""))
    self.assertEqual(json.loads(body)["version"], "20261229.1")

  def test_manifest_missing_404(self):
    old = epl_backend.CONFIG["updates_dir"]
    empty = os.path.join(self.tmp, "empty_updates")
    os.makedirs(empty, exist_ok=True)
    epl_backend.CONFIG["updates_dir"] = empty
    try:
      code, _, _ = self.req("/updates/latest.json")
      self.assertEqual(code, 404)
    finally:
      epl_backend.CONFIG["updates_dir"] = old

  def test_file_full_and_range(self):
    code, body, hdrs = self.req("/updates/files/20261229.1/selfdrive/a.py")
    self.assertEqual(code, 200)
    self.assertEqual(body, self.FILE_BYTES)
    self.assertEqual(hdrs.get("Accept-Ranges"), "bytes")
    code, body, hdrs = self.req("/updates/files/20261229.1/selfdrive/a.py", {"Range": "bytes=4-"})
    self.assertEqual(code, 206)
    self.assertEqual(body, self.FILE_BYTES[4:])
    self.assertEqual(hdrs.get("Content-Range"),
                     f"bytes 4-{len(self.FILE_BYTES) - 1}/{len(self.FILE_BYTES)}")

  def test_bad_paths_rejected(self):
    cases = [
      "/updates/files/../secret.txt",
      "/updates/files/%2e%2e/secret.txt",
      "/updates/files/20261229.1/../../../secret.txt",
      "/updates/files/20261229.1/..%2f..%2f..%2fsecret.txt",
      "/updates/files/20261229.1/selfdrive/../../secret.txt",
      "/updates/files/20261229.1/.hidden",
      "/updates/files/..bad/selfdrive/a.py",
      "/updates/files/20261229.1/selfdrive/",
      "/updates/files/20261229.1/selfdrive/missing.py",
      "/updates/files/unknown/selfdrive/a.py",
      "/updates/files/20261229.1/selfdrive/a.py/extra",
    ]
    for path in cases:
      with self.subTest(path):
        code, body, _ = self.req(path)
        self.assertEqual(code, 404)
        self.assertNotIn(b"TOP SECRET", body)


class PatchToolTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="epl_patch_tool_")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.tool = _load_tool("make_update_patch", "make_update_patch.py")
    self.repo = os.path.join(self.tmp, "repo")
    os.makedirs(os.path.join(self.repo, "selfdrive"), exist_ok=True)
    os.makedirs(os.path.join(self.repo, "epl"), exist_ok=True)
    self._write("selfdrive/a.py", "A1\n")
    self._write("selfdrive/old.py", "OLD\n")
    self._write("epl/note.md", "dev note 1\n")
    self._git("init")
    self._git("add", ".")
    self._git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "base")
    self.base = self._git("rev-parse", "HEAD")
    self.out = os.path.join(self.tmp, "pub")

  def _write(self, rel, content):
    path = os.path.join(self.repo, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
      f.write(content)

  def _git(self, *args):
    env = dict(os.environ)
    env.setdefault("GIT_CONFIG_NOSYSTEM", "1")
    proc = subprocess.run(["git", "-C", self.repo, *args], capture_output=True, env=env)
    if proc.returncode != 0:
      # init 默认分支名提示信息不应影响测试；真正失败才抛
      raise AssertionError(proc.stderr.decode("utf-8", "replace"))
    return proc.stdout.decode("utf-8", "replace").strip()

  def run_main(self, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
      code = self.tool.main(list(argv))
    return code, out.getvalue()

  def test_generate_dry_run_apply_check_and_parse(self):
    self._write("selfdrive/a.py", "A2\n")
    self._write("selfdrive/new.py", "NEW\n")
    self._write("epl/note.md", "dev note 2\n")
    os.remove(os.path.join(self.repo, "selfdrive", "old.py"))
    self._write("selfdrive/untracked.py", "U\n")

    common = ["--repo", self.repo, "--base", self.base, "--version", "20261229.1",
              "--title", "测试补丁", "--notes", "改了 a，新增 new/untracked，删 old", "--out", self.out]

    code, text = self.run_main(*common)
    self.assertEqual(code, 0, text)
    self.assertIn("dry-run", text)
    self.assertFalse(os.path.exists(os.path.join(self.out, "latest.json")))

    code, text = self.run_main(*common, "--apply")
    self.assertEqual(code, 0, text)
    manifest_path = os.path.join(self.out, "latest.json")
    with open(manifest_path, "r", encoding="utf-8") as f:
      manifest = json.load(f)
    self.assertEqual((manifest["schema"], manifest["product"], manifest["version"]),
                     (1, "easypilot", "20261229.1"))
    self.assertEqual(manifest["base"], self.base)
    paths = [f["path"] for f in manifest["files"]]
    self.assertEqual(paths, ["selfdrive/a.py", "selfdrive/new.py", "selfdrive/untracked.py"])
    self.assertEqual(manifest["removed"], ["selfdrive/old.py"])
    self.assertNotIn("epl/note.md", paths)
    self.assertFalse(manifest["needs_rebuild"])
    self.assertEqual(manifest["total_size"], len("A2\n") + len("NEW\n") + len("U\n"))
    for entry in manifest["files"]:
      self.assertEqual(entry["url"], f"files/20261229.1/{entry['path']}")
      pub_file = os.path.join(self.out, *entry["url"].split("/"))
      with open(pub_file, "rb") as f:
        data = f.read()
      self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])
      self.assertEqual(len(data), entry["size"])

    code, text = self.run_main("--check", "--out", self.out)
    self.assertEqual(code, 0, text)
    self.assertIn("OK", text)

    # 设备端解析器接受生成的清单，并解析出同源下载地址
    update_src = os.path.join(REPO, "src", "features", "update")
    if update_src not in sys.path:
      sys.path.insert(0, update_src)
    import epl_updater as eu
    parsed = eu.parse_manifest(manifest, "https://example.test/epl/updates/latest.json")
    self.assertEqual(parsed["files"][0]["url"],
                     "https://example.test/epl/updates/files/20261229.1/selfdrive/a.py")
    self.assertEqual(parsed["files"][1]["path"], "selfdrive/new.py")
    self.assertEqual(parsed["removed"], ["selfdrive/old.py"])

  def test_cpp_change_marks_needs_rebuild(self):
    self._write("selfdrive/params_keys.h", "// changed\n")
    code, text = self.run_main("--repo", self.repo, "--base", self.base,
                               "--version", "20261229.2", "--out", self.out, "--apply")
    self.assertEqual(code, 0, text)
    with open(os.path.join(self.out, "latest.json"), "r", encoding="utf-8") as f:
      manifest = json.load(f)
    self.assertTrue(manifest["needs_rebuild"])

  def test_check_detects_tampering(self):
    self._write("selfdrive/a.py", "A3\n")
    code, _ = self.run_main("--repo", self.repo, "--base", self.base,
                            "--version", "20261229.3", "--out", self.out, "--apply")
    self.assertEqual(code, 0)
    target = os.path.join(self.out, "files", "20261229.3", "selfdrive", "a.py")
    self.assertTrue(os.path.isfile(target))
    with open(target, "wb") as f:
      f.write(b"tampered")
    code, text = self.run_main("--check", "--out", self.out)
    self.assertEqual(code, 1)
    self.assertIn("SHA256", text)


if __name__ == "__main__":
  unittest.main(verbosity=2)
