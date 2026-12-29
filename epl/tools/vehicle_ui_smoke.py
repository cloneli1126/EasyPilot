"""车辆设定页（P2-6）桩冒烟：4 项存在、默认关闭、回调写入与回读、角度偏移 ±10° 钳位。

用法：python tools/vehicle_ui_smoke.py [--tree TREE路径]
"""

import argparse
import os
import sys
import types
import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import assist_ui_smoke as AS  # noqa: E402
import developer_ui_smoke as DS  # noqa: E402

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _load(path, name):
  spec = importlib.util.spec_from_file_location(name, path)
  mod = importlib.util.module_from_spec(spec)
  sys.modules[name] = mod
  spec.loader.exec_module(mod)
  return mod


def _install_byd_stub(tree: str):
  byd_dir = os.path.join(tree, "opendbc_repo", "opendbc", "car", "byd")
  if not os.path.isdir(byd_dir):
    byd_dir = os.path.join(tree, "opendbc", "car", "byd")
  module_path = os.path.join(byd_dir, "byd_vehicle_settings.py")
  for name in ("opendbc", "opendbc.car", "opendbc.car.byd"):
    if name not in sys.modules:
      pkg = types.ModuleType(name)
      pkg.__path__ = []
      sys.modules[name] = pkg
  sys.modules["opendbc.car.byd.byd_vehicle_settings"] = _load(module_path, "byd_vehicle_settings")


def run(tree: str) -> int:
  ui_root = os.path.join(tree, "openpilot", "selfdrive", "ui")
  if not os.path.isdir(ui_root):
    ui_root = os.path.join(tree, "selfdrive", "ui")
  panel = os.path.join(ui_root, "layouts", "settings", "vehicle.py")
  if not os.path.isfile(panel):
    print(f"FAIL 找不到文件: {panel}")
    return 1
  if not os.path.isfile(os.path.join(tree, "opendbc_repo", "opendbc", "car", "byd", "byd_vehicle_settings.py")) \
      and not os.path.isfile(os.path.join(tree, "opendbc", "car", "byd", "byd_vehicle_settings.py")):
    print(f"FAIL 找不到 byd_vehicle_settings.py: {tree}")
    return 1

  AS._install_stubs()
  as_list_view = sys.modules["openpilot.system.ui.widgets.list_view"]
  DS._install_extra_stubs()
  # developer 的桩重写了 list_view，只补了 toggle_item；把车辆页需要的基类补回来
  lv = sys.modules["openpilot.system.ui.widgets.list_view"]
  lv.ItemAction = as_list_view.ItemAction
  lv.ListItem = as_list_view.ListItem
  _install_byd_stub(tree)
  mod = _load(panel, "vehicle_under_test")
  layout = mod.VehicleLayout()
  failures = []

  if len(layout._scroller.items) != 4:
    failures.append(f"车辆设定页应有 4 项，实际 {len(layout._scroller.items)}")
  if layout._force_torque.action_item.get_state() or layout._low_torque.action_item.get_state() \
      or layout._radar_distance.action_item.get_state():
    failures.append("三个开关默认应为关闭")
  if layout._offset_text() != "0 度":
    failures.append(f"角度偏移默认应显示 0 度，实际 {layout._offset_text()!r}")
  if any(v for k, v in layout._params.data.items() if k.startswith("EplByd")):
    failures.append("默认不应写入任何 EplByd* 参数")

  layout._on_force_torque(True)
  layout._on_low_torque(True)
  layout._on_radar_distance(True)
  if layout._params.data.get("EplBydForceTorqueCorrection") != "1":
    failures.append("EplBydForceTorqueCorrection 未写入 1")
  if layout._params.data.get("EplBydLowTorque") != "1":
    failures.append("EplBydLowTorque 未写入 1")
  if layout._params.data.get("EplBydRadarDistance") != "1":
    failures.append("EplBydRadarDistance 未写入 1")
  if not (layout._force_torque.action_item.get_state() and layout._low_torque.action_item.get_state()
          and layout._radar_distance.action_item.get_state()):
    failures.append("三个开关写入后未回读为 True")

  layout._on_offset_plus()
  if layout._offset_text() != "+1 度":
    failures.append(f"+ 后应显示 +1 度，实际 {layout._offset_text()!r}")
  for _ in range(30):
    layout._on_offset_plus()
  if layout._offset_text() != "+10 度":
    failures.append(f"角度偏移上限应为 +10 度，实际 {layout._offset_text()!r}")
  for _ in range(40):
    layout._on_offset_minus()
  if layout._offset_text() != "-10 度":
    failures.append(f"角度偏移下限应为 -10 度，实际 {layout._offset_text()!r}")

  layout._params.put("EplBydAngleOffsetDeg", "-3")
  layout._params.put("EplBydLowTorque", "0")
  layout.show_event()
  if layout._offset_text() != "-3 度":
    failures.append("show_event 未回读角度偏移")
  if layout._low_torque.action_item.get_state():
    failures.append("show_event 未回读 EplBydLowTorque=0")
  if not layout._force_torque.action_item.get_state() or not layout._radar_distance.action_item.get_state():
    failures.append("show_event 未回读其余开关")

  if failures:
    for f in failures:
      print("FAIL " + f)
    return 1
  print("ok   vehicle_ui_smoke 4 items + toggles + angle offset clamp/readback")
  return 0


def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--tree", default=DEFAULT_TREE)
  args = ap.parse_args()
  return run(args.tree)


if __name__ == "__main__":
  sys.exit(main())
