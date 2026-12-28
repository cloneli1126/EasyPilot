"""P2-5 强制扭矩横向控制纯逻辑测试（不依赖 openpilot / opendbc）。"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "..", "files", "opendbc", "car", "byd", "byd_lateral_control.py")


def load():
  spec = importlib.util.spec_from_file_location("byd_lateral_control", MOD)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


TL = load()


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


def test_default_off():
  assert TL.read_enforce_torque_control_enabled(FakeParams()) is False
  assert TL.ENFORCE_TORQUE_CONTROL == "EnforceTorqueControl"


def test_read_param():
  assert TL.read_enforce_torque_control_enabled(
    FakeParams({TL.ENFORCE_TORQUE_CONTROL: "1"})) is True
  assert TL.read_enforce_torque_control_enabled(
    FakeParams({TL.ENFORCE_TORQUE_CONTROL: "true"})) is True
  assert TL.read_enforce_torque_control_enabled(
    FakeParams({TL.ENFORCE_TORQUE_CONTROL: "0"})) is False


def test_read_failure_defaults_off():
  class BadParams:
    def get_bool(self, key):
      raise RuntimeError("params unavailable")

    def get(self, key, return_default=False):
      raise RuntimeError("params unavailable")

  assert TL.read_enforce_torque_control_enabled(BadParams()) is False


def test_already_torque_unchanged():
  torque_cars = {"BYD_TANG_DMI_21", "BYD_HAN_DM_20"}
  assert TL.use_torque_lateral("BYD_TANG_DMI_21", torque_cars, False) is True
  assert TL.use_torque_lateral("BYD_TANG_DMI_21", torque_cars, True) is True


def test_pid_car_requires_toggle_and_data():
  torque_cars = {"BYD_TANG_DMI_21"}
  # 关闭：保持原 PID 横向
  assert TL.use_torque_lateral("BYD_SONG_PLUS_DMI_22", torque_cars, False,
                               {"BYD_SONG_PLUS_DMI_22"}) is False
  # 打开且有扭矩标定：切扭矩横向
  assert TL.use_torque_lateral("BYD_SONG_PLUS_DMI_22", torque_cars, True,
                               {"BYD_SONG_PLUS_DMI_22"}) is True
  # 打开但无扭矩标定：不强行切
  assert TL.use_torque_lateral("BYD_SONG_PLUS_DMI_22", torque_cars, True, set()) is False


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
