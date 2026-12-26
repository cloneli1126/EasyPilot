#!/usr/bin/env python3
"""数据采集器内核的本地测试（unittest，无第三方依赖）。

跑法：python src/features/collector/test_collector.py
"""

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import epl_collector as ec  # noqa: E402


def _w(path, data=b"x" * 100):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="epl_collector_test_")
        self.realdata = os.path.join(self.tmp, "realdata")
        self.swaglog = os.path.join(self.tmp, "logroot")
        self.epl = os.path.join(self.tmp, "easypilot")
        self.out = os.path.join(self.epl, "collector")
        self.crash = os.path.join(self.tmp, "crash")
        self.params = os.path.join(self.tmp, "params")

        os.makedirs(self.realdata)
        os.makedirs(self.swaglog)
        os.makedirs(self.epl)
        os.makedirs(self.crash)
        os.makedirs(self.params)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 造数据

    def make_route(self, route, segs, content=b"x" * 100, lock_segs=(), video=False):
        for seg in segs:
            seg_name = f"{route}--{seg}"
            seg_dir = os.path.join(self.realdata, route, seg_name)
            os.makedirs(seg_dir, exist_ok=True)
            _w(os.path.join(seg_dir, "rlog.zst"), content)
            _w(os.path.join(seg_dir, "qlog.zst"), content[: max(1, len(content) // 2)])
            if seg in lock_segs:
                _w(os.path.join(seg_dir, "rlog.lock"), b"")
            if video:
                _w(os.path.join(seg_dir, "qcamera.ts"), b"video" * 50)
                _w(os.path.join(seg_dir, "fcamera.hevc"), b"video" * 50)

    def make_boot(self, boot_id, data=b"boot"):
        return _w(os.path.join(self.realdata, "boot", f"{boot_id}.zst"), data)

    def make_swaglog(self, idx, data=b"log"):
        return _w(os.path.join(self.swaglog, f"swaglog.{idx:010d}"), data)

    def make_epl(self, name, data=b"{}\n"):
        return _w(os.path.join(self.epl, name), data)

    def make_crash(self, name, data=b"crash"):
        return _w(os.path.join(self.crash, name), data)

    def make_param(self, key, data=b"capnp-bytes"):
        return _w(os.path.join(self.params, key), data)

    def make_calib(self, session, fname, data=b"{}"):
        return _w(os.path.join(self.epl, "calib", session, fname), data)

    def make_collector(self, **kw):
        return ec.Collector(self.realdata, self.out, swaglog_root=self.swaglog,
                            epl_root=self.epl, crash_root=self.crash,
                            params_dir=self.params, **kw)


class TestSync(_Fixture):
    def test_copies_route_logs_only_skips_video_and_locked(self):
        self.make_route("00000001--2024-01-01--10-00-00", [0, 1], lock_segs=(1,), video=True)
        self.make_boot("00000001")
        self.make_swaglog(1)
        self.make_swaglog(2)
        self.make_epl("00000001--20240101T100000Z--00.jsonl")
        self.make_epl("00000001--20240101T100000Z--00.ready.jsonl")

        stats = self.make_collector().sync_once()

        seg0 = os.path.join(self.out, "routes", "00000001--2024-01-01--10-00-00",
                            "00000001--2024-01-01--10-00-00--0")
        self.assertTrue(os.path.isfile(os.path.join(seg0, "rlog.zst")))
        self.assertTrue(os.path.isfile(os.path.join(seg0, "qlog.zst")))
        # 视频一律不采
        self.assertFalse(os.path.exists(os.path.join(seg0, "qcamera.ts")))
        self.assertFalse(os.path.exists(os.path.join(seg0, "fcamera.hevc")))
        # 带 rlog.lock 的 segment 跳过
        seg1 = os.path.join(self.out, "routes", "00000001--2024-01-01--10-00-00",
                            "00000001--2024-01-01--10-00-00--1")
        self.assertFalse(os.path.exists(os.path.join(seg1, "rlog.zst")))
        # boot / swaglog / epl
        self.assertTrue(os.path.isfile(os.path.join(self.out, "boot", "00000001.zst")))
        self.assertTrue(os.path.isfile(os.path.join(self.out, "log", "swaglog.0000000001")))
        self.assertTrue(os.path.isfile(os.path.join(self.out, "epl", "00000001--20240101T100000Z--00.jsonl")))
        self.assertTrue(os.path.isfile(os.path.join(self.out, "epl", "00000001--20240101T100000Z--00.ready.jsonl")))
        self.assertTrue(os.path.isfile(os.path.join(self.out, "meta.json")))
        self.assertEqual(stats["routes"], 2)
        self.assertEqual(stats["boot"], 1)
        self.assertEqual(stats["log"], 2)
        self.assertEqual(stats["epl"], 2)
        self.assertEqual(stats["skipped"], 1)

    def test_second_sync_copies_nothing(self):
        self.make_route("00000001--2024-01-01--10-00-00", [0])
        c = self.make_collector()
        first = c.sync_once()
        self.assertGreater(first["copied"], 0)
        second = c.sync_once()
        self.assertEqual(second["copied"], 0)

    def test_locked_segment_copied_after_lock_removed(self):
        self.make_route("00000001--2024-01-01--10-00-00", [0], lock_segs=(0,))
        c = self.make_collector()
        c.sync_once()
        seg0 = os.path.join(self.out, "routes", "00000001--2024-01-01--10-00-00",
                            "00000001--2024-01-01--10-00-00--0")
        self.assertFalse(os.path.exists(os.path.join(seg0, "rlog.zst")))
        os.remove(os.path.join(self.realdata, "00000001--2024-01-01--10-00-00",
                               "00000001--2024-01-01--10-00-00--0", "rlog.lock"))
        stats = c.sync_once()
        self.assertGreaterEqual(stats["routes"], 2)
        self.assertTrue(os.path.isfile(os.path.join(seg0, "rlog.zst")))

    def test_keep_routes_limits_to_newest(self):
        self.make_route("00000001--2024-01-01--10-00-00", [0])
        self.make_route("00000002--2024-01-01--11-00-00", [0])
        self.make_route("00000003--2024-01-01--12-00-00", [0])
        c = self.make_collector(keep_routes=1)
        c.sync_once()
        routes_dir = os.path.join(self.out, "routes")
        self.assertEqual(os.listdir(routes_dir), ["00000003--2024-01-01--12-00-00"])

    def test_keep_boot_log_epl_limits(self):
        for i in range(1, 6):
            self.make_boot(f"{i:08d}")
            self.make_swaglog(i)
            self.make_epl(f"r{i:02d}--20240101T100000Z--00.jsonl")
        self.make_collector(keep_boot=2, keep_logs=3, keep_epl=3).sync_once()
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "boot"))), ["00000004.zst", "00000005.zst"])
        self.assertEqual(len(os.listdir(os.path.join(self.out, "log"))), 3)
        self.assertEqual(len(os.listdir(os.path.join(self.out, "epl"))), 3)

    def test_copies_calib_sessions_and_keeps_newest(self):
        for i in range(1, 5):
            sess = f"calib-20260101-12000{i}"
            self.make_calib(sess, "samples.jsonl", b'{"t":0}\n')
            self.make_calib(sess, "summary.json", b'{"state":"done"}')
        # calib 根下的 live.json 是实时状态，不镜像进导出目录
        _w(os.path.join(self.epl, "calib", "live.json"), b'{"state":"running"}')
        stats = self.make_collector(keep_calib=2).sync_once()
        self.assertEqual(stats["calib"], 4)
        calib_out = os.path.join(self.out, "calib")
        self.assertEqual(sorted(os.listdir(calib_out)),
                         ["calib-20260101-120003", "calib-20260101-120004"])
        self.assertEqual(sorted(os.listdir(os.path.join(calib_out, "calib-20260101-120004"))),
                         ["samples.jsonl", "summary.json"])
        self.assertFalse(os.path.exists(os.path.join(calib_out, "live.json")))
        st = ec.dir_stats(self.out)
        self.assertEqual(st["calib"], 4)
        stats2 = self.make_collector(keep_calib=2).sync_once()
        self.assertEqual(stats2["copied"], 0)
        self.assertEqual(stats2["calib"], 0)

    def test_missing_sources_do_not_raise(self):
        shutil.rmtree(self.realdata)
        stats = self.make_collector().sync_once()
        self.assertEqual(stats["copied"], 0)
        self.assertTrue(os.path.isfile(os.path.join(self.out, "meta.json")))


class TestCrashAndParams(_Fixture):
    def test_copies_tombstone_and_apport_crash_only(self):
        self.make_crash("tombstone_0", b"t")
        self.make_crash("abc.crash", b"c")
        self.make_crash("not_a_crash.txt", b"n")
        stats = self.make_collector().sync_once()
        crash_dir = os.path.join(self.out, "crash")
        self.assertEqual(sorted(os.listdir(crash_dir)), ["abc.crash", "tombstone_0"])
        self.assertEqual(stats["crash"], 2)

    def test_keep_crash_keeps_newest_by_mtime(self):
        for i in range(4):
            p = self.make_crash(f"tombstone_{i}", b"x" * (i + 1))
            os.utime(p, (1000 + i, 1000 + i))
        self.make_collector(keep_crash=2).sync_once()
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "crash"))),
                         ["tombstone_2", "tombstone_3"])

    def test_copies_carparams_snapshot_only(self):
        self.make_param("CarParams", b"cp")
        self.make_param("CarParamsPersistent", b"cpp")
        self.make_param("SomeOtherKey", b"nope")
        stats = self.make_collector().sync_once()
        params_dir = os.path.join(self.out, "params")
        self.assertEqual(sorted(os.listdir(params_dir)), ["CarParams", "CarParamsPersistent"])
        self.assertEqual(stats["params"], 2)

    def test_disabled_roots_copy_nothing(self):
        self.make_crash("tombstone_0")
        self.make_param("CarParams")
        c = ec.Collector(self.realdata, self.out, crash_root="", params_dir="")
        stats = c.sync_once()
        self.assertEqual(stats["crash"], 0)
        self.assertEqual(stats["params"], 0)
        self.assertFalse(os.path.exists(os.path.join(self.out, "crash")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "params")))

    def test_second_sync_skips_unchanged_crash(self):
        self.make_crash("tombstone_0")
        self.make_param("CarParams")
        c = self.make_collector()
        first = c.sync_once()
        self.assertEqual(first["crash"], 1)
        self.assertEqual(first["params"], 1)
        second = c.sync_once()
        self.assertEqual(second["copied"], 0)


class TestQuota(_Fixture):
    def test_drops_oldest_segment_until_under_quota(self):
        content = b"x" * 10000          # 每个 segment: rlog 10000 + qlog 5000 = 15000
        for i in range(1, 4):
            self.make_route(f"{i:08d}--2024-01-01--1{i}-00-00", [0], content=content)
        c = self.make_collector(max_bytes=32000)   # 45000 > 32000 → 删掉最老的一条后 30000 <= 32000
        stats = c.sync_once()
        routes_dir = os.path.join(self.out, "routes")
        left = sorted(os.listdir(routes_dir))
        self.assertEqual(left, ["00000002--2024-01-01--12-00-00",
                                "00000003--2024-01-01--13-00-00"])
        self.assertEqual(stats["dropped"], 2)  # 一个 segment 里的 rlog + qlog

    def test_keeps_newest_segment_even_if_alone_over_quota(self):
        content = b"x" * 50000
        self.make_route("00000001--2024-01-01--10-00-00", [0], content=content)
        c = self.make_collector(max_bytes=1000)
        c.sync_once()
        routes_dir = os.path.join(self.out, "routes")
        self.assertEqual(len(os.listdir(routes_dir)), 1)

    def test_route_dir_removed_when_all_segments_gone(self):
        content = b"x" * 10000
        self.make_route("00000001--2024-01-01--10-00-00", [0], content=content)
        self.make_route("00000002--2024-01-01--11-00-00", [0], content=content)
        c = self.make_collector(max_bytes=15000)
        c.sync_once()
        routes_dir = os.path.join(self.out, "routes")
        self.assertEqual(os.listdir(routes_dir), ["00000002--2024-01-01--11-00-00"])


class TestHelpers(_Fixture):
    def test_dir_stats(self):
        self.make_route("00000001--2024-01-01--10-00-00", [0, 1])
        self.make_boot("00000001")
        self.make_swaglog(0)
        self.make_epl("a.jsonl")
        self.make_collector().sync_once()
        st = ec.dir_stats(self.out)
        self.assertEqual(st["segments"], 2)
        self.assertEqual(st["boot"], 1)
        self.assertEqual(st["logs"], 1)
        self.assertEqual(st["epl"], 1)
        self.assertEqual(st["files"], 2 * 2 + 1 + 1 + 1 + 1)  # 各 segment 两个文件 + meta.json

    def test_collector_url(self):
        self.assertEqual(ec.collector_url(27190, ip="192.168.43.1"), "http://192.168.43.1:27190/")
        self.assertEqual(ec.collector_url(ip="10.0.0.2"), "http://10.0.0.2:27190/")
        self.assertTrue(ec.local_ip())

    def test_copy_if_changed_basic(self):
        src = _w(os.path.join(self.tmp, "src.bin"), b"abc")
        dst = os.path.join(self.tmp, "sub", "dst.bin")
        self.assertTrue(ec.copy_if_changed(src, dst))
        self.assertFalse(ec.copy_if_changed(src, dst))
        self.assertFalse(ec.copy_if_changed(os.path.join(self.tmp, "nope"), dst))
        # 源变了（大小不同）→ 重新拷
        _w(src, b"abcdef")
        self.assertTrue(ec.copy_if_changed(src, dst))
        self.assertEqual(os.path.getsize(dst), 6)

    def test_list_route_dirs_excludes_boot_and_hidden(self):
        os.makedirs(os.path.join(self.realdata, "boot"))
        os.makedirs(os.path.join(self.realdata, ".hidden"))
        os.makedirs(os.path.join(self.realdata, "00000001--x"))
        names = [n for n, _ in ec.list_route_dirs(self.realdata)]
        self.assertEqual(names, ["00000001--x"])

    def test_list_segments_numeric_order(self):
        route = "00000001--x"
        for seg in ("2", "10", "0", "1"):
            os.makedirs(os.path.join(self.realdata, route, f"{route}--{seg}"))
        names = [n for n, _ in ec.list_segments(os.path.join(self.realdata, route))]
        self.assertEqual(names, [f"{route}--{s}" for s in ("0", "1", "2", "10")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
