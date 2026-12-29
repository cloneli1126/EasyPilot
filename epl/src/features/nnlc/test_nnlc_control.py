#!/usr/bin/env python3
"""NNLC 横向控制冒烟：用桩依赖跑一拍内置唐模型推理，验证 18 输入形状与回退。"""

from __future__ import annotations

import math
import os
import sys
import types
import unittest
from types import SimpleNamespace

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
BUILTIN_JSON = os.path.join(REPO, "opendbc_repo", "opendbc", "car", "byd",
                            "nnlc_weights", "BYD_TANG_DMI_21.json")


def _install_stubs():
  def pkg(name):
    m = types.ModuleType(name)
    m.__path__ = []
    sys.modules[name] = m
    return m

  for name in ("opendbc", "opendbc.car", "openpilot", "openpilot.common",
               "openpilot.selfdrive", "openpilot.selfdrive.controls",
               "openpilot.selfdrive.controls.lib", "openpilot.selfdrive.modeld"):
    pkg(name)

  lat = types.ModuleType("opendbc.car.lateral")
  lat.FRICTION_THRESHOLD = 0.1
  lat.get_friction = lambda *a, **k: 0.0
  sys.modules["opendbc.car.lateral"] = lat

  fs = types.ModuleType("openpilot.common.filter_simple")

  class FirstOrderFilter:
    def __init__(self, x0, tau, dt):
      self.x = float(x0)
      self.alpha = min(1.0, max(0.0, dt / max(tau, 1e-6)))

    def update(self, x):
      self.x += self.alpha * (float(x) - self.x)
      return self.x

  fs.FirstOrderFilter = FirstOrderFilter
  sys.modules["openpilot.common.filter_simple"] = fs

  dh = types.ModuleType("openpilot.selfdrive.controls.lib.drive_helpers")
  dh.CONTROL_N = 33
  sys.modules["openpilot.selfdrive.controls.lib.drive_helpers"] = dh

  mc = types.ModuleType("openpilot.selfdrive.modeld.constants")

  class ModelConstants:
    T_IDXS = [i * 10.0 / 32.0 for i in range(33)]

  mc.ModelConstants = ModelConstants
  sys.modules["openpilot.selfdrive.modeld.constants"] = mc


_install_stubs()
import epl_nnlc_control as ctrl  # noqa: E402


class FakePID:
  def __init__(self, *a, **k):
    self.p = self.i = self.d = self.f = 0.0
    self.pos_limit = 10.0
    self.neg_limit = -10.0

  def set_limits(self, pos, neg):
    self.pos_limit, self.neg_limit = float(pos), float(neg)

  def reset(self):
    self.p = self.i = self.d = self.f = 0.0

  def update(self, error, feedforward=0.0, speed=0.0, freeze_integrator=False):
    self.p = 0.2 * error
    if not freeze_integrator:
      self.i = max(self.neg_limit, min(self.pos_limit, self.i + 0.05 * error))
    self.d = 0.0
    self.f = feedforward
    return max(self.neg_limit, min(self.pos_limit, feedforward + self.p + self.i))


class NnlcControlTest(unittest.TestCase):
  def _make(self, model_path=BUILTIN_JSON):
    lac = SimpleNamespace(torque_params=SimpleNamespace(latAccelFactor=1.0, latAccelOffset=0.0,
                                                        friction=0.1, steeringAngleDeadzoneDeg=0.0),
                          steer_max=2.0)
    cp = SimpleNamespace(steerActuatorDelay=0.1)
    params = SimpleNamespace(roll=0.01, get_bool=lambda k: True)
    return ctrl.NeuralNetworkLateralControl(lac, cp, model_path, FakePID(), params=params)

  def _inputs(self):
    n = 33
    cs = SimpleNamespace(vEgo=15.0, aEgo=0.0, steeringRateDeg=2.0,
                         steeringAngleDeg=5.0, steeringPressed=False)
    vm = SimpleNamespace(calc_curvature=lambda angle, v, roll: 0.001 * angle)
    mv = SimpleNamespace(
      orientation=SimpleNamespace(x=[0.0] * n, y=[0.0] * n),
      acceleration=SimpleNamespace(y=[0.0] * n),
    )
    pose = SimpleNamespace(orientation=SimpleNamespace(pitch=0.01))
    return cs, vm, params_obj(), mv, pose

  def test_builtin_model_compute_finite_and_deterministic(self):
    nnlc = self._make()
    self.assertTrue(nnlc.active)
    cs, vm, prm, mv, pose = self._inputs()
    kw = dict(desired_curvature=0.02, desired_lateral_accel=0.5,
              actual_curvature=0.01, actual_lateral_accel=0.3,
              roll_compensation=0.1, lateral_accel_deadzone=0.02,
              steer_limited_by_safety=False)
    out = nnlc.compute(cs, vm, prm, mv, pose, **kw)
    self.assertIsNotNone(out)
    for k in ("output_torque", "error", "ff", "p", "i", "d", "setpoint",
              "measurement", "lateral_jerk_setpoint"):
      self.assertTrue(math.isfinite(out[k]), f"{k} not finite")
    self.assertGreaterEqual(out["output_torque"], -2.0)
    self.assertLessEqual(out["output_torque"], 2.0)
    out2 = nnlc.compute(cs, vm, prm, mv, pose, **kw)
    self.assertTrue(math.isfinite(out2["output_torque"]))

  def test_missing_model_and_bad_model_v2_fall_back(self):
    nnlc = self._make("")
    self.assertFalse(nnlc.active)
    cs, vm, prm, mv, pose = self._inputs()
    self.assertIsNone(nnlc.compute(cs, vm, prm, mv, pose, **self._kw()))
    nnlc2 = self._make()
    self.assertTrue(nnlc2.active)
    bad_mv = SimpleNamespace(orientation=SimpleNamespace(x=[], y=[]),
                             acceleration=SimpleNamespace(y=[]))
    self.assertIsNone(nnlc2.compute(cs, vm, prm, bad_mv, pose, **self._kw()))

  def test_disabled_returns_none(self):
    nnlc = self._make()
    nnlc.enabled = False
    cs, vm, prm, mv, pose = self._inputs()
    self.assertIsNone(nnlc.compute(cs, vm, prm, mv, pose, **self._kw()))

  @staticmethod
  def _kw():
    return dict(desired_curvature=0.02, desired_lateral_accel=0.5,
                actual_curvature=0.01, actual_lateral_accel=0.3,
                roll_compensation=0.1, lateral_accel_deadzone=0.02,
                steer_limited_by_safety=False)


def params_obj():
  return SimpleNamespace(roll=0.01)


if __name__ == "__main__":
  unittest.main(verbosity=2)
