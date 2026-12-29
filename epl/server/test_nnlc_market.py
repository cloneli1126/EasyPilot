#!/usr/bin/env python3
"""NNLC 市场后端路由测试：注册/上传/按车型列表/下载计数/点赞/校验/管理员删除。"""

from __future__ import annotations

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
ROOT = os.path.dirname(REPO)
CAR_FP = "BYD_TANG_DMI_21"
BUILTIN_JSON = os.path.join(ROOT, "opendbc_repo", "opendbc", "car", "byd",
                            "nnlc_weights", CAR_FP + ".json")


def free_port() -> int:
  s = socket.socket()
  s.bind(("127.0.0.1", 0))
  port = s.getsockname()[1]
  s.close()
  return port


class NnlcMarketRouteTest(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.tmp = tempfile.mkdtemp(prefix="epl_nnlc_route_")
    cls.data_dir = os.path.join(cls.tmp, "data")
    os.makedirs(cls.data_dir, exist_ok=True)
    cls.port = free_port()
    epl_backend.CONFIG.update({
      "dir": cls.data_dir,
      "prefix": "/epl",
      "admin_token": "ADMIN",
      "allowlist": "",
      "quota_bytes": 10 * 1024 * 1024,
      "retention_days": 30,
      "max_body": 8 * 1024 * 1024,
      "updates_dir": "",
    })
    cls.srv = epl_backend.ThreadingHTTPServer(("127.0.0.1", cls.port), epl_backend.Handler)
    cls.th = threading.Thread(target=cls.srv.serve_forever, daemon=True)
    cls.th.start()
    time.sleep(0.2)
    with open(BUILTIN_JSON, "r", encoding="utf-8") as f:
      cls.model = json.load(f)

  @classmethod
  def tearDownClass(cls):
    cls.srv.shutdown()
    cls.srv.server_close()
    shutil.rmtree(cls.tmp, ignore_errors=True)

  def req(self, method, path, body=None, token="", admin=False, raw_body=None):
    url = f"http://127.0.0.1:{self.port}/epl{path}"
    data = raw_body
    headers = {}
    if body is not None:
      data = json.dumps(body).encode("utf-8")
      headers["Content-Type"] = "application/json"
    if token:
      headers["Authorization"] = "Bearer " + token
    if admin:
      headers["Authorization"] = "Bearer ADMIN"
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
      with urllib.request.urlopen(r, timeout=10) as resp:
        return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
      return e.code, e.read(), dict(e.headers)

  def register(self, dongle_id):
    code, body, _ = self.req("POST", "/_register",
                             {"dongle_id": dongle_id, "device": "EasyPilot"})
    self.assertEqual(code, 200, body)
    return json.loads(body)["token"]

  def upload(self, token, car=CAR_FP, name="唐自定义", model=None, description="测试"):
    code, body, _ = self.req("POST", "/nnlc/models", {
      "car": car, "name": name, "description": description,
      "model": model if model is not None else self.model,
    }, token=token)
    return code, json.loads(body) if body else {}

  def test_full_market_flow(self):
    tok_a = self.register("deviceA")
    tok_b = self.register("deviceB")
    tok_c = self.register("deviceC")

    # 上传
    code, data = self.upload(tok_a)
    self.assertEqual(code, 201, data)
    self.assertFalse(data["duplicate"])
    mid = data["model"]["id"]
    self.assertEqual(data["model"]["car"], CAR_FP)
    self.assertEqual(data["model"]["likes"], 0)
    self.assertEqual(data["model"]["downloads"], 0)
    self.assertNotIn("deviceA", json.dumps(data))

    # 重复上传返回已有模型（同车型 + 同 sha）
    code, dup = self.upload(tok_b)
    self.assertEqual(code, 200, dup)
    self.assertTrue(dup["duplicate"])
    self.assertEqual(dup["model"]["id"], mid)

    # 列表按车型过滤，公开无 token 也可看
    code, body, _ = self.req("GET", f"/nnlc/models?car={CAR_FP}")
    self.assertEqual(code, 200)
    listed = json.loads(body)
    self.assertEqual(listed["count"], 1)
    self.assertEqual(listed["models"][0]["id"], mid)
    self.assertNotIn("liked", listed["models"][0])

    code, body, _ = self.req("GET", "/nnlc/models?car=OTHER_CAR")
    self.assertEqual(json.loads(body)["count"], 0)

    # 下载必须带设备 token；下载后计数按唯一设备
    code, _, _ = self.req("GET", f"/nnlc/models/{mid}/file")
    self.assertEqual(code, 401)
    code, body, hdrs = self.req("GET", f"/nnlc/models/{mid}/file", token=tok_b)
    self.assertEqual(code, 200)
    self.assertIn("application/json", hdrs.get("Content-Type", ""))
    self.assertEqual(json.loads(body)["input_size"], 18)
    self.req("GET", f"/nnlc/models/{mid}/file", token=tok_b)  # 同一设备再下
    code, body, _ = self.req("GET", "/nnlc/models", token=tok_b)
    self.assertEqual(json.loads(body)["models"][0]["downloads"], 1)
    self.req("GET", f"/nnlc/models/{mid}/file", token=tok_c)
    code, body, _ = self.req("GET", "/nnlc/models", token=tok_b)
    self.assertEqual(json.loads(body)["models"][0]["downloads"], 2)
    self.assertFalse(json.loads(body)["models"][0]["liked"])

    # 点赞/取消/切换/幂等
    code, body, _ = self.req("POST", f"/nnlc/models/{mid}/like", {"like": True}, token=tok_b)
    self.assertEqual(code, 200)
    self.assertEqual(json.loads(body), {"ok": True, "liked": True, "likes": 1})
    code, body, _ = self.req("POST", f"/nnlc/models/{mid}/like", {"like": True}, token=tok_b)
    self.assertEqual(json.loads(body)["likes"], 1)
    code, body, _ = self.req("GET", "/nnlc/models", token=tok_b)
    self.assertTrue(json.loads(body)["models"][0]["liked"])
    code, body, _ = self.req("POST", f"/nnlc/models/{mid}/like", {"like": False}, token=tok_b)
    self.assertEqual(json.loads(body)["likes"], 0)
    code, body, _ = self.req("POST", f"/nnlc/models/{mid}/like", {}, token=tok_b)
    self.assertEqual(json.loads(body), {"ok": True, "liked": True, "likes": 1})

    # 管理员删除；普通设备不能删
    code, _, _ = self.req("DELETE", f"/nnlc/models/{mid}", token=tok_b)
    self.assertEqual(code, 401)
    code, body, _ = self.req("DELETE", f"/nnlc/models/{mid}", admin=True)
    self.assertEqual(code, 200)
    self.assertTrue(json.loads(body)["ok"])
    code, body, _ = self.req("GET", "/nnlc/models")
    self.assertEqual(json.loads(body)["count"], 0)
    code, _, _ = self.req("GET", f"/nnlc/models/{mid}/file", token=tok_b)
    self.assertEqual(code, 404)

  def test_validation_and_auth(self):
    tok = self.register("validator")
    code, data = self.upload(tok, model={"input_size": 1})
    self.assertEqual(code, 400)
    self.assertIn("input_size", data["error"])
    code, data = self.upload(tok, car="../evil")
    self.assertEqual(code, 400)
    code, data = self.upload(tok, name="  ")
    self.assertEqual(code, 400)
    code, _, _ = self.req("POST", "/nnlc/models", {"car": CAR_FP, "name": "x", "model": self.model})
    self.assertEqual(code, 401)
    code, _, _ = self.req("POST", f"/nnlc/models/nope/like", {"like": True}, token=tok)
    self.assertEqual(code, 404)

  def test_too_large_body_413(self):
    tok = self.register("bigbody")
    big = "x" * (epl_backend.NNLC_MAX_BODY + 10)
    code, _, _ = self.req("POST", "/nnlc/models", raw_body=big.encode(), token=tok)
    self.assertEqual(code, 413)


if __name__ == "__main__":
  unittest.main(verbosity=2)
