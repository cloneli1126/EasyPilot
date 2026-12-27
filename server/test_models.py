#!/usr/bin/env python3
"""模型发布相关测试：服务端 /models.json 与 /models/<id>/<file> 路由 + make_model_catalog.py。

    python3 server/test_models.py

覆盖：列表与文件公开可读、Range 续传/416、路径穿越与非法 id 拒绝、404、
以及发布目录 → models.json 的生成、--check 检测、缺主文件/空目录报错。
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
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


def _load_catalog_tool():
  path = os.path.join(REPO, "tools", "make_model_catalog.py")
  spec = importlib.util.spec_from_file_location("make_model_catalog", path)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


class ModelsRouteTest(unittest.TestCase):
  FILE_BYTES = b"0123456789abcdef"

  @classmethod
  def setUpClass(cls):
    cls.tmp = tempfile.mkdtemp(prefix="epl_models_route_")
    cls.data_dir = os.path.join(cls.tmp, "data")
    cls.models_dir = os.path.join(cls.data_dir, "_models")
    os.makedirs(os.path.join(cls.models_dir, "models", "m1"), exist_ok=True)
    with open(os.path.join(cls.models_dir, "models", "m1", "driving_vision_tinygrad.pkl"), "wb") as f:
      f.write(cls.FILE_BYTES)
    with open(os.path.join(cls.models_dir, "models.json"), "w", encoding="utf-8") as f:
      json.dump({"schema": 1, "pipeline": "openpilot-0.10", "models": [{"id": "m1"}]}, f)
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

  # ---------------------------------------------------------------- 列表

  def test_catalog_public_and_json(self):
    code, body, hdrs = self.req("/models.json")
    self.assertEqual(code, 200)
    self.assertIn("application/json", hdrs.get("Content-Type", ""))
    self.assertEqual(json.loads(body)["models"][0]["id"], "m1")

  def test_catalog_missing_404(self):
    old = epl_backend.CONFIG["models_dir"]
    empty = os.path.join(self.tmp, "empty_models")
    os.makedirs(empty, exist_ok=True)
    epl_backend.CONFIG["models_dir"] = empty
    try:
      code, _, _ = self.req("/models.json")
      self.assertEqual(code, 404)
    finally:
      epl_backend.CONFIG["models_dir"] = old

  # ---------------------------------------------------------------- 文件 + Range

  def test_file_full(self):
    code, body, hdrs = self.req("/models/m1/driving_vision_tinygrad.pkl")
    self.assertEqual(code, 200)
    self.assertEqual(body, self.FILE_BYTES)
    self.assertEqual(hdrs.get("Accept-Ranges"), "bytes")
    self.assertEqual(hdrs.get("Content-Length"), str(len(self.FILE_BYTES)))

  def test_range_open_ended(self):
    code, body, hdrs = self.req("/models/m1/driving_vision_tinygrad.pkl", {"Range": "bytes=4-"})
    self.assertEqual(code, 206)
    self.assertEqual(body, self.FILE_BYTES[4:])
    self.assertEqual(hdrs.get("Content-Range"), f"bytes 4-{len(self.FILE_BYTES) - 1}/{len(self.FILE_BYTES)}")

  def test_range_closed(self):
    code, body, hdrs = self.req("/models/m1/driving_vision_tinygrad.pkl", {"Range": "bytes=4-9"})
    self.assertEqual(code, 206)
    self.assertEqual(body, self.FILE_BYTES[4:10])
    self.assertEqual(hdrs.get("Content-Range"), f"bytes 4-9/{len(self.FILE_BYTES)}")

  def test_range_suffix(self):
    code, body, _ = self.req("/models/m1/driving_vision_tinygrad.pkl", {"Range": "bytes=-4"})
    self.assertEqual(code, 206)
    self.assertEqual(body, self.FILE_BYTES[-4:])

  def test_range_unsatisfiable_416(self):
    code, _, hdrs = self.req("/models/m1/driving_vision_tinygrad.pkl", {"Range": "bytes=99-"})
    self.assertEqual(code, 416)
    self.assertEqual(hdrs.get("Content-Range"), f"bytes */{len(self.FILE_BYTES)}")

  # ---------------------------------------------------------------- 路径安全 / 404

  def test_traversal_and_bad_paths_rejected(self):
    cases = [
      "/models/../secret.txt",
      "/models/%2e%2e/secret.txt",
      "/models/m1/..%2f..%2fsecret.txt",
      "/models/m1/../../secret.txt",
      "/models/m1/sub/file.pkl",
      "/models/.hidden/driving_vision_tinygrad.pkl",
      "/models/m1/.hidden",
      "/models/m1/",
      "/models/m1/missing.pkl",
      "/models/unknown/driving_vision_tinygrad.pkl",
      "/models.json/../secret.txt",
    ]
    for path in cases:
      with self.subTest(path):
        code, body, _ = self.req(path)
        self.assertEqual(code, 404)
        self.assertNotIn(b"TOP SECRET", body)


class CatalogGenTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="epl_catalog_gen_")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.tool = _load_catalog_tool()
    self.root = os.path.join(self.tmp, "pub")
    os.makedirs(os.path.join(self.root, "models", "alpha"), exist_ok=True)
    os.makedirs(os.path.join(self.root, "models", "beta"), exist_ok=True)
    self.main_bytes = b"alpha-main-model"
    self.warp_bytes = b"warp-model-bytes"
    self.beta_bytes = b"beta-main"
    self.required = {
      "driving_vision_tinygrad.pkl": self.main_bytes,
      "driving_policy_tinygrad.pkl": b"alpha-policy",
      "driving_vision_metadata.pkl": b"alpha-vmeta",
      "driving_policy_metadata.pkl": b"alpha-pmeta",
    }
    for name, data in self.required.items():
      self._write(f"alpha/{name}", data)
    self._write("alpha/driving_warp_1928x1208_tinygrad.pkl", self.warp_bytes)
    for name in self.required:
      self._write(f"beta/{name}", (self.beta_bytes if name == "driving_vision_tinygrad.pkl" else b"beta-" + name.encode()))
    with open(os.path.join(self.root, "models", "alpha", "model.json"), "w", encoding="utf-8") as f:
      json.dump({"name": "阿尔法", "version": "2026-12", "description": "稳定"}, f, ensure_ascii=False)

  def _write(self, rel, data):
    with open(os.path.join(self.root, "models", rel), "wb") as f:
      f.write(data)

  def run_main(self, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
      code = self.tool.main([str(self.root), *argv])
    return code, out.getvalue()

  def test_generate_and_check(self):
    code, out = self.run_main()
    self.assertEqual(code, 0, out)
    catalog_path = os.path.join(self.root, "models.json")
    with open(catalog_path, "r", encoding="utf-8") as f:
      cat = json.load(f)
    self.assertEqual((cat["schema"], cat["pipeline"]), (1, "openpilot-0.10"))
    self.assertIn("updated_at", cat)
    self.assertEqual([m["id"] for m in cat["models"]], ["alpha", "beta"])

    alpha, beta = cat["models"]
    self.assertEqual(alpha["name"], "阿尔法")
    self.assertEqual(alpha["version"], "2026-12")
    self.assertEqual(alpha["description"], "稳定")
    # 0.10.x 四件套按固定顺序排在最前，额外文件随后
    self.assertEqual([f["name"] for f in alpha["files"][:4]], list(self.required))
    self.assertEqual(alpha["files"][0]["url"], "models/alpha/driving_vision_tinygrad.pkl")
    self.assertEqual(alpha["files"][0]["sha256"], hashlib.sha256(self.main_bytes).hexdigest())
    self.assertEqual(alpha["files"][0]["size"], len(self.main_bytes))
    self.assertEqual(alpha["files"][4]["name"], "driving_warp_1928x1208_tinygrad.pkl")
    self.assertEqual(beta["name"], "beta")  # 没 model.json 时名字用 id

    # 生成的列表能被设备端解析器接受
    import sys
    models_src = os.path.join(REPO, "src", "features", "models")
    if models_src not in sys.path:
      sys.path.insert(0, models_src)
    import epl_models as em
    entries = em.parse_catalog(cat, "https://example.test/epl/models.json")
    self.assertEqual(entries[0].files[0].url, "https://example.test/epl/models/alpha/driving_vision_tinygrad.pkl")

    code, out = self.run_main("--check")
    self.assertEqual(code, 0, out)

  def test_check_detects_change(self):
    self.assertEqual(self.run_main()[0], 0)
    self._write("beta/driving_vision_tinygrad.pkl", b"beta-main-v2")
    code, out = self.run_main("--check")
    self.assertEqual(code, 1, out)
    self.assertIn("OUTDATED", out)
    # 重新生成后恢复一致
    self.assertEqual(self.run_main()[0], 0)
    self.assertEqual(self.run_main("--check")[0], 0)

  def test_check_without_catalog(self):
    code, out = self.run_main("--check")
    self.assertEqual(code, 1)
    self.assertIn("OUTDATED", out)

  def test_missing_required_pkl_rejected(self):
    os.makedirs(os.path.join(self.root, "models", "broken"), exist_ok=True)
    for name in ("driving_vision_tinygrad.pkl", "driving_policy_tinygrad.pkl",
                 "driving_vision_metadata.pkl"):
      self._write(f"broken/{name}", b"xx")
    code, out = self.run_main()
    self.assertEqual(code, 1)
    self.assertIn("driving_policy_metadata.pkl", out)
    self.assertFalse(os.path.exists(os.path.join(self.root, "models.json")))

  def test_empty_models_dir_rejected(self):
    empty = os.path.join(self.tmp, "empty_pub")
    os.makedirs(os.path.join(empty, "models"), exist_ok=True)
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
      code = self.tool.main([empty])
    self.assertEqual(code, 1, out.getvalue())

  def test_bad_model_dir_name_rejected(self):
    os.makedirs(os.path.join(self.root, "models", "-bad"), exist_ok=True)
    self._write("-bad/driving_vision_tinygrad.pkl", b"x")
    code, out = self.run_main()
    self.assertEqual(code, 1, out)


if __name__ == "__main__":
  unittest.main(verbosity=2)
