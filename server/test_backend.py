#!/usr/bin/env python3
"""epl_backend v2 的单元测试 —— 真起 HTTP 服务，真发请求。

    python3 server/test_backend.py

覆盖：白名单注册/拒绝/幂等、分块上传与断点、越权写别的设备、token 可见范围、
非 gzip 容错、配额淘汰、保留期清理。
"""

import gzip
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

import epl_backend


def free_port() -> int:
  s = socket.socket()
  s.bind(("127.0.0.1", 0))
  port = s.getsockname()[1]
  s.close()
  return port


class BackendTest(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.tmp = tempfile.mkdtemp()
    cls.allow = os.path.join(cls.tmp, "allow.txt")
    with open(cls.allow, "w", encoding="utf-8") as f:
      f.write("# 测试白名单\nDEV_OK\nDEV_TWO\n")

    cls.port = free_port()
    epl_backend.CONFIG.update({
      "dir": os.path.join(cls.tmp, "data"),
      "prefix": "/epl",
      "admin_token": "ADMIN",
      "allowlist": cls.allow,
      "quota_bytes": 10 * 1024 * 1024,
      "retention_days": 30,
      "max_body": 8 * 1024 * 1024,
    })
    os.makedirs(os.path.join(cls.tmp, "data", "_state"), exist_ok=True)
    cls.srv = epl_backend.ThreadingHTTPServer(("127.0.0.1", cls.port), epl_backend.Handler)
    cls.th = threading.Thread(target=cls.srv.serve_forever, daemon=True)
    cls.th.start()
    time.sleep(0.2)

  @classmethod
  def tearDownClass(cls):
    cls.srv.shutdown()
    cls.srv.server_close()

  # ---------------------------------------------------------------- 工具

  def req(self, method, path, body=None, headers=None):
    url = f"http://127.0.0.1:{self.port}/epl{path}"
    data = None
    hdrs = dict(headers or {})
    if body is not None:
      data = body if isinstance(body, bytes) else json.dumps(body).encode()
      hdrs.setdefault("Content-Type", "application/json")
    r = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
      with urllib.request.urlopen(r, timeout=10) as resp:
        return resp.status, resp.read()
    except urllib.error.HTTPError as e:
      return e.code, e.read()

  def register(self, dongle):
    code, body = self.req("POST", "/_register", {"dongle_id": dongle, "device": "test"})
    return code, json.loads(body) if body.startswith(b"{") else {}

  # ---------------------------------------------------------------- 注册

  def test_register_allowed_and_idempotent(self):
    c1, b1 = self.register("DEV_OK")
    c2, b2 = self.register("DEV_OK")
    self.assertEqual((c1, c2), (200, 200))
    self.assertTrue(b1["token"])
    self.assertEqual(b1["token"], b2["token"], "重复注册必须复用同一 token")
    self.assertEqual(b1["prefix"], "epl")

  def test_register_denied_when_not_in_allowlist(self):
    code, body = self.register("DEV_STRANGER")
    self.assertEqual(code, 403)
    self.assertEqual(body["error"], "not allowed")

  def test_register_requires_dongle_id(self):
    code, _ = self.req("POST", "/_register", {"device": "x"})
    self.assertEqual(code, 400)

  def test_empty_allowlist_denies_everyone(self):
    """有了 --allowlist 但里面是空的，必须是"谁都进不来"，不是"谁都能进"。"""
    orig = epl_backend.CONFIG["allowlist"]
    empty = os.path.join(self.tmp, "empty.txt")
    open(empty, "w").close()
    try:
      epl_backend.CONFIG["allowlist"] = empty
      code, body = self.register("DEV_OK")
      self.assertEqual(code, 403)
      self.assertEqual(body["error"], "not allowed")
    finally:
      epl_backend.CONFIG["allowlist"] = orig

  # ---------------------------------------------------------------- 上传

  def test_chunked_upload_with_resume(self):
    _, rb = self.register("DEV_OK")
    tok = rb["token"]
    payload = gzip.compress(b'{"a":1}\n{"a":2}\n')
    half = len(payload) // 2

    code, _ = self.req("PUT", "/logs/DEV_OK/route.jsonl.gz", payload[:half],
                       {"Authorization": f"Bearer {tok}", "X-Epl-Offset": "0", "X-Epl-Final": "0"})
    self.assertEqual(code, 200)

    # 故意报错偏移，服务端应告诉我们真实偏移
    code, body = self.req("PUT", "/logs/DEV_OK/route.jsonl.gz", payload[half:],
                          {"Authorization": f"Bearer {tok}", "X-Epl-Offset": "0", "X-Epl-Final": "1"})
    self.assertEqual(code, 409)
    self.assertEqual(json.loads(body)["expect_offset"], half)

    code, body = self.req("PUT", "/logs/DEV_OK/route.jsonl.gz", payload[half:],
                          {"Authorization": f"Bearer {tok}", "X-Epl-Offset": str(half),
                           "X-Epl-Final": "1"})
    self.assertEqual(code, 201)
    self.assertEqual(json.loads(body)["stored"], len(payload))

    stored = os.path.join(epl_backend.CONFIG["dir"], "DEV_OK", "route.jsonl.gz")
    with open(stored, "rb") as f:
      self.assertEqual(f.read(), payload)

  def test_device_cannot_write_other_device(self):
    _, rb = self.register("DEV_TWO")
    code, _ = self.req("PUT", "/logs/DEV_OK/stolen.jsonl.gz", b"x",
                       {"Authorization": f"Bearer {rb['token']}"})
    self.assertEqual(code, 403)

  def test_admin_can_write_any_device(self):
    code, _ = self.req("PUT", "/logs/ADMIN_BUCKET/a.jsonl", b"1\n",
                       {"Authorization": "Bearer ADMIN"})
    self.assertEqual(code, 201)

  def test_bad_token_rejected(self):
    code, _ = self.req("PUT", "/logs/DEV_OK/x.jsonl.gz", b"x",
                       {"Authorization": "Bearer nope"})
    self.assertEqual(code, 401)

  def test_non_gzip_still_stored(self):
    _, rb = self.register("DEV_TWO")
    code, _ = self.req("PUT", "/logs/DEV_TWO/plain.txt", b"hello",
                       {"Authorization": f"Bearer {rb['token']}"})
    self.assertEqual(code, 201)

  # ---------------------------------------------------------------- 读取

  def test_device_only_sees_own_files(self):
    _, rb = self.register("DEV_TWO")
    code, body = self.req("GET", "/_list", None, {"Authorization": f"Bearer {rb['token']}"})
    self.assertEqual(code, 200)
    devices = {f["device"] for f in json.loads(body)["files"]}
    self.assertLessEqual(devices, {"DEV_TWO"}, "设备 token 不能看到别人的文件")

  def test_admin_sees_others(self):
    # 自己造两个设备的文件，不依赖别的用例先跑过
    self.req("PUT", "/logs/DEV_A/a.jsonl", b"1\n", {"Authorization": "Bearer ADMIN"})
    self.req("PUT", "/logs/DEV_B/b.jsonl", b"2\n", {"Authorization": "Bearer ADMIN"})
    code, body = self.req("GET", "/_list", None, {"Authorization": "Bearer ADMIN"})
    self.assertEqual(code, 200)
    devices = {f["device"] for f in json.loads(body)["files"]}
    self.assertLessEqual({"DEV_A", "DEV_B"}, devices, "管理员应能看到所有设备")

  def test_file_and_raw(self):
    _, rb = self.register("DEV_OK")
    tok = rb["token"]
    payload = gzip.compress(b'{"m":"hi"}\n')
    self.req("PUT", "/logs/DEV_OK/one.jsonl.gz", payload, {"Authorization": f"Bearer {tok}"})

    code, raw = self.req("GET", "/_raw/DEV_OK/one.jsonl.gz", None, {"Authorization": "Bearer ADMIN"})
    self.assertEqual((code, raw), (200, payload))

    code, plain = self.req("GET", "/_file/DEV_OK/one.jsonl.gz", None, {"Authorization": "Bearer ADMIN"})
    self.assertEqual(code, 200)
    self.assertEqual(plain, b'{"m":"hi"}\n')

  def test_me(self):
    _, rb = self.register("DEV_OK")
    code, body = self.req("GET", "/_me", None, {"Authorization": f"Bearer {rb['token']}"})
    self.assertEqual((code, json.loads(body)["device"]), (200, "DEV_OK"))


class EmptyStoreTest(unittest.TestCase):
  """空存储：管理员必须拿到 200 空列表，而不是 401。"""

  @classmethod
  def setUpClass(cls):
    cls.tmp = tempfile.mkdtemp()
    cls.port = free_port()
    epl_backend.CONFIG.update({
      "dir": os.path.join(cls.tmp, "data"),
      "prefix": "/epl",
      "admin_token": "ADMIN_EMPTY",
      "allowlist": "",
      "quota_bytes": 1024 ** 3,
      "retention_days": 30,
      "max_body": 1024 * 1024,
    })
    cls.srv = epl_backend.ThreadingHTTPServer(("127.0.0.1", cls.port), epl_backend.Handler)
    cls.th = threading.Thread(target=cls.srv.serve_forever, daemon=True)
    cls.th.start()
    time.sleep(0.2)

  @classmethod
  def tearDownClass(cls):
    cls.srv.shutdown()
    cls.srv.server_close()

  def req(self, path, headers=None):
    url = f"http://127.0.0.1:{self.port}/epl{path}"
    r = urllib.request.Request(url, headers=headers or {})
    try:
      with urllib.request.urlopen(r, timeout=10) as resp:
        return resp.status, resp.read()
    except urllib.error.HTTPError as e:
      return e.code, e.read()

  def test_admin_empty_store_returns_200(self):
    code, body = self.req("/_list", {"Authorization": "Bearer ADMIN_EMPTY"})
    self.assertEqual(code, 200, "空存储下管理员不该被判成 bad token")
    self.assertEqual(json.loads(body)["files"], [])

  def test_no_token_still_401(self):
    code, body = self.req("/_list")
    self.assertEqual(code, 401)
    self.assertIn(b"bad token", body)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
  def redirect_request(self, *_a, **_k):
    return None      # 让我们自己看 303 和 Location


class AdminTest(unittest.TestCase):
  """管理后台：登录、加/移白名单、吊销、以及各种不该放过的输入。"""

  PW = "ADMINPW"

  @classmethod
  def setUpClass(cls):
    cls.tmp = tempfile.mkdtemp()
    cls.allow = os.path.join(cls.tmp, "allow.txt")
    with open(cls.allow, "w", encoding="utf-8") as f:
      f.write("# 初始\nDEV_A   # 老爸的车\n")
    cls.port = free_port()
    epl_backend.PBKDF2_ITER = 1000        # 测试里别真算 20 万轮
    epl_backend.CONFIG.update({
      "dir": os.path.join(cls.tmp, "data"),
      "prefix": "/epl",
      "admin_token": cls.PW,
      "allowlist": cls.allow,
      "quota_bytes": 1024 ** 3,
      "retention_days": 30,
      "max_body": 1024 * 1024,
    })
    os.makedirs(os.path.join(cls.tmp, "data", "_state"), exist_ok=True)
    cls.srv = epl_backend.ThreadingHTTPServer(("127.0.0.1", cls.port), epl_backend.Handler)
    threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    time.sleep(0.2)

  def setUp(self):
    """每条用例都从干净的默认账号开始，避免改密码互相污染。"""
    epl_backend.save_auth(epl_backend.DEFAULT_USER, epl_backend.DEFAULT_PASS)
    with epl_backend.LOCK:
      epl_backend.SESSIONS.clear()
      epl_backend.LOGIN_FAILS.clear()

  @classmethod
  def tearDownClass(cls):
    cls.srv.shutdown()
    cls.srv.server_close()

  def call(self, method, path, data=None, headers=None):
    url = f"http://127.0.0.1:{self.port}/epl{path}"
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
      with opener.open(req, timeout=10) as r:
        return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
      return e.code, e.headers, e.read().decode("utf-8", "replace")

  def login(self):
    code, headers, _ = self.call("POST", "/_admin", {"token": self.PW})
    self.assertEqual(code, 303)
    cookie = headers.get("Set-Cookie", "").split(";")[0]
    self.assertIn("epl_admin=", cookie)
    return {"Cookie": cookie}

  def login_pw(self, user="admin", pw="admin123"):
    code, headers, body = self.call("POST", "/_admin", {"username": user, "password": pw})
    self.assertEqual(code, 303, f"登录失败，返回页里说：{body[:200]}")
    cookie = headers.get("Set-Cookie", "").split(";")[0]
    self.assertIn("epl_admin=", cookie)
    return {"Cookie": cookie}

  def allow_lines(self):
    with open(self.allow, encoding="utf-8") as f:
      return f.read()

  # ---------------------------------------------------------------- 登录

  def test_page_shows_login_without_cookie(self):
    code, _, body = self.call("GET", "/_admin")
    self.assertEqual(code, 200)
    self.assertIn("登录", body)
    self.assertNotIn("加入白名单</button>", body, "未登录不该看到操作面板")

  def test_bad_token_rejected(self):
    code, _, body = self.call("POST", "/_admin", {"token": "WRONG"})
    self.assertEqual(code, 200)
    self.assertIn("token 不对", body)

  def test_login_then_panel_lists_devices(self):
    h = self.login()
    code, _, body = self.call("GET", "/_admin", headers=h)
    self.assertEqual(code, 200)
    self.assertIn("DEV_A", body)
    self.assertIn("老爸的车", body)
    self.assertIn("加入白名单", body)

  # ---------------------------------------------------------------- 白名单

  def test_add_device_via_form(self):
    h = self.login()
    code, headers, _ = self.call("POST", "/_admin",
                                 {"action": "add", "dongle_id": "DEV_B", "note": "同事"}, headers=h)
    self.assertEqual(code, 303)
    self.assertIn("msg=", headers.get("Location", ""))
    text = self.allow_lines()
    self.assertIn("DEV_B", text)
    self.assertIn("同事", text)
    self.assertIn("老爸的车", text, "注释行和已有设备不能被冲掉")

  def test_add_is_idempotent_error(self):
    h = self.login()
    code, headers, _ = self.call("POST", "/_admin",
                                 {"action": "add", "dongle_id": "DEV_A"}, headers=h)
    self.assertEqual(code, 303)
    self.assertIn("err=", headers.get("Location", ""))
    self.assertEqual(self.allow_lines().count("DEV_A"), 1)

  def test_remove_device(self):
    h = self.login()
    self.call("POST", "/_admin", {"action": "add", "dongle_id": "DEV_C"}, headers=h)
    code, _, _ = self.call("POST", "/_admin", {"action": "remove", "dongle_id": "DEV_C"}, headers=h)
    self.assertEqual(code, 303)
    self.assertNotIn("DEV_C", self.allow_lines())

  def test_rejects_weird_dongle_id(self):
    h = self.login()
    code, headers, _ = self.call("POST", "/_admin",
                                 {"action": "add", "dongle_id": "../../etc/passwd"}, headers=h)
    self.assertEqual(code, 303)
    self.assertIn("err=", headers.get("Location", ""))
    self.assertNotIn("passwd", self.allow_lines())

  def test_requires_login_for_mutation(self):
    before = self.allow_lines()
    code, _, body = self.call("POST", "/_admin", {"action": "add", "dongle_id": "DEV_X"})
    self.assertEqual(code, 200)
    self.assertIn("请先登录", body)
    self.assertEqual(self.allow_lines(), before, "未登录绝不能改白名单")

  def test_revoke_token(self):
    h = self.login()
    tokens_path = os.path.join(epl_backend.CONFIG["dir"], "_state", "tokens.json")
    with open(tokens_path, "w", encoding="utf-8") as f:
      json.dump({"DEV_A": "deadbeef"}, f)
    code, _, body = self.call("POST", "/_admin",
                              {"action": "revoke", "dongle_id": "DEV_A"}, headers=h)
    self.assertEqual(code, 303)
    self.assertNotIn("还没注册过", body)
    with open(tokens_path, encoding="utf-8") as f:
      self.assertNotIn("DEV_A", json.load(f))

  def test_prune_button(self):
    h = self.login()
    code, headers, _ = self.call("POST", "/_admin", {"action": "prune"}, headers=h)
    self.assertEqual(code, 303)
    self.assertIn("msg=", headers.get("Location", ""))

  def test_logout_clears_cookie(self):
    h = self.login()
    code, headers, _ = self.call("POST", "/_admin", {"action": "logout"}, headers=h)
    self.assertEqual(code, 303)
    self.assertIn("Max-Age=0", headers.get("Set-Cookie", ""))

  # ---------------------------------------------------------------- 账号密码

  def test_default_credentials_login(self):
    code, headers, _ = self.call("POST", "/_admin",
                                 {"username": "admin", "password": "admin123"})
    self.assertEqual(code, 303)
    cookie = headers.get("Set-Cookie", "")
    self.assertIn("epl_admin=", cookie)
    self.assertNotIn(self.PW, cookie, "cookie 里不该出现管理员 token")

  def test_cookie_is_opaque_session_not_password(self):
    h = self.login_pw()
    self.assertNotIn("admin123", h["Cookie"])
    self.assertNotIn(self.PW, h["Cookie"])

  def test_panel_warns_about_default_password(self):
    h = self.login_pw()
    code, _, body = self.call("GET", "/_admin", headers=h)
    self.assertEqual(code, 200)
    self.assertIn("还在用默认密码", body)
    self.assertIn("已登录", body)

  def test_wrong_password_rejected(self):
    code, _, body = self.call("POST", "/_admin",
                              {"username": "admin", "password": "wrong-pass"})
    self.assertEqual(code, 200)
    self.assertIn("用户名或密码不对", body)

  def test_wrong_username_rejected(self):
    code, _, body = self.call("POST", "/_admin",
                              {"username": "root", "password": "admin123"})
    self.assertEqual(code, 200)
    self.assertIn("用户名或密码不对", body)

  def test_lockout_after_five_failures(self):
    for _ in range(epl_backend.MAX_FAILS):
      self.call("POST", "/_admin", {"username": "admin", "password": "nope"})
    code, _, body = self.call("POST", "/_admin",
                              {"username": "admin", "password": "admin123"})
    self.assertEqual(code, 200, "锁定期内即使密码对也不该放进来")
    self.assertIn("失败次数太多", body)

  def test_lockout_is_per_ip(self):
    for _ in range(epl_backend.MAX_FAILS):
      self.call("POST", "/_admin", {"username": "admin", "password": "nope"},
                headers={"X-Real-IP": "1.2.3.4"})
    code, _, body = self.call("POST", "/_admin",
                              {"username": "admin", "password": "admin123"},
                              headers={"X-Real-IP": "1.2.3.4"})
    self.assertEqual(code, 200)
    self.assertIn("失败次数太多", body)
    # 另一个来源不受牵连 —— 反代后面所有请求都来自 127.0.0.1，不区分就没法用了
    code, _, _ = self.call("POST", "/_admin",
                           {"username": "admin", "password": "admin123"},
                           headers={"X-Real-IP": "5.6.7.8"})
    self.assertEqual(code, 303)

  def test_change_password_happy_path(self):
    h = self.login_pw()
    code, headers, _ = self.call("POST", "/_admin",
                                 {"action": "passwd", "old": "admin123",
                                  "new1": "tang-dmi-2021", "new2": "tang-dmi-2021"}, headers=h)
    self.assertEqual(code, 303)
    self.assertIn("msg=", headers.get("Location", ""))
    # 旧密码进不去了
    code, _, body = self.call("POST", "/_admin",
                              {"username": "admin", "password": "admin123"})
    self.assertEqual(code, 200)
    self.assertIn("用户名或密码不对", body)
    # 新密码可以
    self.login_pw(pw="tang-dmi-2021")

  def test_change_password_keeps_current_session(self):
    h = self.login_pw()
    self.call("POST", "/_admin",
              {"action": "passwd", "old": "admin123",
               "new1": "tang-dmi-2021", "new2": "tang-dmi-2021"}, headers=h)
    code, _, _ = self.call("GET", "/_admin", headers=h)
    self.assertEqual(code, 200, "改完密码当前浏览器不该被踢出去")

  def test_change_password_rejects_short(self):
    h = self.login_pw()
    code, headers, _ = self.call("POST", "/_admin",
                                 {"action": "passwd", "old": "admin123",
                                  "new1": "short", "new2": "short"}, headers=h)
    self.assertIn("err=", headers.get("Location", ""))
    self.login_pw(pw="admin123")      # 没被改掉

  def test_change_password_rejects_mismatch(self):
    h = self.login_pw()
    code, headers, _ = self.call("POST", "/_admin",
                                 {"action": "passwd", "old": "admin123",
                                  "new1": "tang-dmi-2021", "new2": "tang-dmi-2022"}, headers=h)
    self.assertIn("err=", headers.get("Location", ""))

  def test_change_password_rejects_wrong_old(self):
    h = self.login_pw()
    code, headers, _ = self.call("POST", "/_admin",
                                 {"action": "passwd", "old": "not-my-pass",
                                  "new1": "tang-dmi-2021", "new2": "tang-dmi-2021"}, headers=h)
    self.assertIn("err=", headers.get("Location", ""))

  def test_change_password_rejects_default(self):
    h = self.login_pw()
    code, headers, _ = self.call("POST", "/_admin",
                                 {"action": "passwd", "old": "admin123",
                                  "new1": "admin123", "new2": "admin123"}, headers=h)
    self.assertIn("err=", headers.get("Location", ""))

  def test_change_password_requires_login(self):
    code, _, body = self.call("POST", "/_admin",
                              {"action": "passwd", "old": "admin123",
                               "new1": "tang-dmi-2021", "new2": "tang-dmi-2021"})
    self.assertEqual(code, 200)
    self.assertIn("请先登录", body)

  def test_token_still_works_for_scripts(self):
    h = self.login()                   # Bearer/表单 token 通道保留
    code, _, body = self.call("GET", "/_admin", headers=h)
    self.assertEqual(code, 200)
    self.assertIn("加入白名单", body)


class PruneTest(unittest.TestCase):
  """配额与保留期：直接测函数，避免再起一个服务。"""

  def setUp(self):
    self.tmp = tempfile.mkdtemp()
    epl_backend.CONFIG.update({
      "dir": self.tmp,
      "quota_bytes": 1000,
      "retention_days": 30,
    })
    self.dev = os.path.join(self.tmp, "DEV_P")
    os.makedirs(self.dev, exist_ok=True)

  def _make(self, name, size, age_days=0):
    path = os.path.join(self.dev, name)
    with open(path, "wb") as f:
      f.write(b"x" * size)
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))
    return path

  def test_oldest_removed_when_over_quota(self):
    old = self._make("old.gz", 400, age_days=2)
    mid = self._make("mid.gz", 400, age_days=1)
    new = self._make("new.gz", 400, age_days=0)
    epl_backend.prune_device("DEV_P")
    self.assertFalse(os.path.exists(old), "最旧的应被删")
    self.assertTrue(os.path.exists(mid) or os.path.exists(new))
    total = sum(os.path.getsize(p) for p in (mid, new) if os.path.exists(p))
    self.assertLessEqual(total, 1000)

  def test_retention_removes_expired(self):
    gone = self._make("stale.gz", 10, age_days=31)
    keep = self._make("fresh.gz", 10, age_days=0)
    epl_backend.prune_device("DEV_P")
    self.assertFalse(os.path.exists(gone))
    self.assertTrue(os.path.exists(keep))

  def test_part_files_untouched(self):
    part = self._make("inflight.gz.part", 900, age_days=40)
    epl_backend.prune_device("DEV_P")
    self.assertTrue(os.path.exists(part), "上传中的 .part 不能被清掉")


if __name__ == "__main__":
  unittest.main(verbosity=2)
