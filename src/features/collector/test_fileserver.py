#!/usr/bin/env python3
"""数据采集器 HTTP 导出服务的本地测试（unittest，起真 socket，只绑 127.0.0.1）。

跑法：python src/features/collector/test_fileserver.py
"""

import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.parse
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import epl_collector as ec  # noqa: E402
import epl_fileserver as fs  # noqa: E402


def _w(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


class TestFileserver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="epl_fileserver_test_")
        self.root = os.path.join(self.tmp, "collector")
        self.secret = os.path.join(self.tmp, "secret.txt")
        _w(self.secret, b"top secret")
        _w(os.path.join(self.root, "routes", "r1", "r1--0", "rlog.zst"), b"RL0" * 1000)
        _w(os.path.join(self.root, "routes", "r1", "r1--0", "qlog.zst"), b"QL0" * 500)
        _w(os.path.join(self.root, "epl", "a.jsonl"), b'{"x":1}\n')
        _w(os.path.join(self.root, "meta.json"), b'{"version":1}')
        _w(os.path.join(self.root, "routes", "r1", "r1--0", "x.part"), b"partial")  # 临时文件不导出

        self.server = fs.ExportServer(self.root, host="127.0.0.1", port=0)
        self.host, self.port = self.server.start()

    def tearDown(self):
        self.server.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 工具

    def get(self, path):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            data = resp.read()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, data, headers
        finally:
            conn.close()

    # ---------- 用例

    def test_start_is_idempotent_and_uses_random_port(self):
        host2, port2 = self.server.start()
        self.assertEqual((host2, port2), (self.host, self.port))
        self.assertGreater(self.port, 0)
        self.assertTrue(self.server.running)

    def test_root_index_needs_no_token(self):
        status, body, headers = self.get("/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn("rlog.zst", text)
        self.assertIn("all.zip", text)
        self.assertIn("meta.json", text)
        self.assertNotIn("x.part", text)  # .part 临时文件不列出
        self.assertNotIn("secret", text)
        self.assertIn("text/html", headers.get("content-type", ""))

    def test_unknown_path_404(self):
        for bad in ("/whatever", "/f", "/f/", "/all.zip/x"):
            status, _, _ = self.get(bad)
            self.assertEqual(status, 404, bad)

    def test_download_file(self):
        rel = "routes/r1/r1--0/rlog.zst"
        status, body, headers = self.get(f"/f/{rel}")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"RL0" * 1000)
        self.assertEqual(int(headers["content-length"]), len(body))
        self.assertIn("rlog.zst", headers.get("content-disposition", ""))

    def test_download_missing_and_directory_404(self):
        status, _, _ = self.get("/f/routes/r1/r1--0/nope.zst")
        self.assertEqual(status, 404)
        status, _, _ = self.get("/f/routes/r1/r1--0")
        self.assertEqual(status, 404)

    def test_path_traversal_blocked(self):
        for bad in ("../secret.txt", "routes/../../secret.txt",
                    urllib.parse.quote("../secret.txt", safe=""),
                    "%2e%2e%2fsecret.txt", "..%2fsecret.txt"):
            status, body, _ = self.get(f"/f/{bad}")
            self.assertEqual(status, 404, f"path={bad!r} body={body[:40]!r}")
            self.assertNotIn(b"top secret", body)

    def test_zip_all(self):
        status, body, headers = self.get("/all.zip")
        self.assertEqual(status, 200)
        self.assertIn("zip", headers.get("content-type", "application/zip").lower())
        zf = zipfile.ZipFile(io.BytesIO(body))
        names = zf.namelist()
        self.assertIn("routes/r1/r1--0/rlog.zst", names)
        self.assertIn("routes/r1/r1--0/qlog.zst", names)
        self.assertIn("epl/a.jsonl", names)
        self.assertIn("meta.json", names)
        self.assertNotIn("routes/r1/r1--0/x.part", names)
        self.assertEqual(zf.read("epl/a.jsonl"), b'{"x":1}\n')

    def test_index_links_calib_page(self):
        status, body, _ = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("calib/", body.decode("utf-8"))

    def test_calib_page_and_state(self):
        status, body, headers = self.get("/calib/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn("<canvas", text)
        self.assertIn("fetch('state'", text)
        self.assertIn("text/html", headers.get("content-type", ""))

        # live.json 在 root 同级的 calib/ 下，由 epl_calibd 写；还没有时 404
        status, _, _ = self.get("/calib/state")
        self.assertEqual(status, 404)

        _w(os.path.join(self.tmp, "calib", "live.json"),
           b'{"state":"running","step":2,"step_id":"left90"}')
        status, body, headers = self.get("/calib/state")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["step_id"], "left90")
        self.assertIn("application/json", headers.get("content-type", ""))

    def test_stop_closes_socket(self):
        self.server.stop()
        self.assertFalse(self.server.running)
        with self.assertRaises(Exception):
            self.get("/")


class TestHelpers(unittest.TestCase):
    def test_resolve_inside(self):
        tmp = tempfile.mkdtemp(prefix="epl_resolve_")
        try:
            os.makedirs(os.path.join(tmp, "root", "a"))
            _w(os.path.join(tmp, "root", "a", "f.txt"), b"1")
            _w(os.path.join(tmp, "outside.txt"), b"2")
            self.assertIsNotNone(fs.resolve_inside(os.path.join(tmp, "root"), "a/f.txt"))
            self.assertIsNone(fs.resolve_inside(os.path.join(tmp, "root"), "../outside.txt"))
            self.assertIsNone(fs.resolve_inside(os.path.join(tmp, "root"), ""))
            self.assertIsNone(fs.resolve_inside(os.path.join(tmp, "root"), "a/f.txt\x00"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_human_size(self):
        self.assertEqual(fs.human_size(512), "512 B")
        self.assertEqual(fs.human_size(2048), "2.0 KB")
        self.assertEqual(fs.human_size(5 * 1024 * 1024), "5.0 MB")
        self.assertEqual(fs.human_size(3 * 1024 * 1024 * 1024), "3.00 GB")

    def test_list_export_files_skips_part(self):
        tmp = tempfile.mkdtemp(prefix="epl_list_")
        try:
            _w(os.path.join(tmp, "a", "x.zst"), b"1")
            _w(os.path.join(tmp, "a", "x.part"), b"1")
            _w(os.path.join(tmp, ".hidden"), b"1")
            rels = [r for r, _, _ in ec.list_export_files(tmp)]
            self.assertEqual(rels, ["a/x.zst"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
