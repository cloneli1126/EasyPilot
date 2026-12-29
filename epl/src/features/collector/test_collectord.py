#!/usr/bin/env python3
"""数据采集器守护进程 tick 逻辑的测试（假 Params + 真 socket，只绑 127.0.0.1）。

跑法：python src/features/collector/test_collectord.py
"""

import io
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import epl_collectord as cd  # noqa: E402


def _w(path, data=b"x" * 100):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


class FakeParams:
    def __init__(self, **kw):
        self.d = dict(kw)

    def get_bool(self, key, block=False):
        v = self.d.get(key, False)
        if isinstance(v, str):
            return v.strip() == "1"
        return bool(v)

    def get(self, key, block=False):
        return self.d.get(key)

    def put(self, key, val, block=False):
        if isinstance(val, bytes):
            val = val.decode("utf-8")
        self.d[key] = str(val)

    def put_bool(self, key, val, block=False):
        self.d[key] = bool(val)


class TestDaemon(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="epl_collectord_test_")
        self.realdata = os.path.join(self.tmp, "realdata")
        self.easypilot = os.path.join(self.tmp, "easypilot")
        self.swaglog = os.path.join(self.tmp, "log")
        self.root = os.path.join(self.easypilot, "collector")
        os.makedirs(self.realdata)
        os.makedirs(self.swaglog)
        os.makedirs(self.easypilot)

        route = "00000001--2024-01-01--10-00-00"
        self.seg_dir = os.path.join(self.realdata, route, route + "--0")
        _w(os.path.join(self.seg_dir, "rlog.zst"))
        _w(os.path.join(self.seg_dir, "qlog.zst"))

        self.paths = {"realdata": self.realdata, "epl_root": self.easypilot,
                      "root": self.root, "swaglog_root": self.swaglog}
        self.port = _free_port()
        self.params = FakeParams(EplCollectorEnabled=True, EplCollectorPort=self.port)
        self.logs = []
        self.daemon = cd.Daemon(self.params, self.paths, sync_period=10.0, log=self.logs.append)

    def tearDown(self):
        self.daemon.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 用例

    def test_disabled_does_nothing(self):
        self.params.d["EplCollectorEnabled"] = False
        self.daemon.tick(now=100.0)
        self.assertIsNone(self.daemon.server)
        self.assertFalse(os.path.exists(os.path.join(self.root, "routes")))

    def test_enable_starts_server_and_syncs(self):
        self.daemon.tick(now=100.0)
        self.assertIsNotNone(self.daemon.server)
        self.assertEqual(self.daemon.server.port, self.port)
        self.assertTrue(os.path.isfile(os.path.join(
            self.root, "routes", "00000001--2024-01-01--10-00-00",
            "00000001--2024-01-01--10-00-00--0", "rlog.zst")))

    def test_sync_respects_period(self):
        self.daemon.tick(now=100.0)
        # 新增文件，但周期没到 → 不拷
        _w(os.path.join(self.realdata, "boot", "00000001.zst"))
        self.daemon.tick(now=105.0)
        self.assertFalse(os.path.exists(os.path.join(self.root, "boot", "00000001.zst")))
        # 周期到了 → 拷
        self.daemon.tick(now=111.0)
        self.assertTrue(os.path.exists(os.path.join(self.root, "boot", "00000001.zst")))

    def test_disable_stops_server_keeps_data(self):
        self.daemon.tick(now=100.0)
        self.params.d["EplCollectorEnabled"] = False
        self.daemon.tick(now=101.0)
        self.assertIsNone(self.daemon.server)
        self.assertTrue(os.path.isfile(os.path.join(
            self.root, "routes", "00000001--2024-01-01--10-00-00",
            "00000001--2024-01-01--10-00-00--0", "rlog.zst")))
        # 再开：能重新起服务
        self.params.d["EplCollectorEnabled"] = True
        self.daemon.tick(now=102.0)
        self.assertIsNotNone(self.daemon.server)

    def test_invalid_port_falls_back_but_daemon_survives(self):
        self.params.d["EplCollectorPort"] = "80"
        self.daemon.tick(now=100.0)   # 不能抛异常
        if self.daemon.server is not None:
            self.assertEqual(self.daemon.server.port, cd.DEFAULT_PORT)

    def test_read_helpers_tolerate_garbage(self):
        class Bad:
            def get_bool(self, k): raise RuntimeError("boom")
            def get(self, k): raise RuntimeError("boom")

        self.assertFalse(cd.read_bool(Bad(), "X"))
        self.assertEqual(cd.read_str(Bad(), "X"), "")
        self.assertEqual(cd.read_int(Bad(), "X", 7), 7)
        p = FakeParams(X="not-an-int")
        self.assertEqual(cd.read_int(p, "X", 5), 5)
        p2 = FakeParams(X=b"12")
        self.assertEqual(cd.read_int(p2, "X", 5), 12)


class TestMainOnce(unittest.TestCase):
    def test_once_mode_syncs_and_prints_json(self):
        tmp = tempfile.mkdtemp(prefix="epl_collectord_once_")
        try:
            realdata = os.path.join(tmp, "realdata")
            route = "00000001--2024-01-01--10-00-00"
            _w(os.path.join(realdata, route, route + "--0", "rlog.zst"))
            out = os.path.join(tmp, "out")
            buf = io.StringIO()
            old = sys.stdout
            sys.stdout = buf
            try:
                rc = cd.main(["--once", "--root", out, "--realdata", realdata,
                              "--swaglog-root", os.path.join(tmp, "log"),
                              "--epl-root", os.path.join(tmp, "epl")])
            finally:
                sys.stdout = old
            self.assertEqual(rc, 0)
            stats = json.loads(buf.getvalue())
            self.assertEqual(stats["routes"], 1)
            self.assertTrue(os.path.isfile(os.path.join(
                out, "routes", route, route + "--0", "rlog.zst")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_once_mode_mirrors_crash_and_carparams(self):
        tmp = tempfile.mkdtemp(prefix="epl_collectord_once_cp_")
        try:
            realdata = os.path.join(tmp, "realdata")
            os.makedirs(realdata)
            crash = os.path.join(tmp, "crash")
            params = os.path.join(tmp, "params")
            _w(os.path.join(crash, "tombstone_0"), b"t")
            _w(os.path.join(params, "CarParams"), b"cp")
            out = os.path.join(tmp, "out")
            buf = io.StringIO()
            old = sys.stdout
            sys.stdout = buf
            try:
                rc = cd.main(["--once", "--root", out, "--realdata", realdata,
                              "--swaglog-root", os.path.join(tmp, "log"),
                              "--epl-root", os.path.join(tmp, "epl"),
                              "--crash-root", crash, "--params-dir", params])
            finally:
                sys.stdout = old
            self.assertEqual(rc, 0)
            stats = json.loads(buf.getvalue())
            self.assertEqual(stats["crash"], 1)
            self.assertEqual(stats["params"], 1)
            self.assertTrue(os.path.isfile(os.path.join(out, "crash", "tombstone_0")))
            self.assertTrue(os.path.isfile(os.path.join(out, "params", "CarParams")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
