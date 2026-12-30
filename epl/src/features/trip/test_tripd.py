from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import epl_trip as T  # noqa: E402
import epl_tripd as D  # noqa: E402


class FakeCloud:
    def __init__(self, hb_ok=True, report_ok=True):
        self.hb_ok = hb_ok
        self.report_ok = report_ok
        self.heartbeats = []
        self.reports = []
        self.lock = threading.Lock()

    def heartbeat(self, device_id, gear="unknown"):
        with self.lock:
            self.heartbeats.append((device_id, gear))
        if self.hb_ok:
            return 200, {"success": True}
        return 200, {"success": False, "warning": "设备未绑定"}

    def report_trip(self, payload):
        with self.lock:
            self.reports.append(dict(payload))
        if self.report_ok:
            return 200, {"success": True}
        return 500, {"error": "server down"}


class FakePerf:
    def __init__(self):
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1

    def is_alive(self):
        return self.started > 0 and self.stopped == 0

    def stop(self):
        self.stopped += 1

    def since(self, t0):
        return [(time.time(), 55.0, 60.0, 65.0)]

    def latest(self):
        return 55.0, 60.0, 65.0


class FakeSource:
    def __init__(self, frames):
        self.frames = list(frames)
        self.i = 0

    def read(self):
        if self.i < len(self.frames):
            f = dict(self.frames[self.i])
        else:
            f = dict(self.frames[-1])
        self.i += 1
        return f


def make_frames():
    base = {
        "t": 0.0, "dt": 1.0, "gear": "drive", "vEgo": 10.0,
        "op_active": True, "started": True, "events": [], "lead": None,
        "fcw": False, "leftBlinker": False, "rightBlinker": False,
        "device_temp": 45.0,
    }
    frames = [dict(base, t=0.0)]  # 启动行程
    for i in range(1, 11):
        frames.append(dict(base, t=float(i), op_active=True, device_temp=45.0 + i))
    for i in range(11, 16):
        frames.append(dict(base, t=float(i), op_active=False, device_temp=45.0 + i))
    frames.append(dict(base, t=16.0, gear="park", vEgo=0.0, op_active=False))
    return frames


class FakePerfForCollector:
    def since(self, t0):
        return [(time.time(), 50.0, 40.0, 55.0)]

    def latest(self):
        return 50.0, 40.0, 55.0


def _mk_payload(trip_id="dev123_1700000000"):
    p = T.empty_trip_payload()
    p.update({
        "device_id": "dev123", "trip_id": trip_id,
        "trip_start_time": 1699999000, "trip_end_time": 1700000000,
        "total_distance": 1.0, "op_distance": 0.8,
        "total_duration": 2, "op_duration": 1,
    })
    p["lifetime_stats"] = T.lifetime_payload(T.new_lifetime("dev123"), 1700000000)
    return p


class TestDeviceId(unittest.TestCase):
    def test_override_and_never_unknown(self):
        self.assertEqual(D.resolve_device_id("abc123"), "abc123")
        with mock.patch.dict(os.environ, {"EPL_TRIP_DEVICE_ID": "envdev", "DONGLE_ID": ""}, clear=False):
            self.assertEqual(D.resolve_device_id(""), "envdev")
        with mock.patch.dict(os.environ, {"EPL_TRIP_DEVICE_ID": "", "DONGLE_ID": ""}, clear=False):
            # Windows 测试机没有 /data/params/d/DongleId，必须返回空而不是 unknown
            got = D.resolve_device_id("")
            self.assertNotEqual(got, "unknown")
        with self.assertRaises(RuntimeError):
            with mock.patch.object(D, "resolve_device_id", return_value=""):
                D.get_dongle_id("")


class TestHeartbeatAndUploader(unittest.TestCase):
    def test_heartbeat_worker_success_and_failure(self):
        cloud = FakeCloud(hb_ok=True)
        state = D.UploadState()
        w = D.HeartbeatWorker(cloud, "dev123", state, gear_fn=lambda: "drive",
                              interval=0.01, log_fn=lambda m: None, clock=lambda: 1700000000)
        self.assertTrue(w.beat_once())
        self.assertEqual(cloud.heartbeats, [("dev123", "drive")])
        s = state.snapshot()
        self.assertTrue(s["heartbeat_ok"])
        self.assertEqual(s["last_heartbeat"], 1700000000)
        self.assertEqual(s["heartbeat_message"], "")

        cloud.hb_ok = False
        self.assertFalse(w.beat_once())
        s = state.snapshot()
        self.assertFalse(s["heartbeat_ok"])
        self.assertEqual(s["heartbeat_message"], "设备未绑定")
        self.assertEqual(s["last_heartbeat"], 1700000000)  # 保留上次成功时间

    def test_uploader_success_and_failure_retains_pending(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = T.TripStore(tmp.name)
        store.ensure_dirs()
        p = _mk_payload()
        store.write_pending(p)
        state = D.UploadState()

        cloud = FakeCloud(report_ok=False)
        up = D.TripUploader(cloud, store, state, log_fn=lambda m: None, clock=lambda: 1700000000)
        up.start()
        self.assertEqual(up.retry_pending(), 1)
        up.q.join()
        time.sleep(0.05)
        self.assertEqual(store.pending_count(), 1)
        self.assertEqual(state.snapshot()["last_upload_ok"], False)
        self.assertIn("server down", state.snapshot()["last_upload_error"])
        up._stop_event.set()
        up.join(timeout=1)

        # 重试成功：删除 pending、更新状态
        cloud.report_ok = True
        state2 = D.UploadState()
        up2 = D.TripUploader(cloud, store, state2, log_fn=lambda m: None, clock=lambda: 1700000000)
        up2.start()
        self.assertEqual(up2.retry_pending(), 1)
        up2.q.join()
        time.sleep(0.05)
        self.assertEqual(store.pending_count(), 0)
        self.assertTrue(state2.snapshot()["last_upload_ok"])
        self.assertEqual(len(cloud.reports), 2)
        up2._stop_event.set()
        up2.join(timeout=1)


class TestDaemon(unittest.TestCase):
    def _new_store(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = T.TripStore(tmp.name)
        store.ensure_dirs()
        return store

    def test_daemon_ends_trip_writes_report_and_uploads(self):
        store = self._new_store()
        cloud = FakeCloud()
        logs = []
        daemon = D.TripDaemon(
            "dev123", store, FakeSource(make_frames()), FakePerf(), cloud,
            heartbeat_interval=0.05, retry_interval=0.05, report_interval=0.01,
            loop_interval=0.005, log_fn=logs.append)
        daemon.run(max_ticks=20)
        self.assertEqual(len(daemon.history), 1)
        self.assertEqual(daemon.collector.lifetime["trip_count"], 1)
        self.assertEqual(store.pending_count(), 0)
        self.assertEqual(len(cloud.reports), 1)
        self.assertGreaterEqual(len(cloud.heartbeats), 1)
        self.assertEqual(cloud.heartbeats[0][0], "dev123")
        rep = T.read_json(store.report_path)
        self.assertIsNotNone(rep)
        self.assertTrue(rep["has_data"])
        self.assertFalse(rep["trip_active"])
        self.assertGreater(rep["trip"]["total_distance"], 0)
        self.assertTrue(rep["upload"]["last_upload_ok"])
        self.assertTrue(rep["upload"]["heartbeat_ok"])
        self.assertEqual(rep["upload"]["pending_count"], 0)
        self.assertEqual(len(rep["daily"]["daily"]), 7)
        self.assertTrue(any("行程结束" in m for m in logs))

    def test_restart_heartbeat_and_pending_retry(self):
        store = self._new_store()
        cloud1 = FakeCloud(hb_ok=False, report_ok=False)
        d1 = D.TripDaemon(
            "dev123", store, FakeSource(make_frames()), FakePerf(), cloud1,
            heartbeat_interval=0.05, retry_interval=0.05, report_interval=0.01,
            loop_interval=0.005, log_fn=lambda m: None)
        d1.run(max_ticks=20)
        self.assertEqual(store.pending_count(), 1)
        self.assertEqual(len(store.load_history()), 1)
        rep1 = T.read_json(store.report_path)
        self.assertFalse(rep1["upload"]["heartbeat_ok"])
        self.assertFalse(rep1["upload"]["last_upload_ok"])

        # 模拟设备重启：新进程重新加载同一目录，心跳重新启动，pending 自动补传
        cloud2 = FakeCloud()
        d2 = D.TripDaemon(
            "dev123", store, FakeSource([{"t": 0.0, "dt": 1.0, "gear": "park", "vEgo": 0.0,
                                           "op_active": False, "started": True, "events": [],
                                           "lead": None, "fcw": False, "leftBlinker": False,
                                           "rightBlinker": False, "device_temp": 40.0}]),
            FakePerf(), cloud2, heartbeat_interval=0.05, retry_interval=0.05,
            report_interval=0.01, loop_interval=0.005, log_fn=lambda m: None)
        d2.run(max_ticks=5)
        self.assertEqual(store.pending_count(), 0)
        self.assertEqual(len(cloud2.reports), 1)
        self.assertGreaterEqual(len(cloud2.heartbeats), 1)
        self.assertEqual(len(store.load_history()), 1)  # 补传不重复进历史
        self.assertEqual(d2.collector.lifetime["trip_count"], 1)  # 也不重复累计
        rep2 = T.read_json(store.report_path)
        self.assertTrue(rep2["upload"]["last_upload_ok"])
        self.assertTrue(rep2["upload"]["heartbeat_ok"])

    def test_report_reflects_active_trip(self):
        store = self._new_store()
        cloud = FakeCloud()
        snap = {"t": 0.0, "dt": 1.0, "gear": "drive", "vEgo": 10.0,
                "op_active": True, "started": True, "events": [], "lead": None,
                "fcw": False, "leftBlinker": False, "rightBlinker": False,
                "device_temp": 40.0}
        d = D.TripDaemon("dev123", store, FakeSource([snap]), FakePerf(), cloud,
                         heartbeat_interval=0.05, retry_interval=0.05, report_interval=0.01,
                         loop_interval=0.005, log_fn=lambda m: None)
        d.step(dict(snap))            # 启动行程
        d.step(dict(snap, dt=10.0))   # 累计 100m（MAX_DT 截到 1.5s，仍 >0）
        rep = d.refresh_report(now=1700000000)
        self.assertTrue(rep["trip_active"])
        self.assertTrue(rep["has_data"])
        self.assertGreater(rep["trip"]["total_distance"], 0)
        self.assertTrue(rep["trip"]["active"])
        d.stop_event.set()
        d._shutdown()

    def test_process_config_always_run_and_no_leaderboard(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
        cfg = os.path.join(root, "system", "manager", "process_config.py")
        if os.path.exists(cfg):
            with open(cfg, encoding="utf-8") as f:
                src = f.read()
            lines = [l for l in src.splitlines() if "epl_tripd" in l]
            self.assertTrue(lines, "process_config 未接入 epl_tripd")
            self.assertIn("always_run", lines[0])
        with open(D.__file__, encoding="utf-8") as f:
            daemon_src = f.read()
        self.assertNotIn("get_online_count", daemon_src)
        self.assertNotIn("/leaderboard", daemon_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
