"""speed_limit_cruise 纯逻辑测试（无 openpilot 依赖）。

运行：python src/features/cruise/test_speed_limit_cruise.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import speed_limit_cruise as slc  # noqa: E402


class _Params:
  def __init__(self, values=None, raise_bool=False):
    self.values = dict(values or {})
    self.raise_bool = raise_bool

  def get(self, key):
    return self.values.get(key)

  def get_bool(self, key):
    if self.raise_bool:
      raise KeyError(key)
    v = self.values.get(key)
    if v is None:
      return False
    if isinstance(v, (bytes, bytearray)):
      v = v.decode("utf-8", "replace")
    return str(v).strip().lower() in ("1", "true", "yes", "on")


class _Helper:
  def __init__(self, v_cruise=255.0):
    self.v_cruise_kph = v_cruise
    self.v_cruise_cluster_kph = v_cruise


def test_default_config_disabled():
  assert slc.read_config(_Params()) == (False, 0, 0)


def test_read_config_and_clamp():
  p = _Params({
    slc.PARAM_ENABLED: "1",
    slc.PARAM_LIMIT: "80",
    slc.PARAM_OFFSET: "999",
  })
  assert slc.read_config(p) == (True, 80, 20)
  p2 = _Params({slc.PARAM_ENABLED: b"0", slc.PARAM_LIMIT: "abc", slc.PARAM_OFFSET: "-99"})
  assert slc.read_config(p2) == (False, 0, -20)
  # get_bool 抛错时退回 get() 解析
  p3 = _Params({slc.PARAM_ENABLED: "true"}, raise_bool=True)
  assert slc.read_config(p3)[0] is True


def test_effective_target():
  assert slc.effective_cruise_target_kph(0, 0) == 0.0
  assert slc.effective_cruise_target_kph(-5, 10) == 0.0
  assert slc.effective_cruise_target_kph(80, 0) == 80.0
  assert slc.effective_cruise_target_kph(80, 10) == 90.0
  assert slc.effective_cruise_target_kph(5, -10) == 0.0
  assert slc.effective_cruise_target_kph(5, 0) == slc.V_CRUISE_MIN
  assert slc.effective_cruise_target_kph(150, 20) == slc.V_CRUISE_MAX
  assert slc.effective_cruise_target_kph(80, 999) == 100.0


def test_disabled_never_touches_helper():
  h = _Helper(70.0)
  assert slc.apply_speed_limit_cruise(h, False, 80, 0, True) is False
  assert h.v_cruise_kph == 70.0
  assert getattr(h, "_epl_slc_last_target") == 0.0


def test_not_engaged_clears_memory_only():
  h = _Helper(70.0)
  assert slc.apply_speed_limit_cruise(h, True, 80, 0, True) is True
  assert h.v_cruise_kph == 80.0
  # 巡航退出：不改速度，清记忆
  assert slc.apply_speed_limit_cruise(h, True, 90, 0, False) is False
  assert h.v_cruise_kph == 80.0
  assert h._epl_slc_last_target == 0.0
  # 再次激活：同一个限速也会重新跟随
  assert slc.apply_speed_limit_cruise(h, True, 80, 0, True) is True
  assert h.v_cruise_kph == 80.0


def test_edge_trigger_keeps_manual_override():
  h = _Helper(70.0)
  # 首次出现限速 80 -> 设到 80
  assert slc.apply_speed_limit_cruise(h, True, 80, 0, True) is True
  assert h.v_cruise_kph == 80.0 and h.v_cruise_cluster_kph == 80.0
  # 司机手动加到 85：限速没变，不能再拉回 80
  h.v_cruise_kph = 85.0
  assert slc.apply_speed_limit_cruise(h, True, 80, 0, True) is False
  assert h.v_cruise_kph == 85.0
  # 限速变到 90 -> 再跟随一次
  assert slc.apply_speed_limit_cruise(h, True, 90, 0, True) is True
  assert h.v_cruise_kph == 90.0
  # 偏移变化也算目标变化（90 + 10 -> 100）
  assert slc.apply_speed_limit_cruise(h, True, 90, 10, True) is True
  assert h.v_cruise_kph == 100.0


def test_limit_disappears_then_returns():
  h = _Helper(60.0)
  assert slc.apply_speed_limit_cruise(h, True, 80, 0, True) is True
  # 限速消失：保持 80，清记忆
  assert slc.apply_speed_limit_cruise(h, True, 0, 0, True) is False
  assert h.v_cruise_kph == 80.0
  assert h._epl_slc_last_target == 0.0
  # 司机改到 75 后，同样的 80 限速再次出现 -> 重新跟随
  h.v_cruise_kph = 75.0
  assert slc.apply_speed_limit_cruise(h, True, 80, 0, True) is True
  assert h.v_cruise_kph == 80.0


def test_target_clamped_to_legal_range():
  h = _Helper(60.0)
  assert slc.apply_speed_limit_cruise(h, True, 150, 20, True) is True
  assert h.v_cruise_kph == slc.V_CRUISE_MAX
  h2 = _Helper(60.0)
  assert slc.apply_speed_limit_cruise(h2, True, 5, 0, True) is True
  assert h2.v_cruise_kph == slc.V_CRUISE_MIN


if __name__ == "__main__":
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
  for t in tests:
    t()
    print(f"PASS {t.__name__}")
  print(f"{len(tests)}/{len(tests)} passed")
