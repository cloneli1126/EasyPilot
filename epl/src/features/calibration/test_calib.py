#!/usr/bin/env python3
"""原地标定纯逻辑的本地测试（unittest，无第三方依赖）。

跑法：python src/features/calibration/test_calib.py
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import epl_calib as ec  # noqa: E402
import epl_calib_page as ep  # noqa: E402


class _FakeButton:
    def __init__(self, name):
        self.type = name


class _FakeCarState:
    def __init__(self):
        self.vEgo = 0.0
        self.gearShifter = "park"
        self.steeringAngleDeg = -12.5
        self.steeringTorque = -1.25
        self.steeringTorqueEps = -3.5
        self.gas = 0.25
        self.brake = 0.0
        self.leftBlinker = True
        self.rightBlinker = False
        self.buttonEvents = [_FakeButton("decelCruise")]


def drive_to_end(session, left_sign=-1, dt=0.05, t_start=0.0, max_t=300.0):
  """按当前步骤自动生成采样，把会话一路开到结束（返回 (samples, t_end)）。

  left_sign 是合成数据里「向左」的转向角符号（-1 模拟 BYD 常见负号，+1 模拟正号）。
  """
  samples = []
  t = t_start

  def tick(**kw):
    nonlocal t
    s = ec.make_sample(t, **kw)
    samples.append(s)
    session.update(s)
    t += dt
    return s

  while session.state == "running" and t < max_t:
    step = session.step
    kind = step.kind
    if kind == "ready":
      tick()
    elif kind == "turn":
      steer = left_sign * 95.0 * (-step.side)          # side=-1 左 → 左方向；+1 右 → 右方向
      tick(steer_deg=steer, driver_torque=steer / 100.0, eps_torque=steer / 50.0)
    elif kind == "center":
      tick()
    elif kind == "full":
      steer = left_sign * 450.0 * (-step.side)
      tick(steer_deg=steer, driver_torque=steer / 100.0, eps_torque=steer / 50.0)
    elif kind == "gas":
      tick(gas=0.8)
    elif kind == "brake":
      tick(brake=0.7)
    elif kind == "button":
      tick(buttons=["decelCruise"])
    elif kind == "blinker":
      key = "left_blinker" if step.side < 0 else "right_blinker"
      if session._seen_blinker:
        tick()
      else:
        tick(**{key: True})
    else:
      break
  return samples, t


class TestSteps(unittest.TestCase):
  def test_table_sanity(self):
    ids = [s.id for s in ec.STEPS]
    self.assertEqual(len(ids), len(set(ids)))
    self.assertEqual(ids[0], "ready")
    self.assertEqual(ids[-1], "blinker_right")
    kinds = {"ready", "turn", "center", "full", "gas", "brake", "button", "blinker"}
    for s in ec.STEPS:
      self.assertIn(s.kind, kinds, s.id)
      self.assertTrue(s.prompt)
      self.assertGreater(s.timeout_s, 0)
      self.assertGreaterEqual(s.hold_s, 0)
      if s.kind in ("turn", "full", "blinker"):
        self.assertIn(s.side, (-1, 1), s.id)

  def test_is_park(self):
    for g in ("park", "P", " Park "):
      self.assertTrue(ec.is_park(g))
    for g in ("drive", "reverse", "neutral", "", "sport"):
      self.assertFalse(ec.is_park(g))


class TestSession(unittest.TestCase):
  def test_happy_path_negative_left(self):
    sess = ec.CalibSession()
    samples, _ = drive_to_end(sess, left_sign=-1)
    self.assertEqual(sess.state, "done")
    self.assertEqual(sess.index, len(ec.STEPS))
    self.assertEqual(sess.left_sign, -1)
    self.assertEqual(sess.error, "")
    summary = sess.summary(samples)
    self.assertEqual(summary["state"], "done")
    self.assertEqual(summary["steps_done"], len(ec.STEPS))
    self.assertAlmostEqual(summary["steer_left_deg"], 450.0, delta=1.0)
    self.assertAlmostEqual(summary["steer_right_deg"], 450.0, delta=1.0)
    self.assertAlmostEqual(summary["steer_range_deg"], 900.0, delta=2.0)
    self.assertEqual(summary["left_sign"], -1)
    self.assertEqual(summary["buttons"], ["decelCruise"])
    self.assertTrue(summary["blinker_left"])
    self.assertTrue(summary["blinker_right"])
    self.assertAlmostEqual(summary["gas_max"], 0.8, places=3)
    self.assertAlmostEqual(summary["brake_max"], 0.7, places=3)
    self.assertAlmostEqual(summary["left_full_driver_torque"], 4.5, delta=0.1)
    self.assertAlmostEqual(summary["right_full_driver_torque"], 4.5, delta=0.1)
    self.assertAlmostEqual(summary["left_full_eps_torque"], 9.0, delta=0.2)
    self.assertIsNotNone(summary["friction_est"])
    self.assertGreater(summary["duration_s"], 0)
    self.assertEqual(len(summary["step_times"]), len(ec.STEPS))
    self.assertTrue(ec.human_summary(summary))

  def test_happy_path_positive_left(self):
    sess = ec.CalibSession()
    samples, _ = drive_to_end(sess, left_sign=1)
    self.assertEqual(sess.state, "done")
    self.assertEqual(sess.left_sign, 1)
    summary = sess.summary(samples)
    self.assertAlmostEqual(summary["steer_left_deg"], 450.0, delta=1.0)
    self.assertAlmostEqual(summary["steer_right_deg"], 450.0, delta=1.0)

  def test_move_aborts(self):
    sess = ec.CalibSession()
    sess.update(ec.make_sample(0.0))
    sess.update(ec.make_sample(0.1, v_ego=1.0))
    self.assertEqual(sess.state, "aborted")
    self.assertIn("移动", sess.error)
    # 中止后不再推进
    sess.update(ec.make_sample(0.2))
    self.assertEqual(sess.state, "aborted")

  def test_gas_in_drive_aborts(self):
    sess = ec.CalibSession()
    sess.update(ec.make_sample(0.0, gear="drive"))
    self.assertEqual(sess.state, "running")            # 没踩油门不中止
    sess.update(ec.make_sample(0.1, gear="drive", gas=0.5))
    self.assertEqual(sess.state, "aborted")
    self.assertIn("非 P 挡", sess.error)

  def test_gas_step_requires_park(self):
    sess = ec.CalibSession()
    drive_to_end(sess, left_sign=-1)                   # 先到 done 的完整序列
    sess2 = ec.CalibSession()
    samples = []
    t = 0.0
    # 手动推进到 gas 步骤前：直接构造一个 index 指向 gas 的会话
    sess2.index = [s.id for s in ec.STEPS].index("gas")
    sess2.left_sign = -1
    for _ in range(40):                                # 40 帧 * 0.05s = 2s，在 D 挡踩油门（> 中止阈值？不，气门要低于 0.2）
      sess2.update(ec.make_sample(t, gear="drive", gas=0.15))
      t += 0.05
    self.assertEqual(sess2.state, "running")           # 没到阈值、也没完成
    self.assertEqual(sess2.index, [s.id for s in ec.STEPS].index("gas"))
    for _ in range(30):                                # 换 P 挡踩油门 1.5s → 完成
      sess2.update(ec.make_sample(t, gear="park", gas=0.8))
      t += 0.05
    self.assertGreater(sess2.index, [s.id for s in ec.STEPS].index("gas"))
    self.assertAlmostEqual(sess2.meas["gas_max"], 0.8, places=3)

  def test_timeout_aborts(self):
    sess = ec.CalibSession()
    sess.index = 0
    for i in range(2000):                              # 100 s > ready 的 90 s，且一直挂着 D 挡不满足条件
      sess.update(ec.make_sample(i * 0.05, gear="drive"))
      if sess.state != "running":
        break
    self.assertEqual(sess.state, "aborted")
    self.assertIn("超时", sess.error)

  def test_stop(self):
    sess = ec.CalibSession()
    sess.update(ec.make_sample(0.0))
    self.assertEqual(sess.stop(), "aborted")
    self.assertEqual(sess.error, "用户停止")
    self.assertEqual(sess.stop(), "aborted")           # 幂等

  def test_button_step_records_first_events(self):
    sess = ec.CalibSession()
    sess.index = [s.id for s in ec.STEPS].index("button")
    sess.left_sign = -1
    sess._step_started_t = 0.0
    sess.update(ec.make_sample(0.0, buttons=["decelCruise"]))
    self.assertEqual(sess.index, [s.id for s in ec.STEPS].index("button") + 1)
    self.assertEqual(sess.meas["buttons"], ["decelCruise"])

  def test_blinker_requires_on_then_off(self):
    sess = ec.CalibSession()
    sess.index = [s.id for s in ec.STEPS].index("blinker_left")
    sess.left_sign = -1
    sess._step_started_t = 0.0
    sess.update(ec.make_sample(0.0))
    self.assertEqual(sess.index, [s.id for s in ec.STEPS].index("blinker_left"))  # 一直没开不完成
    sess.update(ec.make_sample(0.05, left_blinker=True))
    self.assertEqual(sess.index, [s.id for s in ec.STEPS].index("blinker_left"))  # 开着也不完成
    sess.update(ec.make_sample(0.10))
    self.assertEqual(sess.index, [s.id for s in ec.STEPS].index("blinker_left") + 1)
    self.assertTrue(sess.meas["blinker_left"])

  def test_progress_and_prompt(self):
    sess = ec.CalibSession()
    self.assertEqual(sess.step_id, "ready")
    self.assertIn("P 挡", sess.prompt)
    self.assertEqual(sess.progress, 0.0)
    sess.index = len(ec.STEPS)
    self.assertEqual(sess.step_id, "done")
    self.assertEqual(sess.progress, 1.0)


class TestAnalysis(unittest.TestCase):
  def test_empty(self):
    out = ec.analyze_samples([])
    self.assertEqual(out["samples"], 0)
    self.assertEqual(out["steer_range_deg"], 0.0)
    self.assertIsNone(out["friction_est"])

  def test_auto_left_sign(self):
    samples = [ec.make_sample(0.0, steer_deg=0), ec.make_sample(0.1, steer_deg=120),
               ec.make_sample(0.2, steer_deg=300)]
    out = ec.analyze_samples(samples)
    self.assertEqual(out["left_sign"], 1)
    self.assertAlmostEqual(out["steer_left_deg"], 300.0)
    self.assertAlmostEqual(out["steer_right_deg"], 0.0)
    self.assertAlmostEqual(out["duration_s"], 0.2)

  def test_friction_estimate(self):
    # 往外打到 100° 时驾驶员扭矩 2.0，回正经过 90° 时扭矩 0.5 → 摩擦 ≈ (2.0-0.5)/2 = 0.75
    samples = [
      ec.make_sample(0.0, steer_deg=0, driver_torque=0.0),
      ec.make_sample(0.1, steer_deg=95, driver_torque=2.0),
      ec.make_sample(0.2, steer_deg=100, driver_torque=2.2),
      ec.make_sample(0.3, steer_deg=88, driver_torque=0.5),   # 回正经过 90°：扭矩 0.5
      ec.make_sample(0.4, steer_deg=50, driver_torque=0.2),
    ]
    out = ec.analyze_samples(samples, left_sign=1)
    self.assertAlmostEqual(out["friction_est"], 0.75, places=2)

  def test_human_summary(self):
    text = ec.human_summary({"steer_left_deg": 452.3, "steer_right_deg": 448.1,
                             "left_full_driver_torque": 3.2, "right_full_driver_torque": 3.4,
                             "gas_max": 0.82, "buttons": ["decelCruise", "accelCruise"],
                             "friction_est": 0.61})
    self.assertIn("左 452° / 右 448°", text)
    self.assertIn("满舵扭矩", text)
    self.assertIn("油门 82%", text)
    self.assertIn("按键 decelCruise/accelCruise", text)
    self.assertIn("摩擦≈0.61", text)
    self.assertEqual(ec.human_summary({}), "")

  def test_sample_from_car_state(self):
    s = ec.sample_from_car_state(_FakeCarState(), 12.345)
    self.assertEqual(s["t"], 12.345)
    self.assertEqual(s["gear"], "park")
    self.assertAlmostEqual(s["steer_deg"], -12.5)
    self.assertAlmostEqual(s["driver_torque"], -1.25)
    self.assertAlmostEqual(s["eps_torque"], -3.5)
    self.assertAlmostEqual(s["gas"], 0.25)
    self.assertTrue(s["left_blinker"])
    self.assertFalse(s["right_blinker"])
    self.assertEqual(s["buttons"], ["decelCruise"])


class TestPage(unittest.TestCase):
  def test_page_is_self_contained(self):
    html = ep.calib_page_html().decode("utf-8")
    self.assertIn("<canvas", html)
    self.assertIn("fetch('state'", html)
    self.assertIn("left_full", html)
    self.assertIn("right_full", html)
    self.assertIn("blinker_left", html)
    self.assertNotIn("http://", html)                  # 不依赖外网 / CDN
    self.assertNotIn("https://", html)
    self.assertNotIn("<script src", html)

  def test_page_has_all_step_ids(self):
    html = ep.calib_page_html().decode("utf-8")
    for s in ec.STEPS:
      self.assertIn(s.id, html, s.id)


if __name__ == "__main__":
  unittest.main(verbosity=2)
