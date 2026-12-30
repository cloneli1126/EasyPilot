"""设备设置页（0.10.x 树）桩冒烟：强制下线/上线按钮、确认框、已 engaged 拦截与状态回读。

用法：
  python tools/device_ui_smoke.py [--tree TREE路径]
"""

import argparse
import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _module(name):
  parts = name.split(".")
  for i in range(1, len(parts) + 1):
    full = ".".join(parts[:i])
    if full not in sys.modules:
      mod = types.ModuleType(full)
      mod.__path__ = []
      sys.modules[full] = mod
      if i > 1:
        setattr(sys.modules[".".join(parts[:i - 1])], parts[i - 1], mod)
  return sys.modules[name]


class FakeParams:
  def __init__(self):
    self.data = {}

  def get(self, key, return_default=False):
    return self.data.get(key)

  def get_bool(self, key):
    return str(self.data.get(key, "0")).strip().lower() in ("1", "true", "yes", "on")

  def put(self, key, value):
    self.data[key] = str(value)

  def put_bool(self, key, value):
    self.data[key] = "1" if value else "0"

  def put_bool_nonblocking(self, key, value):
    self.put_bool(key, value)

  def remove(self, key):
    self.data.pop(key, None)


class FakeButton:
  def __init__(self, text=""):
    self.text = text
    self.visible = True
    self.enabled = True

  def set_visible(self, visible):
    self.visible = bool(visible)

  def set_enabled(self, enabled):
    self.enabled = bool(enabled)


class FakeAction:
  def __init__(self):
    self.left_button = FakeButton("Reboot")
    self.right_button = FakeButton("Power Off")
    self.enabled = True


class FakeItem:
  def __init__(self, title="", button_text=None, callback=None, description=None):
    self.title = title
    self._button_text = button_text if button_text is not None else ""
    self.callback = callback
    self._description = description if description is not None else ""
    self.action_item = FakeAction()
    self.visible = True

  def button_text(self):
    v = self._button_text
    return v() if callable(v) else v

  def description(self):
    v = self._description
    return v() if callable(v) else v

  def set_visible(self, visible):
    self.visible = bool(visible)

  def set_description(self, desc):
    self._description = desc

  def set_description_opened_callback(self, cb):
    self.description_opened_callback = cb


class FakeScroller:
  def __init__(self, items, **kwargs):
    self.items = items
    self.shown = 0
    self.rendered = 0

  def show_event(self):
    self.shown += 1

  def render(self, rect):
    self.rendered += 1


class FakeDialog:
  def __init__(self, text, confirm_text, cancel_text=None):
    self.text = text
    self.confirm_text = confirm_text
    self.cancel_text = cancel_text


class FakeAlert:
  def __init__(self, text):
    self.text = text


def _install_stubs():
  state = {"overlay": None, "callback": None}

  # cereal
  cereal = _module("cereal")
  cereal.messaging = _module("cereal.messaging")
  cereal.log = _module("cereal.log")

  # 基础依赖
  basedir = _module("openpilot.common.basedir")
  basedir.BASEDIR = DEFAULT_TREE
  swaglog = _module("openpilot.common.swaglog")
  swaglog.cloudlog = types.SimpleNamespace(exception=lambda *a, **k: None)
  params_mod = _module("openpilot.common.params")
  params_mod.Params = FakeParams

  # 多语言
  ml = _module("openpilot.system.ui.lib.multilang")
  ml.tr = lambda s: s
  ml.tr_noop = lambda s: s
  ml.multilang = types.SimpleNamespace(languages=["English"], codes=["en"], language="en")

  # application
  app_mod = _module("openpilot.system.ui.lib.application")
  app_mod.FontWeight = types.SimpleNamespace(THIN=0, LIGHT=1, NORMAL=2, MEDIUM=3, BOLD=4)

  def set_modal_overlay(dlg, callback=None):
    state["overlay"] = dlg
    state["callback"] = callback

  app_mod.gui_app = types.SimpleNamespace(set_modal_overlay=set_modal_overlay)

  # ui_state
  ui_state_mod = _module("openpilot.selfdrive.ui.ui_state")

  class UiState:
    engaged = False
    prime_state = types.SimpleNamespace(is_paired=lambda: True)

    def __init__(self):
      self.offroad_callbacks = []
      self.started = False

    def add_offroad_transition_callback(self, cb):
      self.offroad_callbacks.append(cb)

    def is_offroad(self):
      return not self.started

  ui_state_mod.ui_state = UiState()

  # 外部组件占位
  dcd = _module("openpilot.selfdrive.ui.onroad.driver_camera_dialog")
  dcd.DriverCameraDialog = type("DriverCameraDialog", (), {})
  onboarding = _module("openpilot.selfdrive.ui.layouts.onboarding")
  onboarding.TrainingGuide = type("TrainingGuide", (), {})
  pairing = _module("openpilot.selfdrive.ui.widgets.pairing_dialog")
  pairing.PairingDialog = type("PairingDialog", (), {})
  hw = _module("openpilot.system.hardware")
  hw.TICI = True

  widgets = _module("openpilot.system.ui.widgets")

  class Widget:
    def __init__(self):
      pass

  class DialogResult:
    CONFIRM = 1
    CANCEL = 2
    NO_ACTION = 0

  widgets.Widget = Widget
  widgets.DialogResult = DialogResult

  confirm = _module("openpilot.system.ui.widgets.confirm_dialog")
  confirm.ConfirmDialog = FakeDialog
  confirm.alert_dialog = FakeAlert

  html_render = _module("openpilot.system.ui.widgets.html_render")
  html_render.HtmlModal = type("HtmlModal", (), {})
  option_dialog = _module("openpilot.system.ui.widgets.option_dialog")
  option_dialog.MultiOptionDialog = type("MultiOptionDialog", (), {})

  class FakeKeyboard:
    def __init__(self, max_text_size=255, min_text_size=0, password_mode=False, show_password_toggle=False):
      self.max_text_size = max_text_size
      self.min_text_size = min_text_size
      self.text = ""
      self.title = ""
      self.sub_title = ""
      self.reset_count = 0

    def reset(self, min_text_size=None):
      self.text = ""
      self.reset_count += 1

    def set_title(self, title, sub_title=""):
      self.title = title
      self.sub_title = sub_title

  kb = _module("openpilot.system.ui.widgets.keyboard")
  kb.Keyboard = FakeKeyboard

  # 运行树里的 dongle_restore 纯逻辑模块（真实加载，供 device.py import）
  dr_path = os.path.join(DEFAULT_TREE, "selfdrive", "ui", "layouts", "settings", "dongle_restore.py")
  dr_spec = importlib.util.spec_from_file_location("openpilot.selfdrive.ui.layouts.settings.dongle_restore", dr_path)
  dr_mod = importlib.util.module_from_spec(dr_spec)
  sys.modules[dr_spec.name] = dr_mod
  dr_spec.loader.exec_module(dr_mod)

  lv = _module("openpilot.system.ui.widgets.list_view")

  def button_item(title, button_text, description=None, callback=None, enabled=True):
    item = FakeItem(title, button_text, callback, description)
    item.enabled = enabled
    return item

  def text_item(title, value, description=None, callback=None, enabled=True):
    item = FakeItem(title, "", callback, description)
    item.value = value
    return item

  def dual_button_item(left_text, right_text, left_callback=None, right_callback=None, description=None, enabled=True):
    item = FakeItem("", "", None, description)
    item.action_item.left_button = FakeButton(left_text() if callable(left_text) else left_text)
    item.action_item.right_button = FakeButton(right_text() if callable(right_text) else right_text)
    return item

  lv.button_item = button_item
  lv.text_item = text_item
  lv.dual_button_item = dual_button_item

  scroller = _module("openpilot.system.ui.widgets.scroller_tici")
  scroller.Scroller = FakeScroller

  return state


def _load(path, name):
  spec = importlib.util.spec_from_file_location(name, path)
  mod = importlib.util.module_from_spec(spec)
  sys.modules[name] = mod
  spec.loader.exec_module(mod)
  return mod


def run(tree: str) -> int:
  ui_root = os.path.join(tree, "openpilot", "selfdrive", "ui")
  if not os.path.isdir(ui_root):
    ui_root = os.path.join(tree, "selfdrive", "ui")
  panel = os.path.join(ui_root, "layouts", "settings", "device.py")
  if not os.path.isfile(panel):
    print(f"FAIL 找不到文件: {panel}")
    return 1

  # basedir 指向树根
  global DEFAULT_TREE
  DEFAULT_TREE = tree
  state = _install_stubs()
  mod = _load(panel, "device_under_test")
  layout = mod.DeviceLayout()
  failures = []
  params = layout._params
  ui_state = sys.modules["openpilot.selfdrive.ui.ui_state"].ui_state

  if len(layout._scroller.items) != 11:
    failures.append(f"设备页应有 11 项（官方 9 + 强制下线/上线 + 恢复 Dongle ID），实际 {len(layout._scroller.items)}")
  if layout._force_offroad_btn.button_text() != "强制下线":
    failures.append("默认按钮应为「强制下线」")
  if "随点火自动上下线" not in layout._force_offroad_btn.description():
    failures.append("默认描述未显示自动上下线状态")

  # 已 engaged：禁止进入强制下线，且不弹确认框、不写参数
  ui_state.engaged = True
  layout._force_offroad_prompt()
  if not isinstance(state["overlay"], FakeAlert):
    failures.append("engaged 时应弹出 alert 而不是确认框")
  if params.get_bool("OffroadMode"):
    failures.append("engaged 时不应写入 OffroadMode")
  ui_state.engaged = False

  # 开启：确认框 -> 写 1 -> 按钮/描述切换为强制上线
  layout._force_offroad_prompt()
  dlg = state["overlay"]
  if not isinstance(dlg, FakeDialog) or dlg.confirm_text != "强制下线":
    failures.append("开启强制下线应弹出确认框（确认按钮：强制下线）")
  state["callback"](mod.DialogResult.CANCEL)
  if params.get_bool("OffroadMode"):
    failures.append("取消确认不应写入 OffroadMode")
  layout._force_offroad_prompt()
  state["callback"](mod.DialogResult.CONFIRM)
  if not params.get_bool("OffroadMode"):
    failures.append("确认后未写入 OffroadMode=1")
  if layout._force_offroad_btn.button_text() != "强制上线":
    failures.append("开启后按钮应变为「强制上线」")
  if "已强制下线" not in layout._force_offroad_btn.description():
    failures.append("开启后描述未显示已强制下线")

  # 确认弹窗期间变为 engaged：再次拦截，参数保持开启状态（不误切）
  params.put_bool("OffroadMode", False)
  layout._offroad_transition()
  layout._force_offroad_prompt()
  ui_state.engaged = True
  state["callback"](mod.DialogResult.CONFIRM)
  if params.get_bool("OffroadMode") or not isinstance(state["overlay"], FakeAlert):
    failures.append("确认期间 engaged 时未能拦截强制下线")
  ui_state.engaged = False

  # 退出：确认后写 0，按钮恢复强制下线
  params.put_bool("OffroadMode", True)
  layout._offroad_transition()
  if layout._force_offroad_btn.button_text() != "强制上线":
    failures.append("_offroad_transition 未回读 OffroadMode=1")
  layout._force_offroad_prompt()
  dlg = state["overlay"]
  if not isinstance(dlg, FakeDialog) or dlg.confirm_text != "强制上线":
    failures.append("退出强制下线应弹出确认框（确认按钮：强制上线）")
  state["callback"](mod.DialogResult.CONFIRM)
  if params.get_bool("OffroadMode") or layout._force_offroad_btn.button_text() != "强制下线":
    failures.append("确认强制上线后未清除 OffroadMode 或按钮未恢复")

  # show_event 回读
  params.put_bool("OffroadMode", True)
  layout.show_event()
  if layout._force_offroad_btn.button_text() != "强制上线":
    failures.append("show_event 未回读 OffroadMode")
  if not layout._power_off_btn.action_item.right_button.visible:
    failures.append("offroad 时关机按钮应可见")

  layout._render(None)
  if layout._scroller.shown != 1 or layout._scroller.rendered != 1:
    failures.append("show_event/_render 未走到 Scroller")

  # DongleId 恢复：非法输入拦截、正常输入确认后写入、需重启提示
  params.put("DongleId", "old1234567890abcd")
  params.put("EplLogUploadToken", "old-log-token")
  params.put("EplNnlcToken", "old-nnlc-token")
  layout._restore_dongle_prompt()
  kb = state["overlay"]
  if not hasattr(kb, "set_title") or "旧设备" not in kb.sub_title:
    failures.append("恢复 Dongle ID 应弹出键盘并带说明")
  kb.text = "bad id"
  state["callback"](mod.DialogResult.CONFIRM)
  if params.get("DongleId") != "old1234567890abcd" or not isinstance(state["overlay"], FakeAlert):
    failures.append("非法 Dongle ID 不应写入，且应弹出错误提示")

  layout._restore_dongle_prompt()
  kb = state["overlay"]
  kb.text = " cb38263377b873ee "
  state["callback"](mod.DialogResult.CONFIRM)
  dlg = state["overlay"]
  if not isinstance(dlg, FakeDialog) or "cb38263377b873ee" not in dlg.text:
    failures.append("合法 Dongle ID 应弹出确认框并展示新旧值")
  state["callback"](mod.DialogResult.CANCEL)
  if params.get("DongleId") != "old1234567890abcd":
    failures.append("取消确认不应修改 DongleId")
  layout._restore_dongle_prompt()
  kb = state["overlay"]
  kb.text = "cb38263377b873ee"
  state["callback"](mod.DialogResult.CONFIRM)
  state["callback"](mod.DialogResult.CONFIRM)
  if params.get("DongleId") != "cb38263377b873ee":
    failures.append("确认后未写入新 DongleId")
  if params.get("EplLogUploadToken") is not None or params.get("EplNnlcToken") is not None:
    failures.append("修改 DongleId 后应清掉绑定旧 ID 的日志/NNLC token")
  if not isinstance(state["overlay"], FakeAlert) or "重启" not in state["overlay"].text:
    failures.append("保存后应提示重启设备生效")

  layout._restore_dongle_prompt()
  kb = state["overlay"]
  kb.text = "cb38263377b873ee"
  state["callback"](mod.DialogResult.CONFIRM)
  if not isinstance(state["overlay"], FakeAlert):
    failures.append("DongleId 未变化时应提示无需修改")

  # engaged / onroad 时禁止恢复
  ui_state.engaged = True
  layout._restore_dongle_prompt()
  if not isinstance(state["overlay"], FakeAlert):
    failures.append("engaged 时应禁止恢复 Dongle ID")
  ui_state.engaged = False
  ui_state.started = True
  layout._restore_dongle_prompt()
  if not isinstance(state["overlay"], FakeAlert):
    failures.append("onroad 时应禁止恢复 Dongle ID")
  ui_state.started = False

  if failures:
    for f in failures:
      print("FAIL " + f)
    return 1
  print("ok   device_ui_smoke 11 items + force offline/online confirm + DongleId restore + guards")
  return 0


def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--tree", default=DEFAULT_TREE)
  args = ap.parse_args()
  return run(args.tree)


if __name__ == "__main__":
  sys.exit(main())
