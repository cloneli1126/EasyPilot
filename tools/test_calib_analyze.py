#!/usr/bin/env python3
"""tools/calib_analyze.py 的本地测试（unittest，无第三方依赖，只读临时目录）。

跑法：python tools/test_calib_analyze.py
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
REPO = os.path.dirname(HERE)
for p in (HERE, os.path.join(REPO, "src", "features", "calibration")):
  if p not in sys.path:
    sys.path.insert(0, p)

import calib_analyze as ca  # noqa: E402
import epl_calib as ec  # noqa: E402


def _samples():
  # 左负右正的合成数据：打到 ±450°，含油门 / 按键 / 转向灯
  out = []
  t = 0.0
  for steer, dt in ((0, 0.1), (-95, 0.1), (-450, 0.1), (0, 0.1), (95, 0.1), (450, 0.1), (0, 0.1)):
    out.append(ec.make_sample(t, steer_deg=steer, driver_torque=steer / 100.0, eps_torque=steer / 50.0))
    t += dt
  out.append(ec.make_sample(t, gas=0.75, brake=0.0))
  out.append(ec.make_sample(t + 0.1, gas=0.0, brake=0.6))
  out.append(ec.make_sample(t + 0.2, buttons=["decelCruise"]))
  out.append(ec.make_sample(t + 0.3, left_blinker=True))
  out.append(ec.make_sample(t + 0.4, right_blinker=True))
  return out


class TestCalibAnalyze(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="epl_calib_analyze_test_")
    self.sess = os.path.join(self.tmp, "calib-20261226-101500")
    os.makedirs(self.sess)
    self.samples = _samples()
    self.samples_path = os.path.join(self.sess, "samples.jsonl")
    with open(self.samples_path, "w", encoding="utf-8") as f:
      for s in self.samples:
        f.write(json.dumps(s, ensure_ascii=False) + "\n")

  def tearDown(self):
    shutil.rmtree(self.tmp, ignore_errors=True)

  def test_samples_only(self):
    samples, summary = ca.load_input(self.sess)
    self.assertEqual(len(samples), len(self.samples))
    self.assertIsNone(summary)
    rep = ca.build_report(samples, summary)
    m = rep["merged"]
    self.assertEqual(m["left_sign"], -1)
    self.assertAlmostEqual(m["steer_left_deg"], 450.0, delta=0.1)
    self.assertAlmostEqual(m["steer_right_deg"], 450.0, delta=0.1)
    self.assertAlmostEqual(m["gas_max"], 0.75, places=3)
    self.assertAlmostEqual(m["brake_max"], 0.6, places=3)
    self.assertEqual(m["buttons"], ["decelCruise"])
    self.assertTrue(m["blinker_left"])
    self.assertTrue(m["blinker_right"])
    self.assertAlmostEqual(m["left_full_driver_torque"], 4.5, delta=0.1)
    self.assertAlmostEqual(m["right_full_eps_torque"], 9.0, delta=0.2)
    text = ca.format_report(rep)
    self.assertIn("左极限: 450.0°", text)
    self.assertIn("decelCruise", text)
    self.assertIn("左 ✓", text)

  def test_summary_merges_and_overrides(self):
    with open(os.path.join(self.sess, "summary.json"), "w", encoding="utf-8") as f:
      json.dump({"session": "calib-20261226-101500", "state": "done", "steps_done": 14,
                 "steps_total": 14, "left90_driver_torque": -0.9, "steer_left_deg": 1.0}, f)
    samples, summary = ca.load_input(self.samples_path)
    rep = ca.build_report(samples, summary)
    m = rep["merged"]
    self.assertEqual(m["state"], "done")
    self.assertAlmostEqual(m["left90_driver_torque"], -0.9)
    self.assertAlmostEqual(m["steer_left_deg"], 450.0, delta=0.1)   # 采样重算优先
    self.assertIn("calib-20261226-101500", ca.format_report(rep))

  def test_cli_json_and_text(self):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      rc = ca.main([self.sess, "--json"])
    self.assertEqual(rc, 0)
    out = json.loads(buf.getvalue())
    self.assertIn("analysis", out)
    self.assertIn("merged", out)
    self.assertEqual(out["merged"]["buttons"], ["decelCruise"])

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      rc = ca.main([self.samples_path])
    self.assertEqual(rc, 0)
    self.assertIn("== 转角 ==", buf.getvalue())

  def test_missing_samples_exits(self):
    with self.assertRaises(SystemExit):
      ca.load_input(os.path.join(self.tmp, "nope"))


if __name__ == "__main__":
  unittest.main(verbosity=2)
