"""curve_control 纯逻辑测试（无 openpilot 依赖）。

运行：python src/features/cruise/test_curve_control.py
"""

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import curve_control as cc  # noqa: E402


class _Params:
  def __init__(self, values=None):
    self.values = dict(values or {})

  def get(self, key):
    return self.values.get(key)


class _Controller:
  pass


def _near(a, b, tol=1e-9):
  return abs(a - b) < tol


def test_defaults_off():
  assert cc.read_config(_Params()) == (0, 0)
  assert cc.centering_gain(0.05, 0) == 1.0
  assert cc.curve_speed_limit_kph(0.01, 0) == 0.0


def test_centering_gain_ramp_and_modes():
  # 直道 / 阈值以下原样
  assert cc.centering_gain(0.0, 2) == 1.0
  assert cc.centering_gain(0.0019, 2) == 1.0
  # 满曲率处达到档位增益
  assert cc.centering_gain(0.01, 1) == 1.25
  assert cc.centering_gain(-0.02, 2) == 1.5
  # 中间线性
  mid = cc.centering_gain(0.006, 1)
  assert 1.0 < mid < 1.25
  assert _near(mid, 1.0 + 0.25 * (0.006 - 0.002) / 0.008)
  # 非法输入不炸
  assert cc.centering_gain("bad", 2) == 1.0
  assert cc.centering_gain(float("nan"), 2) == 1.0


def test_boost_feedback_scales_only_feedback():
  assert cc.boost_feedback(12.0, 10.0, 1.0) == 12.0
  assert _near(cc.boost_feedback(12.0, 10.0, 1.5), 13.0)
  assert _near(cc.boost_feedback(12.0, 10.0, 1.25), 12.5)
  # 限幅
  assert _near(cc.boost_feedback(12.0, 10.0, 3.0, pos_limit=15.0, neg_limit=-15.0), 15.0)
  assert _near(cc.boost_feedback(-12.0, -10.0, 3.0, pos_limit=15.0, neg_limit=-15.0), -15.0)
  assert cc.boost_feedback("bad", 0.0, 2.0) == 0.0


def test_curve_speed_limit():
  expected_100 = math.sqrt(cc.REF_LATERAL_ACCEL / 0.01) * 3.6
  assert _near(cc.curve_speed_limit_kph(0.01, 100), expected_100, 1e-6)
  assert _near(cc.curve_speed_limit_kph(-0.01, 50), expected_100 * 0.5, 1e-6)
  assert _near(cc.curve_speed_limit_kph(0.01, 125), expected_100 * 1.25, 1e-6)
  # 小曲率 / 非法 / 关闭
  assert cc.curve_speed_limit_kph(0.0001, 100) == 0.0
  assert cc.curve_speed_limit_kph(0.0, 100) == 0.0
  assert cc.curve_speed_limit_kph("bad", 100) == 0.0
  assert cc.curve_speed_limit_kph(0.01, 0) == 0.0
  # 曲率越大限速越低
  assert cc.curve_speed_limit_kph(0.01, 100) < cc.curve_speed_limit_kph(0.001, 100)


def test_read_config_clamps():
  p = _Params({cc.PARAM_CENTERING_MODE: "9", cc.PARAM_CURVE_SPEED_FACTOR: "999"})
  assert cc.read_config(p) == (2, 150)
  p2 = _Params({cc.PARAM_CENTERING_MODE: "-1", cc.PARAM_CURVE_SPEED_FACTOR: "abc"})
  assert cc.read_config(p2) == (0, 0)


def test_cached_helpers_and_fallback():
  c = _Controller()
  values = {cc.PARAM_CENTERING_MODE: "2", cc.PARAM_CURVE_SPEED_FACTOR: "100"}
  calls = {"n": 0}

  def factory():
    calls["n"] += 1
    return _Params(values)

  assert _near(cc.epl_curve_centering_gain(c, 0.01, params_factory=factory), 1.5)
  assert _near(cc.epl_curve_speed_cap_kph(c, 0.01, params_factory=factory),
               math.sqrt(cc.REF_LATERAL_ACCEL / 0.01) * 3.6, 1e-6)
  assert calls["n"] == 1  # 共用缓存，同一拍只读一次
  assert cc.epl_curve_centering_gain(c, 0.01, params_factory=factory) == 1.5

  def boom():
    raise RuntimeError("no params")

  c2 = _Controller()
  assert cc.epl_curve_centering_gain(c2, 0.01, params_factory=boom) == 1.0
  assert cc.epl_curve_speed_cap_kph(c2, 0.01, params_factory=boom) == 0.0


if __name__ == "__main__":
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
  for t in tests:
    t()
    print(f"PASS {t.__name__}")
  print(f"{len(tests)}/{len(tests)} passed")
