"""chip_logic 的表驱动测试（纯 Python，不需要 raylib / openpilot）。

运行：python src/features/ui/test_chip_logic.py
"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load():
  spec = importlib.util.spec_from_file_location("chip_logic", os.path.join(HERE, "chip_logic.py"))
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


L = load()


def base(**kw) -> dict:
  s = {
    "lat_active": False,
    "op_active": False,
    "lane_change_state": "off",
    "lane_change_direction": "none",
    "left_blinker": False,
    "right_blinker": False,
    "left_blindspot": False,
    "right_blindspot": False,
  }
  s.update(kw)
  return s


def keys(chips):
  return [c["key"] for c in chips]


# ------------------------------------------------------------------ 空态

def test_nothing_happening_draws_nothing():
  assert L.compute_chips(base()) == []


def test_missing_fields_do_not_raise():
  assert L.compute_chips({}) == []


# ------------------------------------------------------------------ 横向独立

def test_lat_only_when_steering_without_acc():
  chips = L.compute_chips(base(lat_active=True, op_active=False))
  assert keys(chips) == ["lat_only"]


def test_no_lat_only_when_fully_active():
  """ACC 也激活时官方界面已经表达了，不需要再标。"""
  assert L.compute_chips(base(lat_active=True, op_active=True)) == []


def test_no_lat_only_when_neither_active():
  assert L.compute_chips(base(lat_active=False, op_active=False)) == []


# ------------------------------------------------------------------ 变道事件

def test_changing_shows_direction():
  chips = L.compute_chips(base(lat_active=True, op_active=True,
                               lane_change_state=L.CHANGING, lane_change_direction="left"))
  assert keys(chips) == ["changing"]
  assert chips[0]["dir"] == "left"


def test_finishing_counts_as_changing():
  chips = L.compute_chips(base(lane_change_state=L.FINISHING, lane_change_direction="right"))
  assert keys(chips) == ["changing"]


def test_waiting_before_moving():
  chips = L.compute_chips(base(lane_change_state=L.PRE, lane_change_direction="right"))
  assert keys(chips) == ["waiting"]
  assert chips[0]["dir"] == "right"


def test_lat_only_and_changing_stack():
  """MADS 脱离 ACC 变道时，两个角标同时有意义，常量的在前。"""
  chips = L.compute_chips(base(lat_active=True, op_active=False,
                               lane_change_state=L.CHANGING, lane_change_direction="left"))
  assert keys(chips) == ["lat_only", "changing"]


# ------------------------------------------------------------------ 盲区

def test_blindspot_blocks_only_same_side():
  chips = L.compute_chips(base(left_blinker=True, left_blindspot=True))
  assert keys(chips) == ["blindspot"]
  assert chips[0]["dir"] == "left"


def test_blindspot_other_side_is_ignored():
  """打左灯、右侧有车：不该显示任何拦截。"""
  assert L.compute_chips(base(left_blinker=True, right_blindspot=True)) == []


def test_blinker_without_car_does_not_show():
  assert L.compute_chips(base(left_blinker=True)) == []


def test_blindspot_hidden_once_lane_change_started():
  """已经动起来了就别再喊"有车"，否则和实际行为矛盾。"""
  chips = L.compute_chips(base(left_blinker=True, left_blindspot=True,
                               lane_change_state=L.CHANGING, lane_change_direction="left"))
  assert keys(chips) == ["changing"]


# ------------------------------------------------------------------ 已变道 latch

def test_update_latch_sets_on_falling_edge_with_blinker():
  latched, side = L.update_latch(L.CHANGING, "off", "left", True, False, False, None)
  assert latched is True and side == "left"


def test_update_latch_needs_blinker():
  assert L.update_latch(L.CHANGING, "off", "left", False, False, False, None) == (False, None)


def test_update_latch_holds_while_blinker_on():
  latched, side = L.update_latch("off", "off", "left", True, False, True, "left")
  assert latched is True and side == "left"


def test_update_latch_clears_when_blinker_off():
  assert L.update_latch("off", "off", "none", False, False, True, "left") == (False, None)


def test_update_latch_ignores_still_changing():
  assert L.update_latch(L.CHANGING, L.FINISHING, "right", True, False, False, None) == (False, None)


def test_update_latch_falls_back_to_blinker_side():
  latched, side = L.update_latch(L.FINISHING, "off", "none", False, True, False, None)
  assert latched is True and side == "right"


def test_latched_chip_shown_with_blinker():
  chips = L.compute_chips(base(left_blinker=True, latched=True, latch_dir="left"))
  assert keys(chips) == ["latched"]
  assert chips[0]["dir"] == "left"


def test_latched_chip_hidden_without_blinker():
  assert L.compute_chips(base(latched=True, latch_dir="left")) == []


def test_latched_chip_yields_to_changing():
  chips = L.compute_chips(base(left_blinker=True, latched=True, latch_dir="left",
                               lane_change_state=L.CHANGING, lane_change_direction="left"))
  assert keys(chips) == ["changing"]


# ------------------------------------------------------------------ 上限

def test_at_most_two_chips():
  chips = L.compute_chips(base(lat_active=True, op_active=False, left_blinker=True,
                               left_blindspot=True, lane_change_state=L.PRE,
                               lane_change_direction="left"))
  assert len(chips) <= 2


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
  print(f"\n{len(tests) - failed}/{len(tests)} passed")
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
