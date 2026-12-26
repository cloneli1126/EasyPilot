#!/usr/bin/env python3
"""原地标定守护进程的本地测试（unittest，无第三方依赖，假 Params + 假采样源）。

跑法：python src/features/calibration/test_calibd.py
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import epl_calib as ec  # noqa: E402
import epl_calibd as cd  # noqa: E402


class FakeParams:
  """只支持 get / put 的内存 Params；字符串和整数都按文本存（与真 Params 的读回一致）。"""

  def __init__(self):
    self.d = {}

  def get(self, key):
    v = self.d.get(key)
    return None if v is None else str(v).encode("utf-8")

  def put(self, key, val):
    self.d[key] = val

  def s(self, key, default=""):
    v = self.d.get(key)
    return default if v is None else str(v)


def happy_samples(left_sign=-1, t0=0.0):
  """生成一整场顺利标定的采样序列（与 test_calib.drive_to_end 同构，独立一份避免耦合）。"""
  sess = ec.CalibSession()
  out = []
  t = t0
  while sess.state == "running" and t < t0 + 300:
    step = sess.step
    kw = {}
    if step.kind == "turn":
      steer = left_sign * 95.0 * (-step.side)
      kw = {"steer_deg": steer, "driver_torque": steer / 100.0, "eps_torque": steer / 50.0}
    elif step.kind == "full":
      steer = left_sign * 450.0 * (-step.side)
      kw = {"steer_deg": steer, "driver_torque": steer / 100.0, "eps_torque": steer / 50.0}
    elif step.kind == "gas":
      kw = {"gas": 0.8}
    elif step.kind == "brake":
      kw = {"brake": 0.7}
    elif step.kind == "button":
      kw = {"buttons": ["decelCruise"]}
    elif step.kind == "blinker":
      if not sess._seen_blinker:
        kw = {"left_blinker": step.side < 0, "right_blinker": step.side > 0}
    s = ec.make_sample(t, **kw)
    out.append(s)
    sess.update(s)
    t += 0.05
  return out


class _DaemonFixture(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="epl_calibd_test_")
    self.epl_root = os.path.join(self.tmp, "easypilot")
    self.calib_root = os.path.join(self.epl_root, "calib")
    self.paths = {"epl_root": self.epl_root, "calib_root": self.calib_root}
    self.params = FakeParams()
    self.queue = []
    self.logs = []
    self.now = 0.0
    self.daemon = cd.CalibDaemon(
      self.params, self.paths,
      sample_source=lambda _now: self.queue.pop(0) if self.queue else None,
      log=self.logs.append)

  def tearDown(self):
    self.daemon.close()
    shutil.rmtree(self.tmp, ignore_errors=True)

  def tick(self, dt=0.2):
    self.now += dt
    self.daemon.tick(now=self.now)

  def send_cmd(self, cmd, req):
    self.params.put("EplCalibCmd", cmd)
    self.params.put("EplCalibRequest", req)

  def live(self):
    with open(os.path.join(self.calib_root, "live.json"), "r", encoding="utf-8") as f:
      return json.load(f)

  def session_dirs(self):
    if not os.path.isdir(self.calib_root):
      return []
    return sorted(n for n in os.listdir(self.calib_root)
                  if os.path.isdir(os.path.join(self.calib_root, n)))


class TestCalibDaemon(_DaemonFixture):
  def test_idle_publishes_once(self):
    self.tick()
    self.assertEqual(self.params.s("EplCalibState"), "idle")
    self.assertEqual(self.params.s("EplCalibTotal"), str(len(ec.STEPS)))
    self.assertFalse(os.path.exists(os.path.join(self.calib_root, "live.json")))

  def test_start_records_and_finishes(self):
    self.tick()
    self.send_cmd("start", 1)
    self.tick(0.6)
    self.assertEqual(self.params.s("EplCalibState"), "running")
    self.assertEqual(self.params.s("EplCalibPrompt"), ec.STEPS[0].prompt)
    self.assertEqual(len(self.session_dirs()), 1)
    sess_dir = os.path.join(self.calib_root, self.session_dirs()[0])
    self.assertTrue(os.path.isfile(os.path.join(sess_dir, "samples.jsonl")))
    live = self.live()
    self.assertEqual(live["state"], "running")
    self.assertEqual(live["step_id"], "ready")
    self.assertEqual(live["total"], len(ec.STEPS))

    # 逐帧喂完整场采样（每 tick 取一帧）
    self.queue = happy_samples(t0=100.0)
    guard = 0
    while self.daemon._session.state == "running" and guard < 5000:
      self.tick()
      guard += 1
    self.assertEqual(self.daemon._session.state, "done")
    self.assertEqual(self.params.s("EplCalibState"), "done")
    self.assertEqual(self.params.s("EplCalibStep"), str(len(ec.STEPS)))
    self.assertEqual(self.params.s("EplCalibError"), "")
    self.assertIn("左 450°", self.params.s("EplCalibSummary"))

    # 落盘文件
    self.assertTrue(os.path.isfile(os.path.join(sess_dir, "summary.json")))
    self.assertTrue(os.path.isfile(os.path.join(sess_dir, "meta.json")))
    with open(os.path.join(sess_dir, "summary.json"), "r", encoding="utf-8") as f:
      summary = json.load(f)
    self.assertEqual(summary["state"], "done")
    self.assertEqual(summary["steps_done"], len(ec.STEPS))
    self.assertAlmostEqual(summary["steer_left_deg"], 450.0, delta=1.0)
    self.assertEqual(summary["buttons"], ["decelCruise"])
    self.assertIn("session", summary)
    with open(os.path.join(sess_dir, "meta.json"), "r", encoding="utf-8") as f:
      meta = json.load(f)
    self.assertEqual(meta["state"], "done")
    self.assertEqual(meta["steps_done"], len(ec.STEPS))
    self.assertGreater(meta["samples"], 0)

    # samples.jsonl 抽稀过（小于喂入的 100Hz 帧数，但按键帧必在）
    with open(os.path.join(sess_dir, "samples.jsonl"), "r", encoding="utf-8") as f:
      lines = [json.loads(x) for x in f if x.strip()]
    self.assertGreater(len(lines), 100)
    self.assertLess(len(lines), len(happy_samples(t0=100.0)))
    self.assertTrue(any(l.get("buttons") for l in lines))

    live = self.live()
    self.assertEqual(live["state"], "done")
    self.assertEqual(live["step_id"], "done")
    self.assertEqual(live["error"], "")

    # 同一请求序号不会重复开会话
    self.tick()
    self.assertEqual(len(self.session_dirs()), 1)
    self.assertEqual(self.params.s("EplCalibState"), "done")

  def test_stop_cmd_aborts_and_writes_summary(self):
    self.tick()
    self.send_cmd("start", 1)
    self.tick(0.6)
    self.queue = happy_samples(t0=200.0)[:40]
    for _ in range(10):
      self.tick()
    self.send_cmd("stop", 2)
    self.tick(0.6)
    self.assertEqual(self.params.s("EplCalibState"), "aborted")
    self.assertEqual(self.params.s("EplCalibError"), "用户停止")
    sess_dir = os.path.join(self.calib_root, self.session_dirs()[0])
    with open(os.path.join(sess_dir, "summary.json"), "r", encoding="utf-8") as f:
      summary = json.load(f)
    self.assertEqual(summary["state"], "aborted")
    self.assertEqual(summary["error"], "用户停止")
    self.assertEqual(self.live()["state"], "aborted")

  def test_second_session_gets_new_dir(self):
    self.tick()
    self.send_cmd("start", 1)
    self.tick(0.6)
    self.queue = happy_samples(t0=0.0)
    while self.daemon._session.state == "running":
      self.tick()
    self.send_cmd("start", 2)
    self.tick(0.6)
    self.assertEqual(len(self.session_dirs()), 2)
    self.assertEqual(self.params.s("EplCalibState"), "running")

  def test_moving_aborts(self):
    self.tick()
    self.send_cmd("start", 1)
    self.tick(0.6)
    self.queue = [ec.make_sample(0.0, v_ego=2.0)]
    self.tick()
    self.assertEqual(self.params.s("EplCalibState"), "aborted")
    self.assertIn("移动", self.params.s("EplCalibError"))

  def test_unknown_cmd_ignored(self):
    self.tick()
    self.send_cmd("bogus", 1)
    self.tick(0.6)
    self.assertEqual(self.params.s("EplCalibState"), "idle")
    self.assertEqual(self.session_dirs(), [])

  def test_missing_sample_source_keeps_running(self):
    self.tick()
    self.send_cmd("start", 1)
    self.tick(0.6)
    for _ in range(5):
      self.tick()
    self.assertEqual(self.params.s("EplCalibState"), "running")
    self.assertEqual(self.live()["step_id"], "ready")


class TestReplayAndCli(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="epl_calibd_cli_")
    self.samples = happy_samples(t0=0.0)
    self.path = os.path.join(self.tmp, "samples.jsonl")
    with open(self.path, "w", encoding="utf-8") as f:
      for s in self.samples:
        f.write(json.dumps(s, ensure_ascii=False) + "\n")

  def tearDown(self):
    shutil.rmtree(self.tmp, ignore_errors=True)

  def test_replay_samples(self):
    out = cd.replay_samples(self.samples)
    self.assertEqual(out["state"], "done")
    self.assertAlmostEqual(out["steer_left_deg"], 450.0, delta=1.0)
    self.assertEqual(out["buttons"], ["decelCruise"])

  def test_cli_replay(self):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      rc = cd.main(["--replay", self.path])
    self.assertEqual(rc, 0)
    out = json.loads(buf.getvalue())
    self.assertEqual(out["state"], "done")
    self.assertEqual(out["steps_done"], len(ec.STEPS))

  def test_cli_once(self):
    root = os.path.join(self.tmp, "easypilot")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      rc = cd.main(["--once", "--root", root])
    self.assertEqual(rc, 0)
    self.assertEqual(json.loads(buf.getvalue())["state"], "idle")

    os.makedirs(os.path.join(root, "calib"), exist_ok=True)
    with open(os.path.join(root, "calib", "live.json"), "w", encoding="utf-8") as f:
      json.dump({"state": "running", "step": 3, "total": len(ec.STEPS), "step_id": "center1"}, f)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      cd.main(["--once", "--root", root])
    out = json.loads(buf.getvalue())
    self.assertEqual(out["state"], "running")
    self.assertEqual(out["step_id"], "center1")


if __name__ == "__main__":
  unittest.main(verbosity=2)
