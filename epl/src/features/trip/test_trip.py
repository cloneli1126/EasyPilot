from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import epl_trip as T  # noqa: E402


class FakePerf:
    def __init__(self, samples=None, latest=(60.0, 55.0, 58.0)):
        self.samples = samples or []
        self._latest = latest

    def since(self, t0):
        return list(self.samples)

    def latest(self):
        return self._latest


class FakeTransport:
    def __init__(self, status=200, resp=None, raise_exc=None):
        self.status = status
        self.resp = resp if resp is not None else {"success": True}
        self.raise_exc = raise_exc
        self.calls = []

    def __call__(self, method, url, headers, data, timeout):
        self.calls.append({
            "method": method, "url": url, "headers": dict(headers),
            "data": json.loads((data or b"{}").decode("utf-8")), "timeout": timeout,
        })
        if self.raise_exc:
            raise self.raise_exc
        return self.status, self.resp


def _mk_payload(**kw):
    p = T.empty_trip_payload()
    p.update({
        "device_id": "dev123", "trip_id": "dev123_1700000000",
        "trip_start_time": 1699999000, "trip_end_time": 1700000000,
        "total_distance": 12.46, "op_distance": 11.1,
        "total_duration": 17, "op_duration": 14,
        "continuous_op_duration": 4, "max_speed": 121.5,
        "avg_speed": 44.2, "max_single_distance": 5.0,
        "driver_takeover_count": 11, "forward_collision_warning_count": 0,
        "tailgating_handled_count": 6, "front_vehicle_static_warning_count": 6,
        "front_vehicle_brake_warning_count": 0, "front_vehicle_slow_warning_count": 0,
        "front_vehicle_start_reminder_count": 0, "lane_change_assist_count": 23,
        "max_temperature": 72.2, "min_temperature": 36.4, "avg_temperature": 63.4,
        "max_cpu_temperature": 73.5, "min_cpu_temperature": 42.0, "avg_cpu_temperature": 65.4,
        "max_cpu_usage": 114.5, "min_cpu_usage": 62.5, "avg_cpu_usage": 64.3,
        "max_memory_usage": 65.2, "min_memory_usage": 54.2, "avg_memory_usage": 62.0,
    })
    p.update(kw)
    p["lifetime_stats"] = T.lifetime_payload(T.new_lifetime("dev123"), 1700000000)
    return p


class TestProtocolAndLifetime(unittest.TestCase):
    def test_top_fields_exactly_33(self):
        self.assertEqual(len(T.TRIP_TOP_FIELDS), 33)
        p = _mk_payload()
        self.assertEqual(set(p.keys()), set(T.TRIP_TOP_FIELDS))
        self.assertEqual(len(T.STAT_KEYS) + 2, len(p["lifetime_stats"]))

    def test_units(self):
        self.assertEqual(T.m_to_km(12460), 12.46)
        self.assertEqual(T.s_to_min(30), 1)
        self.assertEqual(T.s_to_min(17 * 60), 17)
        self.assertEqual(T.ms_to_kmh(10), 36.0)
        self.assertEqual(T.safe_trip_filename("../a b"), ".._a_b")

    def test_lifetime_merge(self):
        life = T.new_lifetime("dev")
        p1 = _mk_payload(total_distance=10.0, op_distance=8.0, total_duration=10,
                         op_duration=8, driver_takeover_count=2,
                         max_temperature=70.0, min_temperature=30.0,
                         avg_temperature=50.0, max_cpu_usage=90.0)
        ls1 = T.apply_trip_to_lifetime(life, p1, 100, "dev")
        self.assertEqual(life["trip_count"], 1)
        self.assertEqual(life["total_distance"], 10.0)
        self.assertEqual(ls1["trip_count"], 1)
        p2 = _mk_payload(total_distance=5.0, op_distance=5.0, total_duration=20,
                         op_duration=20, driver_takeover_count=4,
                         max_temperature=80.0, min_temperature=40.0,
                         avg_temperature=60.0, max_cpu_usage=50.0)
        ls2 = T.apply_trip_to_lifetime(life, p2, 200, "dev")
        self.assertEqual(life["trip_count"], 2)
        self.assertEqual(life["total_distance"], 15.0)
        self.assertEqual(life["op_distance"], 13.0)
        self.assertEqual(life["total_duration"], 30)
        self.assertEqual(life["driver_takeover_count"], 6)
        self.assertEqual(life["max_temperature"], 80.0)
        self.assertEqual(life["min_temperature"], 30.0)
        self.assertEqual(life["avg_temperature"], 55.0)
        self.assertEqual(life["max_cpu_usage"], 90.0)
        self.assertEqual(ls2["sync_time"], 200)

    def test_normalize_lifetime_defaults(self):
        life = T.normalize_lifetime({"trip_count": "3", "total_distance": "12.345"}, "x")
        self.assertEqual(life["device_id"], "x")
        self.assertEqual(life["trip_count"], 3)
        self.assertEqual(life["total_distance"], 12.35)
        self.assertEqual(life["driver_takeover_count"], 0)


class TestScoreAndReport(unittest.TestCase):
    def test_score_screenshot_like(self):
        p = _mk_payload()
        score, grade = T.score_trip(p)
        self.assertGreaterEqual(score, 80)
        self.assertLessEqual(score, 92)
        self.assertEqual(grade, "优秀")
        self.assertEqual(T.score_trip(T.empty_trip_payload()), (0, "—"))

    def test_trip_summary_fields(self):
        s = T.trip_summary(_mk_payload())
        self.assertEqual(s["total_distance"], 12.46)
        self.assertEqual(s["op_distance"], 11.1)
        self.assertEqual(s["manual_distance"], 1.36)
        self.assertAlmostEqual(s["op_usage_pct"], 89.1, places=1)
        self.assertEqual(s["scene_total"], 46)
        self.assertEqual(s["counts"]["driver_takeover_count"], 11)
        self.assertEqual(s["performance"]["cpu_usage"]["max"], 114.5)
        self.assertFalse(s["active"])

    def test_daily_trend_and_active(self):
        now = int(time.time())
        day = 86400
        hist = [
            _mk_payload(trip_id="a", trip_end_time=now - 6 * day, total_distance=12.5, op_distance=10.0),
            _mk_payload(trip_id="b", trip_end_time=now - 2 * day, total_distance=30.0, op_distance=20.0),
            _mk_payload(trip_id="old", trip_end_time=now - 10 * day, total_distance=99.0, op_distance=99.0),
        ]
        active = _mk_payload(today_active=True, total_distance=2.0, op_distance=1.0)
        t = T.build_daily_trend(hist, active, now)
        self.assertEqual(len(t["daily"]), 7)
        self.assertEqual(sum(1 for r in t["daily"] if r["distance"] == 99.0), 0)
        self.assertEqual(t["today_distance"], 2.0)
        self.assertEqual(t["daily_max"], 30.0)
        self.assertEqual(t["daily_min"], 2.0)
        self.assertEqual(t["daily_avg"], round((12.5 + 30.0 + 2.0) / 3, 1))

    def test_build_report_no_data_and_latest(self):
        r0 = T.build_report("d", [], T.new_lifetime("d"), now=1700000000)
        self.assertFalse(r0["has_data"])
        self.assertEqual(r0["trip"]["total_distance"], 0.0)
        self.assertEqual(len(r0["daily"]["daily"]), 7)
        self.assertEqual(r0["upload"]["heartbeat_message"], "尚未发送心跳")

        hist = [T.compact_trip(_mk_payload())]
        life = T.new_lifetime("dev123")
        life["trip_count"] = 1
        up = {"heartbeat_ok": True, "pending_count": 2}
        r1 = T.build_report("dev123", hist, life, up, now=1700000000)
        self.assertTrue(r1["has_data"])
        self.assertFalse(r1["trip_active"])
        self.assertEqual(r1["trip"]["total_distance"], 12.46)
        self.assertEqual(r1["upload"]["pending_count"], 2)
        self.assertTrue(r1["upload"]["heartbeat_ok"])
        self.assertEqual(r1["lifetime"]["trip_count"], 1)

        r2 = T.build_report("dev123", hist, life, up, active_payload=_mk_payload(total_distance=3.0, op_distance=2.0),
                            now=1700000000)
        self.assertTrue(r2["trip_active"])
        self.assertEqual(r2["trip"]["total_distance"], 3.0)


class TestCloudClient(unittest.TestCase):
    def test_heartbeat_and_report_contract(self):
        tr = FakeTransport(200, {"success": True})
        clock = lambda: 1700000123  # noqa: E731
        c = T.CloudClient(transport=tr, clock=clock)
        st, resp = c.heartbeat("dev123", "drive")
        self.assertTrue(T.heartbeat_ok(st, resp))
        call = tr.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], T.DEFAULT_BASE + "/update_device_heartbeat")
        self.assertEqual(call["data"], {"device_id": "dev123", "last_active_time": 1700000123, "gear": "drive"})
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + T.DEFAULT_ANON_KEY)
        self.assertEqual(call["headers"]["Content-Type"], "application/json")

        p = _mk_payload()
        st2, resp2 = c.report_trip(p)
        self.assertTrue(T.report_ok(st2, resp2))
        self.assertEqual(tr.calls[1]["url"], T.DEFAULT_BASE + "/receive_driving_data")
        self.assertEqual(tr.calls[1]["data"], p)
        self.assertEqual(len(tr.calls), 2)

    def test_failure_modes(self):
        tr = FakeTransport(200, {"success": False, "warning": "设备未绑定"})
        c = T.CloudClient(transport=tr)
        st, resp = c.heartbeat("dev123", "park")
        self.assertFalse(T.heartbeat_ok(st, resp))
        self.assertEqual(T.cloud_error_text(st, resp), "设备未绑定")

        tr2 = FakeTransport(502, {"error": "bad gateway"})
        st2, resp2 = T.CloudClient(transport=tr2).report_trip(_mk_payload())
        self.assertFalse(T.report_ok(st2, resp2))
        self.assertEqual(T.cloud_error_text(st2, resp2), "bad gateway")

        tr3 = FakeTransport(raise_exc=TimeoutError("timed out"))
        st3, resp3 = T.CloudClient(transport=tr3).heartbeat("dev123", "park")
        self.assertIsNone(st3)
        self.assertFalse(T.heartbeat_ok(st3, resp3))
        self.assertIn("timed out", T.cloud_error_text(st3, resp3))
        self.assertFalse(T.heartbeat_ok(None, {"error": "x"}))

    def test_no_leaderboard_endpoint(self):
        with open(T.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("/get_online_count", src)
        self.assertNotIn("get_online_count", src)
        self.assertEqual(T.DEFAULT_ANON_KEY.count("."), 2)
        self.assertTrue(T.DEFAULT_BASE.startswith("https://"))


class TestCollector(unittest.TestCase):
    def _snap(self, **kw):
        s = {
            "t": 100.0, "dt": 1.0, "gear": "drive", "vEgo": 10.0,
            "op_active": True, "started": True, "events": [], "lead": None,
            "fcw": False, "leftBlinker": False, "rightBlinker": False,
            "device_temp": 45.0,
        }
        s.update(kw)
        return s

    def test_trip_state_machine_and_events(self):
        now = [1700000000]
        perf = FakePerf(
            samples=[(0, 50.0, 40.0, 55.0), (1, 70.0, 60.0, 65.0)],
            latest=(0, 0, 0),
        )
        c = T.TripCollector("dev123", perf=perf, now_fn=lambda: now[0])
        self.assertIsNone(c.update(self._snap(gear="park", vEgo=0.0, t=0.0)))
        # 第一帧启动，不累计
        self.assertIsNone(c.update(self._snap(t=0.0)))
        self.assertTrue(c.is_active)
        snap0 = c.snapshot(now[0])
        self.assertIsNotNone(snap0)
        self.assertEqual(snap0["total_distance"], 0.0)

        # 60 帧 × 1s × 10m/s = 600m，其中 OP 30 帧
        for i in range(1, 61):
            active = i <= 30
            events = []
            if i == 31:
                events = ["resumeRequired"]
            if i == 40:
                events = ["laneChange"]
            lead = {"dRel": 5.0, "vRel": 10.0 / 3.6, "aLeadK": 0.0} if i in (10, 11) else None
            c.update(self._snap(
                t=float(i), op_active=active, events=events, lead=lead,
                device_temp=40.0 + i * 0.5,
            ))
        # 接管 1 次（31 帧 OP 结束）
        self.assertEqual(c._cur["driver_takeover_count"], 1)
        # 起步提醒 1 次、变道辅助 1 次、跟车过近 1 次（去抖）
        self.assertEqual(c._cur["front_vehicle_start_reminder_count"], 1)
        self.assertEqual(c._cur["lane_change_assist_count"], 1)
        self.assertEqual(c._cur["tailgating_handled_count"], 1)

        # FCW 上升沿
        c._events_tick(self._snap(fcw=True))
        c._events_tick(self._snap(fcw=True))
        self.assertEqual(c._cur["forward_collision_warning_count"], 1)
        c._events_tick(self._snap(fcw=False))

        now[0] = 1700000060
        payload = c.update(self._snap(gear="park", vEgo=0.0, t=61.0, op_active=False))
        self.assertIsNotNone(payload)
        self.assertEqual(len(payload), 33)
        self.assertEqual(payload["device_id"], "dev123")
        self.assertAlmostEqual(payload["total_distance"], 0.6, places=1)
        self.assertAlmostEqual(payload["op_distance"], 0.3, places=1)
        self.assertEqual(payload["total_duration"], 1)  # 60s
        self.assertEqual(payload["op_duration"], 1)     # 30s half-up
        self.assertEqual(payload["continuous_op_duration"], 1)
        self.assertEqual(payload["max_speed"], 36.0)
        self.assertEqual(payload["avg_speed"], 36.0)
        self.assertEqual(payload["max_temperature"], 70.0)
        self.assertEqual(payload["min_temperature"], 40.5)
        self.assertEqual(payload["max_cpu_usage"], 70.0)
        self.assertEqual(payload["lifetime_stats"]["trip_count"], 1)
        self.assertEqual(c.lifetime["total_distance"], payload["total_distance"])
        self.assertFalse(c.is_active)

    def test_finalize_short_and_long(self):
        now = [1700000000]
        c = T.TripCollector("d", perf=FakePerf(), now_fn=lambda: now[0])
        c.update(self._snap(t=0.0))
        c.update(self._snap(t=1.0))
        # 行走不到 1 米不落盘
        c._cur["total_distance"] = 0.5
        self.assertIsNone(c.finalize(now[0] + 5))
        self.assertFalse(c.is_active)
        # 足够里程退出时强制结束
        c2 = T.TripCollector("d", perf=FakePerf(), now_fn=lambda: now[0])
        c2.update(self._snap(t=0.0, dt=0.0))
        c2.update(self._snap(t=1.0, dt=1.0, vEgo=20.0))
        c2._cur["total_distance"] = 100.0
        p = c2.finalize(now[0] + 10)
        self.assertIsNotNone(p)
        self.assertEqual(p["device_id"], "d")
        self.assertIsNone(c2.finalize(now[0] + 11))

    def test_same_second_trip_id_dedup(self):
        now = [1700000000]
        c = T.TripCollector("d", perf=FakePerf(), now_fn=lambda: now[0])
        ids = []
        for _ in range(2):
            c.update(self._snap(gear="drive", t=0.0))
            c.update(self._snap(gear="drive", t=1.0))
            p = c.update(self._snap(gear="park", vEgo=0.0, t=2.0))
            ids.append(p["trip_id"])
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(ids[0], "d_1700000000")
        self.assertEqual(ids[1], "d_1700000000_2")


class TestStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = T.TripStore(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_pending_scan_bad_delete(self):
        self.store.ensure_dirs()
        p = _mk_payload()
        self.store.write_pending(p)
        self.assertEqual(self.store.pending_count(), 1)
        self.assertEqual(len(self.store.scan_pending()), 1)
        with open(os.path.join(self.tmp.name, "pending_bad.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(len(self.store.scan_pending()), 1)
        self.assertTrue(os.path.isdir(self.store.bad_dir))
        self.assertTrue(os.listdir(self.store.bad_dir))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "pending_bad.json")))
        self.store.delete_pending(p["trip_id"])
        self.assertEqual(self.store.pending_count(), 0)

    def test_history_reconcile_and_reload(self):
        self.store.ensure_dirs()
        p = _mk_payload()
        self.store.write_pending(p)
        trips = self.store.reconcile_history_from_pending()
        self.assertEqual(len(trips), 1)
        self.assertEqual(trips[0]["score"], T.score_trip(trips[0])[0])
        # 重复 reconcile 不重复
        trips2 = self.store.reconcile_history_from_pending()
        self.assertEqual(len(trips2), 1)
        self.assertEqual(len(self.store.load_history()), 1)
        self.assertEqual(self.store.load_history()[0]["trip_id"], p["trip_id"])

    def test_lifetime_and_report_roundtrip(self):
        self.store.ensure_dirs()
        life = T.new_lifetime("d")
        life["trip_count"] = 4
        self.store.save_lifetime(life)
        got = self.store.load_lifetime("d")
        self.assertEqual(got["trip_count"], 4)
        rep = T.build_report("d", [], life, now=1700000000)
        self.store.write_report(rep)
        self.assertEqual(T.read_json(self.store.report_path)["version"], T.REPORT_VERSION)


if __name__ == "__main__":
    unittest.main(verbosity=2)
