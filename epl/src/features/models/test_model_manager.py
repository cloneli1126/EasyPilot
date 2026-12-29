#!/usr/bin/env python3
"""模型管理器测试：真实本机 HTTP 服务器 + 假 Params 走完刷新/下载/校验/切换。"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import epl_models as me  # noqa: E402
import epl_model_manager as mm  # noqa: E402
from epl_model_manager import ModelManager  # noqa: E402

MAIN = me.MAIN_PKL


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, headers=None):
        self.send_response(code)
        headers = headers or {}
        headers.setdefault("Content-Type", "application/octet-stream")
        headers["Content-Length"] = str(len(body))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        srv = self.server
        with srv.lock:
            srv.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
            catalog = srv.catalog
            files = srv.files
            ignore_range = srv.ignore_range
            no_content_length = srv.no_content_length
        path = self.path.split("?", 1)[0]

        if path == "/epl/models.json":
            if catalog is None:
                self._send(404, b"not found", {"Content-Type": "text/plain"})
                return
            data = json.dumps(catalog).encode("utf-8")
            self._send(200, data, {"Content-Type": "application/json"})
            return

        if path.startswith("/epl/models/"):
            rel = path[len("/epl/models/"):]
            data = files.get(rel)
            if data is None:
                self._send(404, b"not found", {"Content-Type": "text/plain"})
                return
            if no_content_length:
                # 模拟大小未知的流式响应（没有 Content-Length / Content-Range）
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes=") and not ignore_range:
                spec = rng[6:]
                a, _, b = spec.partition("-")
                try:
                    start = int(a)
                    end = int(b) if b else len(data) - 1
                except ValueError:
                    start, end = 0, len(data) - 1
                end = min(end, len(data) - 1)
                if 0 <= start <= end < len(data):
                    body = data[start:end + 1]
                    self._send(206, body, {
                        "Content-Range": f"bytes {start}-{end}/{len(data)}",
                        "Accept-Ranges": "bytes",
                    })
                    return
            self._send(200, data, {"Accept-Ranges": "bytes"})
            return

        self._send(404, b"not found", {"Content-Type": "text/plain"})


class FakeParams:
    def __init__(self, **kw):
        self.data = dict(kw)
        self.history = []

    def get(self, key, *args, **kwargs):
        return self.data.get(key)

    def put(self, key, value, *args, **kwargs):
        self.data[key] = value
        self.history.append((key, value))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _uri(cat, model_idx=0):
    return cat["bundles"][model_idx]["models"][0]["artifact"]["download_uri"]


class ModelManagerTestBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="epl_mgr_test_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.server = None

    def start_server(self, catalog=None, files=None, port=0):
        srv = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        srv.catalog = catalog
        srv.files = files or {}
        srv.requests = []
        srv.ignore_range = False
        srv.no_content_length = False
        srv.lock = threading.Lock()
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.server = srv
        return srv

    def build_catalog(self, models):
        """models: {id: {"name":..., "files": {name: bytes}, ...}} → (catalog, files_map)。"""
        out_bundles = []
        files = {}
        for idx, (mid, spec) in enumerate(models.items()):
            file_spec = dict(spec.get("files") or {MAIN: b"main"})
            name, data = next(iter(file_spec.items()))
            files[f"{mid}/{name}"] = data
            uri = {
                "url": f"models/{mid}/{name}",
                "sha256": sha(data),
            }
            if spec.get("with_size", False):
                uri["size"] = len(data)
            out_bundles.append({
                "short_name": mid,
                "display_name": spec.get("name", mid),
                "generation": spec.get("generation", 12),
                "build_time": spec.get("build_time", "2026-10-13T06:59:15Z"),
                "environment": "release",
                "minimum_selector_version": 21,
                "runner": "tinygrad",
                "is_20hz": spec.get("is_20hz", True),
                "overrides": spec.get("overrides", {"folder": "Default"}),
                "models": [{
                    "type": "chunked",
                    "artifact": {"file_name": name, "download_uri": uri},
                }],
            })
        catalog = {"tinygrad_ref": "test", "bundles": out_bundles}
        return catalog, files

    def file_requests(self, include_probe=False):
        out = []
        for path, headers in self.server.requests:
            if not path.startswith("/epl/models/"):
                continue
            if not include_probe and headers.get("range") == "bytes=0-0":
                continue
            out.append((path, headers))
        return out

    def new_manager(self, params, **kw):
        if self.server is not None and not params.data.get("EplModelCatalogUrl"):
            params.data["EplModelCatalogUrl"] = f"http://127.0.0.1:{self.server.server_port}/epl/models.json"
        kw.setdefault("timeout", 3.0)
        kw.setdefault("chunk_size", 4096)
        kw.setdefault("sleep_fn", lambda s: None)
        return ModelManager(params, self.root, **kw)


class FlowTest(ModelManagerTestBase):
    def test_refresh_download_activate_and_stock(self):
        main_data = b"A" * 20000
        cat, files = self.build_catalog({"m1": {"name": "一号模型", "files": {MAIN: main_data}}})
        self.start_server(cat, files)
        params = FakeParams()
        mgr = self.new_manager(params)

        with mock.patch.object(mm, "PROGRESS_MIN_INTERVAL_S", 0.0):
            out = mgr.tick()
        self.assertTrue(out["refreshed"])
        self.assertEqual(out["error"], "")
        self.assertEqual(params.data.get("EplModelActive"), "stock")
        self.assertEqual([e.id for e in mgr.entries()], ["m1"])
        self.assertEqual(self.file_requests(), [])

        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 1)
        with mock.patch.object(mm, "PROGRESS_MIN_INTERVAL_S", 0.0):
            out = mgr.tick()
        self.assertEqual(out["applied"], "m1")
        self.assertEqual(params.data.get("EplModelActive"), "m1")
        self.assertEqual(params.data.get("EplModelDownloading"), "")
        self.assertEqual(params.data.get("EplModelProgress"), 100)
        self.assertEqual(params.data.get("EplModelError"), "")
        entry = mgr.find_entry("m1")
        self.assertTrue(me.is_installed(self.root, entry))
        d = me.model_dir(self.root, "m1")
        self.assertEqual(_read_bytes(os.path.join(d, MAIN)), main_data)
        self.assertFalse(os.path.exists(me.cache_dir(self.root, "m1")))
        info = me.active_bundle_info("m1", self.root)
        self.assertIsNotNone(info)
        self.assertEqual(info["artifact"], MAIN)
        self.assertTrue(info["is_20hz"])
        pcts = [v for k, v in params.history if k == "EplModelProgress" and 0 < v < 100]
        self.assertTrue(pcts, "没有观察到 0<p<100 的中间进度")
        self.assertGreaterEqual(len(self.file_requests()), 1)
        probes = [h for _, h in self.file_requests(include_probe=True) if h.get("range") == "bytes=0-0"]
        self.assertTrue(probes, "列表不含 size 时应先发 Range: bytes=0-0 探测")

        # 切回官方内置：不发请求、清空下载状态
        before = len(self.server.requests)
        params.put("EplModelWant", "stock")
        params.put("EplModelRequest", 2)
        out = mgr.tick()
        self.assertEqual(out["applied"], "stock")
        self.assertEqual(params.data.get("EplModelActive"), "stock")
        self.assertEqual(params.data.get("EplModelProgress"), 0)
        self.assertEqual(len(self.server.requests), before)

        # 再切回 m1：已安装 → 直接生效，不再下载
        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 3)
        out = mgr.tick()
        self.assertEqual(out["applied"], "m1")
        self.assertEqual(params.data.get("EplModelActive"), "m1")
        self.assertEqual(len(self.server.requests), before)

    def test_unknown_size_stream_download_sha_only(self):
        data = b"U" * 9000
        cat, files = self.build_catalog({"m1": {"files": {MAIN: data}}})
        self.start_server(cat, files)
        self.server.no_content_length = True
        params = FakeParams()
        mgr = self.new_manager(params)
        self.assertTrue(mgr.tick()["refreshed"])
        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 1)
        with mock.patch.object(mm, "PROGRESS_MIN_INTERVAL_S", 0.0):
            out = mgr.tick()
        self.assertEqual(out["applied"], "m1")
        self.assertEqual(params.data.get("EplModelProgress"), 100)
        self.assertEqual(_read_bytes(os.path.join(me.model_dir(self.root, "m1"), MAIN)), data)
        pcts = [v for k, v in params.history if k == "EplModelProgress" and 0 < v < 100]
        self.assertEqual(pcts, [])  # 大小未知时保持不确定进度

    def test_sha_mismatch_fails_and_not_auto_retried(self):
        cat, files = self.build_catalog({"m1": {"files": {MAIN: b"C" * 8000}}})
        _uri(cat)["sha256"] = "0" * 64
        self.start_server(cat, files)
        params = FakeParams()
        mgr = self.new_manager(params)
        self.assertTrue(mgr.tick()["refreshed"])

        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 1)
        out = mgr.tick()
        self.assertIsNone(out["applied"])
        self.assertEqual(params.data.get("EplModelActive"), "stock")
        self.assertEqual(params.data.get("EplModelDownloading"), "")
        self.assertEqual(params.data.get("EplModelProgress"), 0)
        self.assertTrue(params.data.get("EplModelError", "").startswith("下载失败"))
        self.assertFalse(os.path.isdir(me.model_dir(self.root, "m1")))
        self.assertFalse(os.path.isfile(os.path.join(me.cache_dir(self.root, "m1"), MAIN + ".part")))
        self.assertEqual(len(self.file_requests()), mm.DOWNLOAD_ATTEMPTS)

        # 同一序号不再自动重试
        n = len(self.server.requests)
        out = mgr.tick()
        self.assertIsNone(out["applied"])
        self.assertEqual(len(self.server.requests), n)
        self.assertTrue(params.data.get("EplModelError", "").startswith("下载失败"))

        # 用户再点一次（序号 +1）才会重试
        params.put("EplModelRequest", 2)
        out = mgr.tick()
        self.assertIsNone(out["applied"])
        self.assertEqual(len(self.file_requests()), mm.DOWNLOAD_ATTEMPTS * 2)

    def test_resume_from_existing_part(self):
        data = bytes(range(256)) * 100  # 25600
        cat, files = self.build_catalog({"m1": {"files": {MAIN: data}}})
        self.start_server(cat, files)
        params = FakeParams()
        mgr = self.new_manager(params)
        self.assertTrue(mgr.tick()["refreshed"])

        cache = me.cache_dir(self.root, "m1")
        os.makedirs(cache)
        part = os.path.join(cache, MAIN + ".part")
        with open(part, "wb") as fh:
            fh.write(data[:6000])

        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 1)
        out = mgr.tick()
        self.assertEqual(out["applied"], "m1")
        reqs = self.file_requests(include_probe=True)
        main_reqs = [h for p, h in reqs if p.endswith("/" + MAIN) and h.get("range") != "bytes=0-0"]
        self.assertTrue(main_reqs)
        self.assertEqual(main_reqs[0].get("range"), "bytes=6000-")
        self.assertEqual(_read_bytes(os.path.join(me.model_dir(self.root, "m1"), MAIN)), data)

    def test_server_ignoring_range_restarts_file(self):
        data = b"D" * 12000
        cat, files = self.build_catalog({"m1": {"files": {MAIN: data}}})
        self.start_server(cat, files)
        self.server.ignore_range = True
        params = FakeParams()
        mgr = self.new_manager(params)
        self.assertTrue(mgr.tick()["refreshed"])
        cache = me.cache_dir(self.root, "m1")
        os.makedirs(cache)
        with open(os.path.join(cache, MAIN + ".part"), "wb") as fh:
            fh.write(data[:5000])

        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 1)
        self.assertEqual(mgr.tick()["applied"], "m1")
        self.assertEqual(_read_bytes(os.path.join(me.model_dir(self.root, "m1"), MAIN)), data)

    def test_cancel_keeps_part_and_does_not_error(self):
        data = b"E" * 10000
        cat, files = self.build_catalog({"m1": {"files": {MAIN: data}}})
        self.start_server(cat, files)
        params = FakeParams()
        mgr = self.new_manager(params)
        self.assertTrue(mgr.tick()["refreshed"])
        cache = me.cache_dir(self.root, "m1")
        os.makedirs(cache)
        part = os.path.join(cache, MAIN + ".part")
        with open(part, "wb") as fh:
            fh.write(data[:3000])

        ok = mgr.apply_model("m1", cancel_check=lambda: True)
        self.assertFalse(ok)
        self.assertEqual(params.data.get("EplModelDownloading"), "")
        self.assertEqual(params.data.get("EplModelProgress"), 0)
        self.assertEqual(params.data.get("EplModelError"), "")
        self.assertEqual(self.file_requests(), [])
        self.assertEqual(os.path.getsize(part), 3000)
        self.assertFalse(os.path.isdir(me.model_dir(self.root, "m1")))

    def test_catalog_update_of_same_id_forces_redownload(self):
        d1 = b"F" * 6000
        cat, files = self.build_catalog({"m1": {"name": "旧版", "files": {MAIN: d1}}})
        self.start_server(cat, files)
        params = FakeParams()
        mgr = self.new_manager(params)
        self.assertTrue(mgr.tick()["refreshed"])
        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 1)
        self.assertEqual(mgr.tick()["applied"], "m1")
        old_manifest = me.read_manifest(self.root, "m1")

        d2 = b"G" * 7000
        cat, files = self.build_catalog({"m1": {"name": "新版", "files": {MAIN: d2}}})
        with self.server.lock:
            self.server.catalog = cat
            self.server.files = files

        self.assertTrue(mgr.refresh_catalog())
        entry = mgr.find_entry("m1")
        self.assertFalse(me.is_installed(self.root, entry))
        ok = mgr.apply_model("m1")
        self.assertTrue(ok)
        self.assertTrue(me.is_installed(self.root, entry))
        self.assertEqual(_read_bytes(os.path.join(me.model_dir(self.root, "m1"), MAIN)), d2)
        new_manifest = me.read_manifest(self.root, "m1")
        self.assertNotEqual(old_manifest["files"][0]["sha256"], new_manifest["files"][0]["sha256"])

    def test_unknown_and_invalid_model(self):
        cat, files = self.build_catalog({"m1": {"files": {MAIN: b"H" * 2000}}})
        self.start_server(cat, files)
        params = FakeParams()
        mgr = self.new_manager(params)
        self.assertTrue(mgr.tick()["refreshed"])

        self.assertFalse(mgr.apply_model("nope"))
        self.assertIn("列表里没有模型", params.data.get("EplModelError", ""))
        self.assertFalse(mgr.apply_model("../evil"))
        self.assertIn("不合法", params.data.get("EplModelError", ""))
        self.assertEqual(params.data.get("EplModelDownloading"), "")
        self.assertEqual(params.data.get("EplModelProgress"), 0)

    def test_mirror_candidates(self):
        self.assertEqual(
            mm.candidate_urls("https://huggingface.co/sunny/models/resolve/main/a.pkl"),
            ["https://huggingface.co/sunny/models/resolve/main/a.pkl",
             "https://hf-mirror.com/sunny/models/resolve/main/a.pkl"],
        )
        self.assertEqual(mm.candidate_urls("https://example.test/a.pkl"), ["https://example.test/a.pkl"])


class RefreshTest(ModelManagerTestBase):
    def test_404_and_retry_timer(self):
        self.start_server(None, {})
        params = FakeParams()
        clock = [1000.0]
        mgr = self.new_manager(params, now_fn=lambda: clock[0])

        out = mgr.tick()
        self.assertFalse(out["refreshed"])
        self.assertIn("列表刷新失败", out["error"])
        self.assertIn("404", out["error"])
        self.assertEqual(params.data.get("EplModelActive"), "stock")
        self.assertEqual(len(self.server.requests), 1)

        # 60 秒内不自动重试
        clock[0] += 30
        self.assertFalse(mgr.tick()["refreshed"])
        self.assertEqual(len(self.server.requests), 1)

        # 修好服务器，过了 60 秒自动重试成功并清掉自己的错误
        cat, files = self.build_catalog({"m1": {"files": {MAIN: b"I" * 1500}}})
        with self.server.lock:
            self.server.catalog = cat
            self.server.files = files
        clock[0] += 31
        out = mgr.tick()
        self.assertTrue(out["refreshed"])
        self.assertEqual(out["error"], "")
        self.assertEqual(len(self.server.requests), 2)

    def test_url_change_refreshes_immediately(self):
        cat, files = self.build_catalog({"m1": {"files": {MAIN: b"J" * 1500}}})
        self.start_server(cat, files)
        params = FakeParams()
        clock = [1000.0]
        mgr = self.new_manager(params, now_fn=lambda: clock[0])
        self.assertTrue(mgr.tick()["refreshed"])

        params.put("EplModelCatalogUrl", f"http://127.0.0.1:{self.server.server_port}/nope.json")
        out = mgr.tick()
        self.assertFalse(out["refreshed"])
        self.assertIn("列表刷新失败", out["error"])
        self.assertEqual([e.id for e in mgr.entries()], ["m1"])

        params.put("EplModelCatalogUrl", f"http://127.0.0.1:{self.server.server_port}/epl/models.json")
        out = mgr.tick()
        self.assertTrue(out["refreshed"])
        self.assertEqual(out["error"], "")

    def test_bad_catalog_not_cached(self):
        self.start_server({"bundles": []}, {})
        params = FakeParams()
        mgr = self.new_manager(params)
        out = mgr.tick()
        self.assertFalse(out["refreshed"])
        self.assertIn("列表刷新失败", out["error"])
        self.assertFalse(os.path.isfile(os.path.join(self.root, me.CATALOG_CACHE_NAME)))
        self.assertEqual(mgr.entries(), [])

    def test_error_from_download_not_cleared_by_background_refresh(self):
        main_data = b"K" * 5000
        cat, files = self.build_catalog({"m1": {"files": {MAIN: main_data}}})
        _uri(cat)["sha256"] = "1" * 64
        self.start_server(cat, files)
        params = FakeParams()
        clock = [1000.0]
        mgr = self.new_manager(params, now_fn=lambda: clock[0])
        self.assertTrue(mgr.tick()["refreshed"])
        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 1)
        mgr.tick()
        self.assertTrue(params.data.get("EplModelError", "").startswith("下载失败"))

        _uri(cat)["sha256"] = sha(main_data)
        with self.server.lock:
            self.server.catalog = cat
        clock[0] += mm.CATALOG_MAX_AGE_S + 1
        out = mgr.tick()
        self.assertTrue(out["refreshed"])
        self.assertTrue(params.data.get("EplModelError", "").startswith("下载失败"))


class CacheClearTest(ModelManagerTestBase):
    def _make_root(self, params, mgr):
        cat, files = self.build_catalog({"m1": {"files": {MAIN: b"A" * 1000}}})
        self.start_server(cat, files)
        params.put("EplModelCatalogUrl", f"http://127.0.0.1:{self.server.server_port}/epl/models.json")
        self.assertTrue(mgr.tick()["refreshed"])
        params.put("EplModelWant", "m1")
        params.put("EplModelRequest", 1)
        self.assertEqual(mgr.tick()["applied"], "m1")
        os.makedirs(os.path.join(self.root, "m2"))
        with open(os.path.join(self.root, "m2", "x.pkl"), "wb") as fh:
            fh.write(b"unused")
        os.makedirs(os.path.join(self.root, me.CACHE_DIR_NAME, "m3"))
        with open(os.path.join(self.root, me.CACHE_DIR_NAME, "m3", "y.part"), "wb") as fh:
            fh.write(b"partial")

    def test_clear_unused_models_once(self):
        params = FakeParams()
        mgr = self.new_manager(params)
        self._make_root(params, mgr)
        params.put("EplModelClearCache", 1)
        out = mgr.tick()
        self.assertEqual(out["cleared"]["removed_models"], ["m2"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "m2")))
        self.assertFalse(os.path.exists(os.path.join(self.root, me.CACHE_DIR_NAME)))
        self.assertTrue(me.is_installed(self.root, mgr.find_entry("m1")))
        self.assertEqual(params.data.get("EplModelError"), "")
        self.assertIsNone(mgr.tick()["cleared"])

    def test_clear_skipped_while_downloading(self):
        params = FakeParams()
        mgr = self.new_manager(params)
        self._make_root(params, mgr)
        params.put("EplModelDownloading", "m2")
        params.put("EplModelClearCache", 1)
        out = mgr.tick()
        self.assertTrue(out["cleared"].get("skipped"))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "m2")))
        self.assertIn("正在下载", params.data.get("EplModelError", ""))

        params.put("EplModelDownloading", "")
        params.put("EplModelClearCache", 2)
        out = mgr.tick()
        self.assertEqual(out["cleared"]["removed_models"], ["m2"])
        self.assertEqual(params.data.get("EplModelError"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
