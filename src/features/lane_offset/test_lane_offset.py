"""lane_offset 纯逻辑测试（无 openpilot 依赖）。

运行：python src/features/lane_offset/test_lane_offset.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import lane_offset as LO  # noqa: E402


class _Params:
  def __init__(self, values=None):
    self.values = dict(values or {})

  def get(self, key):
    return self.values.get(key)


def test_zero_offset_is_exact_noop():
  assert LO.lane_offset_curvature(0, 20.0) == 0.0
  assert LO.apply_lane_offset(0.0123, 0, 20.0) == 0.0123


def test_sign_and_clamp():
  # 正值向左 -> 正曲率；负值向右 -> 负曲率
  assert LO.lane_offset_curvature(10, 20.0) > 0
  assert LO.lane_offset_curvature(-10, 20.0) < 0
  # 越界夹到 ±20cm，超过 20 的结果与 20 相同
  assert LO.lane_offset_curvature(99, 20.0) == LO.lane_offset_curvature(20, 20.0)
  assert LO.lane_offset_curvature(-99, 20.0) == LO.lane_offset_curvature(-20, 20.0)


def test_formula_preview_distance():
  # v=10m/s, preview=2s => d=20m；κ=2*0.2/400=0.001
  k = LO.lane_offset_curvature(20, 10.0, preview_t=2.0, min_distance=10.0)
  assert abs(k - 0.001) < 1e-12
  # 低速用最小距离 10m：κ=2*0.2/100=0.004
  k_low = LO.lane_offset_curvature(20, 0.5)
  assert abs(k_low - 0.004) < 1e-12


def test_speed_zero_and_invalid():
  assert LO.lane_offset_curvature(10, 0.0) == 0.0
  assert LO.lane_offset_curvature(10, -3.0) == 0.0
  assert LO.lane_offset_curvature(10, "oops") == 0.0
  assert LO.lane_offset_curvature("abc", 20.0) == 0.0


def test_apply_adds_bias():
  base = 0.01
  out = LO.apply_lane_offset(base, 10, 20.0)
  bias = LO.lane_offset_curvature(10, 20.0)
  assert abs(out - (base + bias)) < 1e-12


def test_snap_and_read_params():
  assert LO.snap_offset_cm(0) == 0
  assert LO.snap_offset_cm(7) == 5
  assert LO.snap_offset_cm(8) == 10
  assert LO.snap_offset_cm(17) == 15
  assert LO.snap_offset_cm(-17) == -15
  assert LO.snap_offset_cm(999) == 20
  assert LO.snap_offset_cm(-999) == -20
  assert LO.read_lane_offset_cm(_Params({LO.PARAM_LANE_OFFSET: "-15"})) == -15
  assert LO.read_lane_offset_cm(_Params({LO.PARAM_LANE_OFFSET: "50"})) == 20
  assert LO.read_lane_offset_cm(_Params()) == 0


if __name__ == "__main__":
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
  for t in tests:
    t()
    print(f"PASS {t.__name__}")
  print(f"{len(tests)}/{len(tests)} passed")
