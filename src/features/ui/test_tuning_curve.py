"""tuning_curve 纯逻辑测试（无外部依赖）。

运行：python src/features/ui/test_tuning_curve.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import tuning_curve as TC  # noqa: E402


def test_mode_helpers():
  assert TC.clamp_tuning_mode(None) == 0
  assert TC.clamp_tuning_mode("abc") == 0
  assert TC.clamp_tuning_mode(99) == TC.TUNING_CURVE_MAX
  assert TC.clamp_tuning_mode(-1) == 0
  assert TC.mode_label(TC.TUNING_CURVE_LAT_ACCEL) == "横向加速度"
  assert TC.mode_label(TC.TUNING_CURVE_CURVATURE) == "曲率"


def test_push_finite_and_normalize():
  c = TC.TuningCurve(maxlen=4)
  c.reset(TC.TUNING_CURVE_LAT_ACCEL)
  assert c.mode == TC.TUNING_CURVE_LAT_ACCEL
  assert len(c) == 0
  c.push(0.0, 0.0)
  c.push(1.0, 0.5)
  c.push(float("nan"), float("inf"))
  assert len(c) == 3
  d, a = c.samples()
  assert d == [0.0, 1.0, 0.0]
  assert a == [0.0, 0.5, 0.0]
  nd, na = c.normalized()
  assert len(nd) == len(na) == 3
  assert nd[0][0] == 0.0 and abs(nd[-1][0] - 1.0) < 1e-9
  # 数值越大，y 越小（屏幕坐标）
  assert nd[1][1] < nd[0][1]
  for pts in (nd, na):
    for _x, y in pts:
      assert 0.0 <= y <= 1.0


def test_maxlen_keeps_latest_and_flat_range():
  c = TC.TuningCurve(maxlen=3)
  for v in (1.0, 2.0, 3.0, 4.0):
    c.push(v, v)
  d, _ = c.samples()
  assert d == [2.0, 3.0, 4.0]
  lo, hi = c.range()
  assert lo < 2.0 and hi > 4.0
  flat = TC.TuningCurve(maxlen=4)
  flat.push(0.3, 0.3)
  flat.push(0.3, 0.3)
  flo, fhi = flat.range()
  assert flo < 0.3 < fhi
  assert flat.scale_text().replace(".", "").isdigit()

  empty = TC.TuningCurve()
  assert empty.normalized() == ([], [])
  assert empty.range() == (-1.0, 1.0)

  flat.reset(2)
  assert flat.mode == 2 and len(flat) == 0


def main():
  test_mode_helpers()
  test_push_finite_and_normalize()
  test_maxlen_keeps_latest_and_flat_range()
  print("OK")


if __name__ == "__main__":
  main()
