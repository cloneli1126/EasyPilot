"""开发者设置页（0.10.x 树）桩冒烟：构造 + P2-7 回调 + 可见性 + 错误日志弹窗。

用法：
  python tools/developer_ui_smoke.py [--tree TREE路径]

复用 assist_ui_smoke 的 raylib/openpilot 桩，额外补 ssh_key / ConfirmDialog / gui_app，
真实加载 epl_visual_settings.py、crash_logs.py、developer.py，覆盖：
  * 13 行（官方 7 + 高级控制 + 调参/转向/轮数/报告 + 错误日志）
  * 默认隐藏调参/转向四行，打开「显示高级控制」后显示、关闭后重新隐藏
  * 调参模式 / 转弯轮数写入参数并在 show_event 后回显
  * 转向测试报告读取
  * 「错误日志」按钮弹出 rich ConfirmDialog，关闭按钮唯一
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

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class FakeParams:
  def __init__(self):
    self.data = {}

  def _as_str(self, value):
    if isinstance(value, bool):
      return "1" if value else "0"
    if isinstance(value, (bytes, bytearray)):
      return value.decode("utf-8", "replace")
    return str(value)

  def get(self, key, return_default=False):
    return self.data.get(key)

  def get_bool(self, key):
    v = self.data.get(key)
    if v is None:
      return False
    if isinstance(v, bool):
      return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")

  def put(self, key, value):
    self.data[key] = self._as_str(value)

  def put_bool(self, key, value):
    self.data[key] = "1" if value else "0"

  def remove(self, key):
    self.data.pop(key, None)


class FakeWidget:
  def __init__(self):
    self._rect = None

  def set_rect(self, rect):
    self._rect = rect

  def render(self, rect=None):
    return None


class FakeAction:
  def __init__(self, state=False):
    self.state = bool(state)
    self.enabled = True
    self.selected = 0

  def set_state(self, state):
    self.state = bool(state)

  def get_state(self):
    return self.state

  def set_enabled(self, enabled):
    self.enabled = bool(enabled)

  def set_selected_button(self, index):
    self.selected = int(index)

  def get_selected_button(self):
    return self.selected


class FakeItem:
  def __init__(self, title="", action_item=None, callback=None, description=""):
    self.title = title
    self.action_item = action_item or FakeAction()
    self.callback = callback
    self.description = description
    self.visible = True

  def set_visible(self, visible):
    self.visible = bool(visible)


class FakeScroller:
  def __init__(self, items, **kwargs):
    self.items = items
    self.shown = 0
    self.rendered = 0

  def show_event(self):
    self.shown += 1

  def hide_event(self):
    pass

  def render(self, rect):
    self.rendered += 1


def _resolve(value):
  return value() if callable(value) else value


def _install_extra_stubs():
  widgets = sys.modules["openpilot.selfdrive.ui.widgets"] = types.ModuleType(
    "openpilot.selfdrive.ui.widgets")
  widgets.__path__ = []
  ssh_key = types.ModuleType("openpilot.selfdrive.ui.widgets.ssh_key")
  ssh_key.ssh_key_item = lambda title, description="": FakeItem(_resolve(title))
  sys.modules["openpilot.selfdrive.ui.widgets.ssh_key"] = ssh_key

  # 内存 Params
  params_mod = types.ModuleType("openpilot.common.params")
  params_mod.Params = FakeParams
  sys.modules["openpilot.common.params"] = params_mod

  # list_view 工厂
  lv = types.ModuleType("openpilot.system.ui.widgets.list_view")

  def toggle_item(title, description=None, initial_state=False, callback=None, icon="", enabled=True):
    return FakeItem(_resolve(title), FakeAction(initial_state), callback, description)

  def multiple_button_item(title, description, buttons=None, selected_index=0, button_width=0,
                           callback=None, icon=""):
    item = FakeItem(_resolve(title), FakeAction(False), callback, description)
    item.buttons = buttons
    item.action_item.set_selected_button(selected_index)
    return item

  def button_item(title, button_text, description=None, callback=None, enabled=True):
    item = FakeItem(_resolve(title), FakeAction(False), callback, description)
    item.button_text = button_text
    return item

  def text_item(title, value, description=None, callback=None, enabled=True):
    item = FakeItem(_resolve(title), FakeAction(False), callback, description)
    item.value = value
    return item

  lv.toggle_item = toggle_item
  lv.multiple_button_item = multiple_button_item
  lv.button_item = button_item
  lv.text_item = text_item
  sys.modules["openpilot.system.ui.widgets.list_view"] = lv

  # Scroller / ConfirmDialog / gui_app / DialogResult
  scroller = types.ModuleType("openpilot.system.ui.widgets.scroller_tici")
  scroller.Scroller = FakeScroller
  sys.modules["openpilot.system.ui.widgets.scroller_tici"] = scroller

  state = {"overlay": None, "callback": None, "touch": None, "fps": None}

  class ConfirmDialog:
    def __init__(self, text, confirm_text, cancel_text=None, rich=False):
      self.text = text
      self.confirm_text = confirm_text
      self.cancel_text = cancel_text
      self.rich = rich

  confirm_mod = types.ModuleType("openpilot.system.ui.widgets.confirm_dialog")
  confirm_mod.ConfirmDialog = ConfirmDialog
  sys.modules["openpilot.system.ui.widgets.confirm_dialog"] = confirm_mod

  class DialogResult:
    CONFIRM = 1
    CANCEL = 2
    NO_ACTION = 0

  ui_widgets = sys.modules["openpilot.system.ui.widgets"]
  ui_widgets.DialogResult = DialogResult

  app_mod = sys.modules["openpilot.system.ui.lib.application"]
  app_mod.gui_app = types.SimpleNamespace(
    set_modal_overlay=lambda overlay, callback=None: state.update(overlay=overlay, callback=callback),
    set_show_touches=lambda v: state.update(touch=v),
    set_show_fps=lambda v: state.update(fps=v),
  )

  ui_state = sys.modules["openpilot.selfdrive.ui.ui_state"].ui_state
  ui_state.CP = None
  ui_state.is_offroad = True
  ui_state.engaged = False
  ui_state.has_longitudinal_control = False
  ui_state.add_offroad_transition_callback = lambda cb: None
  ui_state.update_params = lambda: None
  return state


def _load(modname, path):
  spec = importlib.util.spec_from_file_location(modname, path)
  mod = importlib.util.module_from_spec(spec)
  sys.modules[modname] = mod
  spec.loader.exec_module(mod)
  return mod


def run(tree: str) -> int:
  ui_root = os.path.join(tree, "openpilot", "selfdrive", "ui")
  if not os.path.isdir(ui_root):
    ui_root = os.path.join(tree, "selfdrive", "ui")
  panel = os.path.join(ui_root, "layouts", "settings", "developer.py")
  if not os.path.isfile(panel):
    print(f"FAIL 找不到文件: {panel}")
    return 1

  AS._install_stubs()
  overlay_state = _install_extra_stubs()
  _load("openpilot.selfdrive.ui.epl_visual_settings", os.path.join(ui_root, "epl_visual_settings.py"))
  _load("openpilot.selfdrive.ui.crash_logs", os.path.join(ui_root, "crash_logs.py"))
  ext_mod = _load("openpilot.selfdrive.ui.external_storage", os.path.join(ui_root, "external_storage.py"))
  mod = _load("developer_under_test", panel)
  layout = mod.DeveloperLayout()
  failures = []

  if len(layout._scroller.items) != 14:
    failures.append(f"开发页应有 14 项，实际 {len(layout._scroller.items)}")

  gated = (layout._tuning_mode, layout._steer_toggle, layout._steer_rounds, layout._steer_report)
  if any(item.visible for item in gated):
    failures.append("默认应隐藏调参/转向四行")
  if not layout._advanced_toggle.visible or not layout._crash_logs.visible:
    failures.append("显示高级控制/错误日志行应始终可见")

  layout._on_show_advanced(True)
  if layout._params.data.get("EplShowAdvancedControls") != "1":
    failures.append("EplShowAdvancedControls 未写入 1")
  if not all(item.visible for item in gated):
    failures.append("打开显示高级控制后四行应可见")

  layout._on_tuning_mode(2)
  if layout._params.data.get("EplTuningCurveMode") != "2":
    failures.append("EplTuningCurveMode 未写入 2")
  layout._on_steer_test(True)
  if layout._params.data.get("EplSteerLimitTest") != "1":
    failures.append("EplSteerLimitTest 未写入 1")
  layout._on_steer_rounds(2)
  if layout._params.data.get("EplSteerLimitRounds") != "20":
    failures.append("EplSteerLimitRounds 未写入 20")

  layout.show_event()
  if layout._tuning_mode.action_item.get_selected_button() != 2:
    failures.append("show_event 未回读 EplTuningCurveMode")
  if not layout._steer_toggle.action_item.get_state():
    failures.append("show_event 未回读 EplSteerLimitTest")
  if layout._steer_rounds.action_item.get_selected_button() != 2:
    failures.append("show_event 未回读 EplSteerLimitRounds")
  if layout._steer_report.value() != "无":
    failures.append("报告为空时应显示「无」")
  layout._params.put("EplSteerLimitReport", "转向极限测试：完成 10/10 轮")
  if "完成 10/10 轮" not in layout._steer_report.value():
    failures.append("报告未回读")

  # 错误日志：弹窗内容 rich + 唯一「关闭」按钮
  orig_dialog = mod.crash_log_dialog_html
  mod.crash_log_dialog_html = lambda: "<b>错误日志</b><br><br>无错误日志"
  layout._on_view_crash_logs()
  mod.crash_log_dialog_html = orig_dialog
  dlg = overlay_state["overlay"]
  if dlg is None or not getattr(dlg, "rich", False):
    failures.append("错误日志未弹出 rich 弹窗")
  elif dlg.cancel_text != "" or dlg.confirm_text != "关闭":
    failures.append("错误日志弹窗应只有「关闭」按钮")
  if "暂无日志" not in layout._crash_logs_desc() and "已有" not in layout._crash_logs_desc():
    failures.append("错误日志行描述异常")

  # 外部存储：默认无驱动器显示「查看」；需格式化时点击弹出 rich 确认框（不执行格式命令）
  if layout._external_storage.button_text() != "查看":
    failures.append(f"外部存储默认按钮应为「查看」，实际 {layout._external_storage.button_text()}")
  layout._external_storage.state = ext_mod.STATE_NEEDS_FORMAT
  if layout._external_storage.button_text() != "格式化":
    failures.append("外部存储需格式化时按钮应为「格式化」")
  layout._on_external_storage()
  ext_dlg = overlay_state["overlay"]
  if ext_dlg is None or not getattr(ext_dlg, "rich", False) or ext_dlg.confirm_text != "格式化":
    failures.append("外部存储格式化未弹出 rich 确认框")
  layout._external_storage.state = ext_mod.STATE_NO_DRIVE

  # 索引越界夹紧
  layout._on_tuning_mode(99)
  if layout._params.data.get("EplTuningCurveMode") != "2":
    failures.append("调参模式索引越界未夹紧")

  layout._on_show_advanced(False)
  if any(item.visible for item in gated):
    failures.append("关闭显示高级控制后四行应重新隐藏")

  layout._render(None)
  if layout._scroller.shown != 1 or layout._scroller.rendered != 1:
    failures.append("show_event/_render 未走到 Scroller")

  if failures:
    for f in failures:
      print("FAIL", f)
    return 1
  print("SMOKE-OK")
  return 0


def main() -> int:
  ap = argparse.ArgumentParser(description="开发者设置页（0.10.x 树）桩冒烟")
  ap.add_argument("--tree", default=DEFAULT_TREE, help=f"openpilot 树路径，默认 {DEFAULT_TREE}")
  args = ap.parse_args()
  return run(args.tree)


if __name__ == "__main__":
  sys.exit(main())
