"""acc_speed_step 纯逻辑测试（无 openpilot 依赖）。

运行：python src/features/cruise/test_acc_speed_step.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import acc_speed_step as step  # noqa: E402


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
  pass


def test_default_config_disabled():
  enabled, short, long = step.read_config(_Params())
  assert (enabled, short, long) == (False, 1, 5)
  assert step.step_delta(True, False, enabled, short, long) == 1.0
  assert step.step_delta(True, True, enabled, short, long) == 5.0
  assert abs(step.step_delta(False, False, enabled, short, long) - 1.6) < 1e-9
  assert abs(step.step_delta(False, True, enabled, short, long) - 8.0) < 1e-9


def test_enabled_uses_custom_steps():
  p = _Params({
    step.PARAM_ENABLED: "1",
    step.PARAM_SHORT_STEP: "2",
    step.PARAM_LONG_STEP: "10",
  })
  enabled, short, long = step.read_config(p)
  assert enabled is True and short == 2 and long == 10
  assert step.step_delta(True, False, enabled, short, long) == 2.0
  assert step.step_delta(True, True, enabled, short, long) == 10.0
  assert abs(step.step_delta(False, True, enabled, short, long) - 16.0) < 1e-9


def test_steps_clamped():
  p = _Params({step.PARAM_ENABLED: True, step.PARAM_SHORT_STEP: "99",
               step.PARAM_LONG_STEP: "-4"})
  enabled, short, long = step.read_config(p)
  assert enabled is True
  assert short == step.SHORT_STEP_MAX
  assert long == step.LONG_STEP_MIN


def test_bad_values_fall_back():
  p = _Params({step.PARAM_SHORT_STEP: "abc", step.PARAM_LONG_STEP: "oops"})
  assert step.read_config(p) == (False, 1, 5)
  # get_bool 抛错时退回 get() 解析
  p2 = _Params({step.PARAM_ENABLED: "true"}, raise_bool=True)
  assert step.read_config(p2)[0] is True


def test_epl_acc_step_caches_and_falls_back():
  helper = _Helper()
  values = {step.PARAM_ENABLED: "1", step.PARAM_SHORT_STEP: "3",
            step.PARAM_LONG_STEP: "15"}
  calls = {"n": 0}

  def factory():
    calls["n"] += 1
    return _Params(values)

  assert step.epl_acc_step(helper, True, False, params_factory=factory) == 3.0
  assert step.epl_acc_step(helper, True, True, params_factory=factory) == 15.0
  assert calls["n"] == 1  # 第二次命中缓存

  # 改参数后满 100 次重读（tick 1 已读，tick 100 再读）
  values[step.PARAM_SHORT_STEP] = "4"
  for _ in range(step.READ_EVERY - 3):
    assert step.epl_acc_step(helper, True, False, params_factory=factory) == 3.0
  assert step.epl_acc_step(helper, True, False, params_factory=factory) == 4.0
  assert calls["n"] == 2


def test_epl_acc_step_factory_error_disables():
  helper = _Helper()

  def boom():
    raise RuntimeError("no params")

  assert step.epl_acc_step(helper, True, True, params_factory=boom) == 5.0


if __name__ == "__main__":
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
  for t in tests:
    t()
    print(f"PASS {t.__name__}")
  print(f"{len(tests)}/{len(tests)} passed")
