"""C3-R10 扭矩横向自定义参数纯逻辑测试（不依赖 openpilot）。"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "epl_torque_tuning.py")


def load():
  spec = importlib.util.spec_from_file_location("epl_torque_tuning", MOD)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


TT = load()


class FakeParams:
  def __init__(self, data=None):
    self.data = dict(data or {})

  def get_bool(self, key):
    v = self.data.get(key, False)
    if isinstance(v, bool):
      return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")

  def get(self, key, return_default=False):
    return self.data.get(key)

  def put(self, key, value):
    self.data[key] = value

  def put_bool(self, key, value):
    self.data[key] = bool(value)

  def remove(self, key):
    self.data.pop(key, None)


class FakeTorqueParams:
  def __init__(self, factor=1.5, offset=0.0, friction=0.2):
    self.latAccelFactor = factor
    self.latAccelOffset = offset
    self.friction = friction


class FakeMessage:
  def __init__(self, factor=1.5, offset=0.0, friction=0.2, use_params=True, live_valid=True):
    self.useParams = use_params
    self.liveValid = live_valid
    self.latAccelFactorFiltered = factor
    self.latAccelOffsetFiltered = offset
    self.frictionCoefficientFiltered = friction


class FakePid:
  def __init__(self):
    self.resets = 0

  def reset(self):
    self.resets += 1


class FakeController:
  def __init__(self):
    self.applied = []
    self.pid = FakePid()

  def update_live_torque_params(self, factor, offset, friction):
    self.applied.append((factor, offset, friction))


def test_defaults_match_c3():
  p = FakeParams()
  assert TT.lat_accel_factor_scaled(p) == 250
  assert TT.friction_scaled(p) == 10
  assert TT.format_scaled(TT.lat_accel_factor_scaled(p)) == "2.50"
  assert TT.format_scaled(TT.friction_scaled(p)) == "0.10"
  assert TT.override_lat_accel_factor(p) == 2.5
  assert TT.override_friction(p) == 0.1


def test_scaled_read_write_and_clamp():
  p = FakeParams()
  assert TT.write_scaled_param(p, TT.TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR, 1, 500, 0) == 1
  assert p.data[TT.TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR] == "0.01"
  assert TT.write_scaled_param(p, TT.TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR, 1, 500, 999) == 500
  assert p.data[TT.TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR] == "5.00"
  assert TT.write_scaled_param(p, TT.TORQUE_PARAMS_OVERRIDE_FRICTION, 1, 100, 150) == 100
  assert p.data[TT.TORQUE_PARAMS_OVERRIDE_FRICTION] == "1.00"
  # 损坏的字符串回退默认值
  p.data[TT.TORQUE_PARAMS_OVERRIDE_FRICTION] = b"not-a-number"
  assert TT.friction_scaled(p) == 10


def test_learning_requested_truth_table():
  assert TT.learning_requested(False, False) is False
  assert TT.learning_requested(True, False) is True
  assert TT.learning_requested(False, True) is False
  assert TT.learning_requested(True, True) is False


def test_learning_values_validation():
  base = (2.0, 0.0, 0.2)
  assert TT.learning_values_valid((2.0, 0.0, 0.2), base) is True
  assert TT.learning_values_valid((1.0, 0.5, 1.0), base) is True
  assert TT.learning_values_valid((0.9, 0.0, 0.2), base) is False   # factor < 0.5x
  assert TT.learning_values_valid((2.1, 0.6, 0.2), base) is False   # offset > 0.5
  assert TT.learning_values_valid((2.0, 0.0, 1.1), base) is False   # friction > 5x
  assert TT.learning_values_valid((2.0, 0.0, 0.2), (0.0, 0.0, 0.2)) is False
  assert TT.learning_values_valid((float("nan"), 0.0, 0.2), base) is False


def test_live_guard_select_and_fallback():
  base = (2.0, 0.0, 0.2)
  guard = TT.LiveTorqueGuard(base)
  p = FakeParams({TT.LIVE_TORQUE_PARAMS_TOGGLE: True})
  msg = FakeMessage(2.2, 0.1, 0.25)
  assert guard.select(p, msg, True) == ("live", (2.2, 0.1, 0.25))
  assert guard.using_live is True

  # 关闭 Self-Tune：下一拍回到 baseline
  p.put_bool(TT.LIVE_TORQUE_PARAMS_TOGGLE, False)
  assert guard.select(p, msg, True) == ("baseline", base)
  assert guard.using_live is False
  assert guard.select(p, msg, True) == ("static", None)

  # 手动实时调参优先，不能使用学习值
  p.put_bool(TT.LIVE_TORQUE_PARAMS_TOGGLE, True)
  p.put_bool(TT.TORQUE_PARAMS_OVERRIDE_ENABLED, True)
  assert guard.select(p, msg, True) == ("static", None)


def test_live_guard_apply_updates_controller():
  base = (2.0, 0.0, 0.2)
  controller = FakeController()
  guard = TT.LiveTorqueGuard(base)
  p = FakeParams({TT.LIVE_TORQUE_PARAMS_TOGGLE: True})
  assert guard.apply(controller, p, FakeMessage(2.1, 0.05, 0.22), True) == "live"
  assert controller.applied[-1] == (2.1, 0.05, 0.22)
  p.put_bool(TT.LIVE_TORQUE_PARAMS_TOGGLE, False)
  assert guard.apply(controller, p, FakeMessage(), True) == "static"
  assert controller.applied[-1] == base
  assert controller.pid.resets == 1


def test_custom_estimator_baseline():
  p = FakeParams({
    TT.TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR: "1.75",
    TT.TORQUE_PARAMS_OVERRIDE_FRICTION: "0.35",
  })
  # Enforce 关闭或 Custom 关闭时保持原标定
  assert TT.custom_estimator_baseline(False, True, p, 2.0, 0.2) == (2.0, 0.2)
  assert TT.custom_estimator_baseline(True, False, p, 2.0, 0.2) == (2.0, 0.2)
  assert TT.custom_estimator_baseline(True, True, p, 2.0, 0.2) == (1.75, 0.35)


def test_relaxed_bounds_and_buckets():
  assert TT.custom_sanity_bounds(False, True, False, 0.3, 0.5) == (0.3, 0.5)
  assert TT.custom_sanity_bounds(True, False, False, 0.3, 0.5) == (0.3, 0.5)
  assert TT.custom_sanity_bounds(True, True, False, 0.3, 0.5) == (1.0, 1.0)
  assert TT.custom_sanity_bounds(True, True, True, 0.5, 0.8) == (0.5, 0.8)
  assert TT.relaxed_bucket_points(False) == [1, 200, 300, 500, 500, 300, 200, 1]
  assert TT.relaxed_bucket_points(True) == [0.1, 20, 30, 50, 50, 30, 20, 0.1]


def test_override_step_and_restore():
  p = FakeParams({
    TT.ENFORCE_TORQUE_CONTROL: True,
    TT.TORQUE_PARAMS_OVERRIDE_ENABLED: True,
    TT.TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR: "1.75",
    TT.TORQUE_PARAMS_OVERRIDE_FRICTION: "0.35",
  })
  tp = FakeTorqueParams(2.0, 0.0, 0.2)
  ov = TT.TorqueOverride(p, (2.0, 0.0, 0.2), update_frames=3)
  assert ov.step(tp) is True  # frame 0
  assert tp.latAccelFactor == 1.75 and tp.friction == 0.35
  assert ov.step(tp) is False  # frame 1
  # 关闭覆盖后，到周期才恢复 baseline
  p.put_bool(TT.TORQUE_PARAMS_OVERRIDE_ENABLED, False)
  assert ov.step(tp) is False  # frame 2
  assert ov.step(tp) is True   # frame 3
  assert tp.latAccelFactor == 2.0 and tp.friction == 0.2
  assert tp.latAccelOffset == 0.0
  assert ov.active is False


def test_override_requires_enforce():
  p = FakeParams({
    TT.ENFORCE_TORQUE_CONTROL: False,
    TT.TORQUE_PARAMS_OVERRIDE_ENABLED: True,
    TT.TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR: "1.75",
    TT.TORQUE_PARAMS_OVERRIDE_FRICTION: "0.35",
  })
  tp = FakeTorqueParams(2.0, 0.0, 0.2)
  ov = TT.TorqueOverride(p, (2.0, 0.0, 0.2), update_frames=1)
  assert ov.step(tp) is False
  assert tp.latAccelFactor == 2.0 and tp.friction == 0.2


def main():
  tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
  failed = 0
  for name, fn in tests:
    try:
      fn()
      print(f"ok   {name}")
    except AssertionError as e:
      failed += 1
      print(f"FAIL {name}: {e}")
    except Exception as e:
      failed += 1
      print(f"ERROR {name}: {e!r}")
  print(f"\n{len(tests) - failed}/{len(tests)} passed")
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
