#!/usr/bin/env python3
"""模型管理器守护进程外壳测试：循环/异常隔离/--once 输出/摘要。"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import epl_models as me  # noqa: E402
import epl_model_managerd as md  # noqa: E402


class FakeParams:
    def __init__(self, **kw):
        self.data = dict(kw)

    def get(self, key, *args, **kwargs):
        return self.data.get(key)

    def put(self, key, value, *args, **kwargs):
        self.data[key] = value


class FakeManager:
    def __init__(self, fail_on=()):
        self.ticks = 0
        self.fail_on = set(fail_on)

    def tick(self):
        self.ticks += 1
        if self.ticks in self.fail_on:
            raise RuntimeError("boom")
        return {"refreshed": False, "applied": None, "error": ""}


class LoopTest(unittest.TestCase):
    def test_ticks_and_exception_isolation(self):
        mgr = FakeManager(fail_on={2})
        logs = []
        sleeps = []
        n = md.loop(mgr, ticks=4, interval=0.5, sleep_fn=sleeps.append, log_fn=logs.append)
        self.assertEqual(n, 4)
        self.assertEqual(mgr.ticks, 4)
        self.assertEqual(len(logs), 1)
        self.assertIn("boom", logs[0])
        # 跑够 ticks 后不再 sleep
        self.assertEqual(sleeps, [0.5, 0.5, 0.5])

    def test_interval_floor(self):
        sleeps = []
        md.loop(FakeManager(), ticks=2, interval=0.0, sleep_fn=sleeps.append, log_fn=lambda s: None)
        self.assertEqual(sleeps, [0.05])

    def test_summary(self):
        root = tempfile.mkdtemp(prefix="epl_mgr_d_test_")
        self.addCleanup(shutil.rmtree, root, True)
        cache = {
            "schema": 1,
            "catalog_url": "https://x.test/epl/models.json",
            "fetched_at": 1,
            "data": {
                "bundles": [{
                    "short_name": "m1", "display_name": "一号",
                    "generation": 12, "build_time": "2026-10-13T06:59:15Z",
                    "minimum_selector_version": 21, "runner": "tinygrad", "is_20hz": True,
                    "overrides": {"folder": "Default"},
                    "models": [{
                        "type": "chunked",
                        "artifact": {
                            "file_name": me.MAIN_PKL,
                            "download_uri": {"url": "https://example.test/m1.pkl", "sha256": "a" * 64},
                        },
                    }],
                }],
            },
        }
        me.write_json_atomic(os.path.join(root, me.CATALOG_CACHE_NAME), cache)
        params = FakeParams(EplModelActive="m1", EplModelWant="m1",
                            EplModelDownloading="", EplModelProgress=100, EplModelError="")
        s = md.summary(params, root)
        self.assertEqual(s["active"], "m1")
        self.assertEqual(s["models"], ["m1"])
        self.assertEqual(s["root"], root)
        self.assertEqual(s["error"], "")

    def test_main_once_prints_json_and_uses_root(self):
        seen = {}

        class RecordManager:
            def __init__(self, params, root):
                seen["params"] = params
                seen["root"] = root

            def tick(self):
                return {"refreshed": True, "applied": None, "error": ""}

        params = FakeParams(EplModelActive="stock")
        old_open = md.open_params
        old_make = md.make_manager
        try:
            md.open_params = lambda: params
            md.make_manager = lambda p, r: RecordManager(p, r)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = md.main(["--once", "--root", "/tmp/models-x"])
        finally:
            md.open_params = old_open
            md.make_manager = old_make

        self.assertEqual(rc, 0)
        self.assertEqual(seen["root"], "/tmp/models-x")
        obj = json.loads(buf.getvalue())
        self.assertTrue(obj["tick"]["refreshed"])
        self.assertEqual(obj["state"]["active"], "stock")
        self.assertEqual(obj["state"]["root"], "/tmp/models-x")

    def test_main_ticks_stops(self):
        mgr = FakeManager()
        old_open = md.open_params
        old_make = md.make_manager
        old_sleep = md.time.sleep
        try:
            md.open_params = lambda: FakeParams()
            md.make_manager = lambda p, r: mgr
            md.time.sleep = lambda s: None
            rc = md.main(["--root", "/tmp/x", "--ticks", "3", "--interval", "0.1"])
        finally:
            md.open_params = old_open
            md.make_manager = old_make
            md.time.sleep = old_sleep
        self.assertEqual(rc, 0)
        self.assertEqual(mgr.ticks, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
