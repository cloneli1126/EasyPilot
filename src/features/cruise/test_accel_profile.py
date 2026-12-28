"""accel_profile 纯逻辑测试（无 openpilot 依赖）。

运行：python src/features/cruise/test_accel_profile.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import accel_profile as ap  # noqa: E402


class _Params:
  def __init__(self, values=None):
    self.values = dict(values or {})

  def get(self, key):
    return self.values.get(key)


class _Controller:
  pass


def test_default_config_off():
  assert ap.read_config(_Params()) == (0, 0)
  assert ap.apply_levels(0.8, -0.5, 0, 0) == (0.8, -0.5)


def test_levels_and_scales():
  assert ap.scale_start(0.8, 0) == 0.8
  assert ap.scale_start(0.8, 1) == 1.0
  assert abs(ap.scale_start(0.8, 2) - 1.2) < 1e-9
  assert ap.scale_stop(-0.5, 0) == -0.5
  assert ap.scale_stop(-0.5, 1) == -0.4
  assert abs(ap.scale_stop(-0.5, 2) - -0.3) < 1e-9
  # 0 加速度 / 非法输入不崩
  assert ap.scale_start(0.0, 2) == 0.0
  assert ap.scale_stop("bad", 2) == 0.0


def test_read_config_clamps_and_tolerates_bad_values():
  p = _Params({ap.PARAM_START_MODE: "9", ap.PARAM_STOP_MODE: "-3"})
  assert ap.read_config(p) == (ap.MODE_MAX, ap.MODE_OFF)
  p2 = _Params({ap.PARAM_START_MODE: "abc", ap.PARAM_STOP_MODE: b"2"})
  assert ap.read_config(p2) == (0, 2)


def test_epl_accel_profile_caches_and_falls_back():
  c = _Controller()
  values = {ap.PARAM_START_MODE: "1", ap.PARAM_STOP_MODE: "2"}
  calls = {"n": 0}

  def factory():
    calls["n"] += 1
    return _Params(values)

  def near(a, b):
    return abs(a[0] - b[0]) < 1e-9 and abs(a[1] - b[1]) < 1e-9

  assert near(ap.epl_accel_profile(c, 0.8, -0.5, params_factory=factory), (1.0, -0.3))
  assert near(ap.epl_accel_profile(c, 0.8, -0.5, params_factory=factory), (1.0, -0.3))
  assert calls["n"] == 1  # 命中缓存

  values[ap.PARAM_START_MODE] = "2"
  for _ in range(ap.READ_EVERY - 3):
    assert near(ap.epl_accel_profile(c, 0.8, -0.5, params_factory=factory), (1.0, -0.3))
  assert near(ap.epl_accel_profile(c, 0.8, -0.5, params_factory=factory), (1.2, -0.3))
  assert calls["n"] == 2


def test_factory_error_returns_official_values():
  c = _Controller()

  def boom():
    raise RuntimeError("no params")

  assert ap.epl_accel_profile(c, 0.8, -0.5, params_factory=boom) == (0.8, -0.5)


if __name__ == "__main__":
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
  for t in tests:
    t()
    print(f"PASS {t.__name__}")
  print(f"{len(tests)}/{len(tests)} passed")
