"""限速标志解析的纯逻辑测试（不依赖 opendbc / cereal）。

运行：python src/byd-port/tests/test_speed_limit.py
"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "..", "files", "opendbc", "car", "byd", "speed_limit.py")


def load():
  spec = importlib.util.spec_from_file_location("byd_speed_limit", MOD)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


SL = load()


def test_off_is_unknown():
  assert SL.parse_speed_limit_kph(False, 80) == 0


def test_on_with_limit():
  assert SL.parse_speed_limit_kph(True, 80) == 80


def test_float_rounds_to_int():
  assert SL.parse_speed_limit_kph(True, 79.6) == 80


def test_negative_or_zero_is_unknown():
  assert SL.parse_speed_limit_kph(True, -5) == 0
  assert SL.parse_speed_limit_kph(True, 0) == 0


def test_implausible_value_rejected():
  assert SL.parse_speed_limit_kph(True, 1270) == 0
  assert SL.parse_speed_limit_kph(True, 205) == 0


def test_garbage_does_not_raise():
  assert SL.parse_speed_limit_kph(True, None) == 0
  assert SL.parse_speed_limit_kph(True, "abc") == 0
  assert SL.parse_speed_limit_kph(1, "80") == 80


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
