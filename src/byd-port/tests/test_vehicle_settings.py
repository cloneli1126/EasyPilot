"""P2-6 BYD 车辆设定项纯逻辑测试（不依赖 openpilot / opendbc）。"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "..", "files", "opendbc", "car", "byd", "byd_vehicle_settings.py")


def load():
  spec = importlib.util.spec_from_file_location("byd_vehicle_settings", MOD)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


VS = load()


class FakeParams:
  def __init__(self, data=None):
    self.data = dict(data or {})

  def get_bool(self, key):
    v = self.data.get(key)
    if isinstance(v, bool):
      return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")

  def get(self, key, return_default=False):
    return self.data.get(key)


def test_defaults_all_off():
  s = VS.BydVehicleSettings()
  assert not s.force_torque_correction
  assert not s.low_torque
  assert s.angle_offset_deg == 0
  assert not s.radar_distance
  s2 = VS.load_byd_vehicle_settings(FakeParams())
  assert not s2.force_torque_correction
  assert not s2.low_torque
  assert s2.angle_offset_deg == 0
  assert not s2.radar_distance


def test_load_reads_all_params():
  p = FakeParams({
    VS.FORCE_TORQUE_CORRECTION: "1",
    VS.LOW_TORQUE: True,
    VS.ANGLE_OFFSET: "5",
    VS.RADAR_DISTANCE: "true",
  })
  s = VS.load_byd_vehicle_settings(p)
  assert s.force_torque_correction is True
  assert s.low_torque is True
  assert s.angle_offset_deg == 5
  assert s.radar_distance is True
  assert VS.read_byd_radar_distance_enabled(p) is True


def test_clamp_and_format_angle_offset():
  assert VS.clamp_angle_offset(-100) == -10
  assert VS.clamp_angle_offset(100) == 10
  assert VS.clamp_angle_offset(1.6) == 2
  assert VS.clamp_angle_offset("abc") == 0
  assert VS.clamp_angle_offset(None) == 0
  assert VS.format_angle_offset_deg(0) == "0 度"
  assert VS.format_angle_offset_deg(3) == "+3 度"
  assert VS.format_angle_offset_deg(-2) == "-2 度"


def test_low_torque_limit():
  assert VS.apply_low_torque_limit(0, 300) == 0
  assert VS.apply_low_torque_limit(100, 300) == 100
  assert VS.apply_low_torque_limit(400, 300) == 180
  assert VS.apply_low_torque_limit(-400, 300) == -180
  assert VS.apply_low_torque_limit(400, 300, factor=0.5) == 150
  assert VS.apply_low_torque_limit("bad", 300) == 0


def test_force_torque_trim_pattern():
  amp = VS.TORQUE_TRIM_AMPLITUDE
  hp = VS.TORQUE_TRIM_HALF_PERIOD
  assert VS.force_torque_trim(0) == amp
  assert VS.force_torque_trim(hp - 1) == amp
  assert VS.force_torque_trim(hp) == -amp
  assert VS.force_torque_trim(2 * hp - 1) == -amp
  assert VS.force_torque_trim(2 * hp) == amp
  assert VS.force_torque_trim(10, amplitude=0) == 0


def test_reader_refreshes_by_tick():
  p = FakeParams()
  r = VS.BydVehicleParamReader(params=p, refresh_ticks=5)
  assert r.get().low_torque is False
  p.data[VS.LOW_TORQUE] = True
  # 第 0 次已加载，tick 1..4 用缓存，tick 5 重新加载
  for _ in range(4):
    assert r.get().low_torque is False
  assert r.get().low_torque is True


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
