#!/usr/bin/env python3
"""feature: telemetry (写盘/封口/上传/接线) 的单元测试。

跑法（Windows 或 WSL 都行，只用标准库）：

    python src/features/telemetry/test_telemetry.py

注意 `epl_upload` 里 `from epl_log import ...` 是平铺导入（拷进设备树后就是那样导入的），
所以这里先把本目录塞进 sys.path。
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import epl_log           # noqa: E402
import epl_telemetry     # noqa: E402
import epl_upload        # noqa: E402


class FakeClock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeResp:
    def __init__(self, status_code, content_type=None):
        self.status_code = status_code
        self.headers = {"Content-Type": content_type} if content_type else {}


class FakeSession:
    """记下每次 PUT，按预设状态码回应。"""

    def __init__(self, status=201, content_type=None):
        self.calls = []
        self.status = status
        self.content_type = content_type

    def put(self, url, data=None, headers=None, timeout=None, **kw):
        self.calls.append({"url": url, "data": data, "headers": dict(headers or {}), **kw})
        return FakeResp(self.status, self.content_type)


class FakeParams:
    def __init__(self, **kv):
        self.kv = kv
        self.removed = []

    def get_bool(self, k):
        return bool(self.kv.get(k, False))

    def get(self, k):
        return self.kv.get(k)

    def put_bool(self, k, v):
        self.kv[k] = v

    def remove(self, k):
        self.removed.append(k)
        self.kv.pop(k, None)


class FakeCP:
    carFingerprint = "BYD_TANG_DMI_21"
    brand = "byd"
    radarUnavailable = False
    passive = False


def read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def only_file(root):
    names = [n for n in os.listdir(root) if n.endswith(epl_log.READY_SUFFIX) or n.endswith(".jsonl")]
    assert len(names) == 1, names
    return os.path.join(root, names[0])


class RecorderTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="epl-log-")
        self.clock = FakeClock(1000.0)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_one_line_per_event_and_fields_survive(self):
        r = epl_log.EplRecorder(self.root, route="abc|1700000000", now_fn=self.clock,
                                wall_fn=lambda: 1700000000.0)
        r.log("hb", v=12.3, allowed=1, lat=1)
        r.log("mads", frm="enabled", to="paused")
        r.close()
        path = only_file(self.root)
        lines = read_jsonl(path)
        self.assertEqual([x["k"] for x in lines], ["hb", "mads"])
        self.assertEqual(lines[0]["v"], 12.3)
        self.assertEqual(lines[1]["frm"], "enabled")
        self.assertIn("t", lines[0])

    def test_close_renames_to_ready_and_leaves_nothing_writable(self):
        r = epl_log.EplRecorder(self.root, now_fn=self.clock, wall_fn=lambda: 1700000000.0)
        r.log("hb", v=1)
        sealed = r.close()
        self.assertTrue(sealed.endswith(epl_log.READY_SUFFIX))
        self.assertEqual(os.listdir(self.root), [os.path.basename(sealed)])

    def test_route_is_sanitized(self):
        r = epl_log.EplRecorder(self.root, route="d|12--3/x", now_fn=self.clock,
                                wall_fn=lambda: 1700000000.0)
        r.log("hb", v=1)
        r.close()
        name = os.listdir(self.root)[0]
        self.assertNotIn("|", name)
        self.assertTrue(name.startswith("d_12--3_x--"))

    def test_size_rotation_seals_and_continues(self):
        r = epl_log.EplRecorder(self.root, rotate_bytes=200, now_fn=self.clock,
                                wall_fn=lambda: 1700000000.0)
        for i in range(20):
            r.log("hb", v=i, pad="x" * 20)
        r.close()
        ready = [n for n in os.listdir(self.root) if n.endswith(epl_log.READY_SUFFIX)]
        self.assertGreaterEqual(len(ready), 2)
        # 序号必须递增，不能互相覆盖
        self.assertEqual(len(ready), len(set(ready)))

    def test_time_rotation(self):
        wall = FakeClock(1700000000.0)
        r = epl_log.EplRecorder(self.root, rotate_seconds=10, now_fn=self.clock, wall_fn=wall)
        r.log("hb", v=1)
        first = r.path
        wall.t += 11
        r.log("hb", v=2)
        self.assertNotEqual(r.path, first)
        r.close()


class UploaderTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="epl-up-")
        self.clock = FakeClock()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _write_ready(self, name="a--t--00"):
        path = os.path.join(self.root, name + epl_log.READY_SUFFIX)
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"t":0,"k":"hb","v":1}\n')
        return path

    def test_upload_puts_gzip_and_removes_file(self):
        path = self._write_ready()
        session = FakeSession(201)
        up = epl_upload.EplUploader("https://log.example.com/epl/", "tok", "dev1", session=session)
        self.assertTrue(up.upload(path))
        self.assertFalse(os.path.exists(path))
        call = session.calls[0]
        self.assertEqual(call["url"], "https://log.example.com/epl/dev1/a--t--00.jsonl.gz")
        self.assertEqual(call["headers"]["Authorization"], "Bearer tok")
        self.assertEqual(call["headers"]["Content-Encoding"], "gzip")
        import gzip
        self.assertIn(b'"k":"hb"', gzip.decompress(call["data"]))

    def test_failed_upload_keeps_file(self):
        path = self._write_ready()
        up = epl_upload.EplUploader("https://x/epl", "", "d", session=FakeSession(500))
        self.assertFalse(up.upload(path))
        self.assertTrue(os.path.exists(path))

    def test_network_exception_is_swallowed(self):
        path = self._write_ready()

        class Boom:
            def put(self, *a, **kw):
                raise ConnectionError("no route")

        up = epl_upload.EplUploader("https://x/epl", "", "d", session=Boom())
        self.assertFalse(up.upload(path))
        self.assertTrue(os.path.exists(path))

    def test_pump_stops_at_first_failure(self):
        self._write_ready("a--1--00")
        self._write_ready("b--2--00")
        session = FakeSession(500)
        up = epl_upload.EplUploader("https://x/epl", "", "d", session=session)
        self.assertEqual(up.pump(self.root, limit=5), 0)
        self.assertEqual(len(session.calls), 1)

    def test_html_200_is_not_success(self):
        """站点 catch-all 回 index.html + 200：必须当失败，文件保留。

        这是实际踩到的坑：443 上有 SPA，任何未知路径都 200。只看状态码会把日志删掉。
        """
        path = self._write_ready()
        session = FakeSession(200, content_type="text/html; charset=utf-8")
        up = epl_upload.EplUploader("https://x/epl", "t", "d", session=session)
        self.assertFalse(up.upload(path))
        self.assertTrue(os.path.exists(path))
        self.assertEqual(up.pump(self.root, limit=5), 0)
        self.assertTrue(os.path.exists(path))

    def test_plain_2xx_still_counts(self):
        """正常服务端回 text/plain 的 201，不能被上面那条误伤。"""
        path = self._write_ready()
        up = epl_upload.EplUploader("https://x/epl", "t", "d",
                                    session=FakeSession(201, content_type="text/plain; charset=utf-8"))
        self.assertTrue(up.upload(path))
        self.assertFalse(os.path.exists(path))

    def test_prune_keeps_newest(self):
        paths = [self._write_ready(f"f{i}--t--00") for i in range(5)]
        for i, p in enumerate(paths):
            os.utime(p, (1000 + i, 1000 + i))     # 保证 mtime 顺序确定
        dropped = epl_upload.prune(self.root, max_files=2, max_bytes=10 ** 9)
        self.assertEqual(dropped, 3)
        left = sorted(os.listdir(self.root))
        self.assertEqual(left, [os.path.basename(paths[3]), os.path.basename(paths[4])])


class TelemetryTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="epl-tel-")
        self.params = FakeParams(EplLogEnabled=True, DongleId="dev1", CurrentRoute="r|1--0",
                                 EplLogUploadUrl="https://log.example.com/epl",
                                 EplLogUploadToken="tok")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _tel(self, **kw):
        t = epl_telemetry.EplTelemetry(self.params, cp=FakeCP(), root=self.root,
                                       start_thread=False, **kw)
        t.uploader.session = FakeSession(201) if t.uploader else None
        return t

    def test_disabled_writes_nothing(self):
        self.params.kv["EplLogEnabled"] = False
        t = self._tel()
        t.tick({"v": 1})
        t.stop()
        self.assertEqual(epl_upload.list_pending(self.root), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "x")))

    def test_boot_line_carries_car_fingerprint(self):
        t = self._tel()
        t.stop()
        t.recorder.close()
        kinds = [x["k"] for x in read_jsonl(only_file(self.root))]
        self.assertIn("boot", kinds)

    def test_heartbeat_dedupes_identical_snapshots(self):
        t = self._tel()
        snap = {"v": 10.0, "lat": 1, "allowed": 1}
        t.tick(snap, now=0.0)
        t.tick(snap, now=1.0)          # 没变化、未到 5 s -> 不写
        t.tick(snap, now=6.0)          # 到 5 s -> 再写一条
        t.tick({"v": 10.0, "lat": 1, "allowed": 1, "mads": "paused"}, now=6.5)   # 变了 -> 立刻写
        t.stop()
        t.recorder.close()
        hb = [x for x in read_jsonl(only_file(self.root)) if x["k"] == "hb"]
        self.assertEqual(len(hb), 3)
        self.assertEqual(hb[-1]["mads"], "paused")

    def test_blocked_is_reported_once_per_second(self):
        t = self._tel()
        snap = {"v": 10.0, "lat": 1, "allowed": 0}
        t.tick(snap, now=0.0)
        t.tick(snap, now=0.5)          # 还没到 1 s
        t.tick(snap, now=1.2)          # 记一条
        t.stop()
        t.recorder.close()
        blocked = [x for x in read_jsonl(only_file(self.root)) if x["k"] == "blocked"]
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0]["allowed"], 0)

    def test_queue_full_never_raises(self):
        t = self._tel()
        t._inline = False
        t._q = __import__("queue").Queue(maxsize=1)
        for i in range(10):
            t.tick({"v": float(i)})    # 每拍都变，才能真把队列压满
        self.assertGreater(t._drops, 0)

    def test_thread_mode_writes_and_seals(self):
        params = FakeParams(EplLogEnabled=True, DongleId="dev1", CurrentRoute="r|1--0")
        t = epl_telemetry.EplTelemetry(params, cp=FakeCP(), root=self.root)
        for i in range(3):
            t.tick({"v": float(i)}, now=float(i))
        t.stop()
        with open(only_file(self.root), encoding="utf-8") as f:
            self.assertGreaterEqual(len(f.readlines()), 3)

    def test_manual_upload_flag_uploads_and_clears(self):
        t = self._tel()
        t.recorder.log("hb", v=1)
        t.params.kv["EplLogUploadNow"] = True
        t._last_pump = time.monotonic()     # 绕过周期限制，验证 manual 分支本身
        t._maybe_pump()
        self.assertIn("EplLogUploadNow", t.params.removed)
        self.assertNotIn("EplLogUploadNow", t.params.kv)
        self.assertEqual(len(t.uploader.session.calls), 1)

    def _ready(self, name="x--t--00"):
        path = os.path.join(self.root, name + epl_log.READY_SUFFIX)
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"t":0,"k":"hb","v":1}\n')
        return path

    def test_ca_param_reaches_uploader_and_put(self):
        """自签证书：EplLogUploadCa 从参数走到 requests 的 verify。"""
        params = FakeParams(EplLogEnabled=True, DongleId="dev1",
                            EplLogUploadUrl="https://119.29.232.132/epl",
                            EplLogUploadCa="/data/easypilot/ca/root.crt")
        t = epl_telemetry.EplTelemetry(params, cp=FakeCP(), root=self.root, start_thread=False)
        self.assertEqual(t.uploader.ca, "/data/easypilot/ca/root.crt")

        t.uploader.session = FakeSession(201)   # 不真发请求
        self._ready()
        self.assertEqual(t.uploader.pump(self.root), 1)
        self.assertEqual(t.uploader.session.calls[0].get("verify"), "/data/easypilot/ca/root.crt")

    def test_no_ca_means_no_verify_kwarg(self):
        """有域名+公共证书的部署不该多传一个参数（也让注入的 fake session 干净）。"""
        t = self._tel()
        self.assertEqual(t.uploader.ca, "")
        self._ready()
        t.uploader.pump(self.root)
        self.assertNotIn("verify", t.uploader.session.calls[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
