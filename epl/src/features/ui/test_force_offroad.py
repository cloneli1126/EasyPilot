"""强制下线/上线（Always Offroad）接线测试。

运行：python src/features/ui/test_force_offroad.py [tree路径]
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TREE = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))


def _read(path):
  with open(path, encoding="utf-8") as f:
    return f.read()


def _tree() -> str:
  return os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_TREE


def test_params_key():
  src = _read(os.path.join(_tree(), "common", "params_keys.h"))
  assert '{"OffroadMode", {CLEAR_ON_MANAGER_START, BOOL}}' in src
  # 不能变成 PERSISTENT，否则重启/manager 重启后会忘了退出强制下线
  assert '{"OffroadMode", {PERSISTENT' not in src


def test_hardwared_gates_onroad_and_startup():
  src = _read(os.path.join(_tree(), "system", "hardware", "hardwared.py"))
  assert '"not_always_offroad": True' in src
  assert 'offroad_mode = params.get_bool("OffroadMode")' in src
  assert 'onroad_conditions["not_always_offroad"] = not offroad_mode' in src
  assert 'startup_conditions["not_always_offroad"] = not offroad_mode' in src

  # 读取必须发生在 ign_edge 之前，这样开关一切换就能触发上下线边沿
  read_pos = src.index('offroad_mode = params.get_bool("OffroadMode")')
  edge_pos = src.index("ign_edge = (started_ts is not None)")
  assert read_pos < edge_pos

  # 等价的布尔逻辑：强制下线时无论点火/温度/启动条件都保持 offroad
  def should_start(started, ignition, temp_good, not_cycle, offroad_mode, startup_ok):
    onroad = ignition and temp_good and not_cycle and not offroad_mode
    return onroad and (started or startup_ok)

  assert should_start(False, True, True, True, False, True)
  assert not should_start(False, True, True, True, True, True)
  assert should_start(True, True, True, True, False, False)
  assert not should_start(True, True, True, True, True, False)


def test_pandad_reads_offroad_mode_directly():
  src = _read(os.path.join(_tree(), "selfdrive", "pandad", "pandad.cc"))
  assert 'is_onroad = params.getBool("IsOnroad") && !params.getBool("OffroadMode");' in src


def test_device_panel_has_both_actions():
  panel = _read(os.path.join(_tree(), "selfdrive", "ui", "layouts", "settings", "device.py"))
  for needle in (
    'self._params.get_bool("OffroadMode")',
    'tr("强制下线")',
    'tr("强制上线")',
    'self._params.put_bool_nonblocking("OffroadMode", enable)',
    '请先退出辅助驾驶再强制下线',
  ):
    assert needle in panel, needle

  # epl 源与树内文件一致，发布脚本才能保持同步
  src = _read(os.path.join(HERE, "device.py"))
  assert src == panel


def main():
  test_params_key()
  test_hardwared_gates_onroad_and_startup()
  test_pandad_reads_offroad_mode_directly()
  test_device_panel_has_both_actions()
  print("OK")


if __name__ == "__main__":
  main()
