"""自定义参数子页（P2-8 C3-R10）桩冒烟：6 行、默认关闭、展开/隐藏、写入/回读与钳位。

用法：python tools/torque_tuning_ui_smoke.py [--tree TREE路径]
"""

import argparse
import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import assist_ui_smoke as AS  # noqa: E402
import developer_ui_smoke as DS  # noqa: E402

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _ui_root(tree: str) -> str:
  root = os.path.join(tree, "openpilot", "selfdrive", "ui")
  return root if os.path.isdir(root) else os.path.join(tree, "selfdrive", "ui")


def _src_root(tree: str) -> str:
  root = os.path.join(tree, "openpilot", "selfdrive")
  return root if os.path.isdir(root) else os.path.join(tree, "selfdrive")


def _load(path: str, name: str):
  spec = importlib.util.spec_from_file_location(name, path)
  mod = importlib.util.module_from_spec(spec)
  sys.modules[name] = mod
  spec.loader.exec_module(mod)
  return mod


def run(tree: str) -> int:
  panel = os.path.join(_ui_root(tree), "layouts", "settings", "torque_tuning.py")
  pure = os.path.join(_src_root(tree), "controls", "lib", "epl_torque_tuning.py")
  if not os.path.isfile(panel):
    print(f"FAIL 找不到文件: {panel}")
    return 1
  if not os.path.isfile(pure):
    print(f"FAIL 找不到文件: {pure}")
    return 1

  AS._install_stubs()
  as_lv = sys.modules["openpilot.system.ui.widgets.list_view"]
  overlay_state = DS._install_extra_stubs()
  lv = sys.modules["openpilot.system.ui.widgets.list_view"]
  lv.ItemAction = as_lv.ItemAction
  lv.ListItem = as_lv.ListItem

  # DS 桩的 gui_app 没有 font / modal_overlay 字段，补上（torque overlay 渲染需要）
  app_mod = sys.modules["openpilot.system.ui.lib.application"]
  app_mod.gui_app.font = lambda weight: object()
  app_mod.gui_app.modal_overlay = None
  app_mod.gui_app.modal_callback = None

  for name in ("openpilot.selfdrive.controls", "openpilot.selfdrive.controls.lib"):
    AS._pkg(name)
  _load(pure, "openpilot.selfdrive.controls.lib.epl_torque_tuning")
  mod = _load(panel, "torque_tuning_under_test")
  layout = mod.TorqueTuningOverlay()
  failures = []

  if len(layout._scroller.items) != 6:
    failures.append(f"自定义参数页应有 6 行，实际 {len(layout._scroller.items)}")
  if layout._self_tune.action_item.get_state() or layout._custom.action_item.get_state():
    failures.append("Self-Tune / Enable Custom Tuning 默认应为关")
  if layout._relaxed.action_item.enabled:
    failures.append("Self-Tune 关闭时宽松设置应置灰")
  if layout._relaxed.action_item.get_state():
    failures.append("宽松设置默认应为关")
  if any(item.visible for item in (layout._override, layout._laf, layout._friction)):
    failures.append("Enable Custom Tuning 关闭时内部三行应隐藏")
  if layout._laf_text() != "2.50 m/s²":
    failures.append(f"LAF 默认应显示 2.50 m/s²，实际 {layout._laf_text()!r}")
  if layout._friction_text() != "0.10":
    failures.append(f"Friction 默认应显示 0.10，实际 {layout._friction_text()!r}")
  if "仅离线" not in layout._laf_title() or "仅离线" not in layout._friction_title():
    failures.append("手动实时调参关闭时标题应标「仅离线」")
  if any(v for v in layout._params.data.values()):
    failures.append("默认不应写入任何自定义扭矩参数")

  # Self-Tune + 宽松设置
  layout._on_self_tune(True)
  if not layout._self_tune.action_item.get_state():
    failures.append("_on_self_tune(True) 未回读")
  if not layout._relaxed.action_item.enabled:
    failures.append("打开 Self-Tune 后宽松设置应可用")
  layout._on_relaxed(True)
  if layout._params.data.get("LiveTorqueParamsRelaxedToggle") != "1":
    failures.append("LiveTorqueParamsRelaxedToggle 未写入 1")

  # 自定义调参展开
  layout._on_custom(True)
  if layout._params.data.get("CustomTorqueParams") != "1":
    failures.append("CustomTorqueParams 未写入 1")
  if not all(item.visible for item in (layout._override, layout._laf, layout._friction)):
    failures.append("打开 Enable Custom Tuning 后内部三行应可见")
  if not all(item.action_item.enabled for item in (layout._override, layout._laf, layout._friction)):
    failures.append("展开后内部三行应可用")

  # 手动实时调参 + 标题切换
  layout._on_override(True)
  if layout._params.data.get("TorqueParamsOverrideEnabled") != "1":
    failures.append("TorqueParamsOverrideEnabled 未写入 1")
  if "实时+离线" not in layout._laf_title() or "实时+离线" not in layout._friction_title():
    failures.append("手动实时调参开启后标题应标「实时+离线」")

  # LAF / Friction 步进与上下限
  layout._on_laf_plus()
  if layout._laf_text() != "2.51 m/s²":
    failures.append(f"+ 后 LAF 应显示 2.51 m/s²，实际 {layout._laf_text()!r}")
  if layout._params.data.get("TorqueParamsOverrideLatAccelFactor") != "2.51":
    failures.append("LAF 未按两位小数字符串写入")
  for _ in range(400):
    layout._on_laf_minus()
  if layout._laf_text() != "0.01 m/s²":
    failures.append(f"LAF 下限应为 0.01 m/s²，实际 {layout._laf_text()!r}")
  for _ in range(600):
    layout._on_laf_plus()
  if layout._laf_text() != "5.00 m/s²":
    failures.append(f"LAF 上限应为 5.00 m/s²，实际 {layout._laf_text()!r}")

  for _ in range(30):
    layout._on_friction_minus()
  if layout._friction_text() != "0.01":
    failures.append(f"Friction 下限应为 0.01，实际 {layout._friction_text()!r}")
  for _ in range(200):
    layout._on_friction_plus()
  if layout._friction_text() != "1.00":
    failures.append(f"Friction 上限应为 1.00，实际 {layout._friction_text()!r}")

  # 收起/再展开：与 C3 一致，只隐藏不清除内部已开启状态
  layout._on_custom(False)
  if any(item.visible for item in (layout._override, layout._laf, layout._friction)):
    failures.append("关闭 Enable Custom Tuning 后内部三行应隐藏")
  if layout._params.data.get("TorqueParamsOverrideEnabled") != "1":
    failures.append("关闭 Enable Custom Tuning 不应清除手动实时调参")
  layout._on_custom(True)
  if not layout._override.action_item.get_state():
    failures.append("再次展开后应保留手动实时调参为开")

  # 关闭 Self-Tune 清除宽松设置并置灰
  layout._on_self_tune(False)
  if "LiveTorqueParamsRelaxedToggle" in layout._params.data:
    failures.append("关闭 Self-Tune 应移除 LiveTorqueParamsRelaxedToggle")
  if layout._relaxed.action_item.get_state() or layout._relaxed.action_item.enabled:
    failures.append("关闭 Self-Tune 后宽松设置应回读为关并置灰")

  # show_event 回读外部参数
  layout._params.put_bool("LiveTorqueParamsToggle", True)
  layout._params.put_bool("LiveTorqueParamsRelaxedToggle", True)
  layout._params.put_bool("CustomTorqueParams", False)
  layout._params.put_bool("TorqueParamsOverrideEnabled", False)
  layout._params.put("TorqueParamsOverrideLatAccelFactor", "1.25")
  layout.show_event()
  if not layout._self_tune.action_item.get_state():
    failures.append("show_event 未回读 LiveTorqueParamsToggle")
  if not layout._relaxed.action_item.get_state():
    failures.append("show_event 未回读 LiveTorqueParamsRelaxedToggle")
  if layout._custom.action_item.get_state():
    failures.append("show_event 未回读 CustomTorqueParams=False")
  if layout._laf.action_item.enabled:
    failures.append("CustomTorqueParams=False 时内部行应重新置灰")
  if layout._override.visible or layout._laf.visible or layout._friction.visible:
    failures.append("show_event 后外部 CustomTorqueParams=False 应隐藏内部行")
  if layout._laf_text() != "1.25 m/s²":
    failures.append(f"show_event 未回读 LAF，实际 {layout._laf_text()!r}")

  # 渲染返回 -1；返回按钮关闭后返回 0 并清除覆盖层
  layout.show_event()
  rect = types.SimpleNamespace(x=0, y=0, width=1920, height=1080)
  if layout._render(rect) != -1:
    failures.append("覆盖层打开时 _render 应返回 -1")
  if layout._scroller.rendered != 1:
    failures.append("_render 未走到 Scroller")
  layout._close()
  if overlay_state["overlay"] is not None:
    failures.append("返回按钮未清除 modal overlay")
  if layout._render(rect) != 0:
    failures.append("关闭后 _render 应返回 0")

  if failures:
    for f in failures:
      print("FAIL", f)
    return 1
  print("ok   torque_tuning_ui_smoke 6 rows + expand + stepper clamp + readback")
  return 0


def main() -> int:
  ap = argparse.ArgumentParser(description="自定义参数子页桩冒烟")
  ap.add_argument("--tree", default=DEFAULT_TREE)
  args = ap.parse_args()
  return run(args.tree)


if __name__ == "__main__":
  sys.exit(main())
