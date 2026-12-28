"""steer_limit_test 纯逻辑测试（无外部依赖）。

运行：python src/features/ui/test_steer_limit_test.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import steer_limit_test as SLT  # noqa: E402


def test_clamp_rounds():
  assert SLT.clamp_rounds(None) == SLT.ROUNDS_DEFAULT
  assert SLT.clamp_rounds("bad") == SLT.ROUNDS_DEFAULT
  assert SLT.clamp_rounds(0) == SLT.ROUNDS_MIN
  assert SLT.clamp_rounds(999) == SLT.ROUNDS_MAX
  assert SLT.clamp_rounds(7) == 7


def test_rounds_and_report():
  t = SLT.SteerLimitTest()
  t.reset(2)
  assert t.rounds_target == 2 and not t.finished
  seq = [(0.0, 0.1), (-200.0, 1.0), (200.0, 1.0), (-190.0, 1.0), (185.0, 1.0)]
  done = False
  for angle, dt in seq:
    done = t.update(angle, dt)
  assert done and t.finished
  assert t.rounds_done == 2
  assert t.min_deg == -200.0 and t.max_deg == 200.0
  assert t.max_rate_dps >= 390.0
  rep = t.report()
  assert "完成 2/2 轮" in rep
  assert "左 -200°" in rep and "右 200°" in rep
  assert "最大速率" in rep


def test_only_one_side_does_not_finish():
  t = SLT.SteerLimitTest()
  t.reset(1)
  for angle in (0.0, -100.0, -250.0, -260.0, 50.0):
    assert not t.update(angle, 0.5)
  assert t.rounds_done == 0
  assert not t.finished
  assert t.progress_text() == "0/1 轮"
  # 反向也能凑一轮
  assert t.update(200.0, 0.5)
  assert t.finished and t.rounds_done == 1


def test_bad_values_are_safe():
  t = SLT.SteerLimitTest()
  t.reset(1)
  t.update(float("nan"), 0.0)
  t.update(float("inf"), -1.0)
  t.update("bad", "bad")
  assert t.rounds_done == 0 and t.max_rate_dps == 0.0


def main():
  test_clamp_rounds()
  test_rounds_and_report()
  test_only_one_side_does_not_finish()
  test_bad_values_are_safe()
  print("OK")


if __name__ == "__main__":
  main()
