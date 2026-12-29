"""辅助设置页（1.0 树）桩冒烟：构造 + 回调 + 依赖置灰。

用法：
  python tools/assist_ui_smoke.py [--tree TREE路径]

默认 tree 为 H:\\Openpilot\\official\\openpilot-1.0。
本机没有 raylib_nb/屏幕，用内存 Params 和假 widget 覆盖：
  * 新增的「巡航 Main 键开关」「统一激活模式 (UEM)」两行存在；
  * 两个参数默认关闭、写入后 _refresh 能回读；
  * MADS 总开关关闭时两行置灰，打开时可用。
"""

import argparse
import importlib.util
import os
import sys
import types

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class FakeParams:
    def __init__(self):
        self.data = {}

    def get(self, key, return_default=False):
        return self.data.get(key)

    def get_bool(self, key):
        return bool(self.data.get(key))

    def put(self, key, value):
        self.data[key] = str(value)

    def put_bool(self, key, value):
        self.data[key] = bool(value)

    def remove(self, key):
        self.data.pop(key, None)


class FakeAction:
    def __init__(self, state=False):
        self.state = state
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
    def __init__(self, action_item):
        self.action_item = action_item
        self.visible = True

    def set_visible(self, visible):
        self.visible = bool(visible)


class FakeScroller:
    def __init__(self, items, **kwargs):
        self.items = items
        self.kwargs = kwargs
        self.shown = 0
        self.rendered = 0

    def show_event(self):
        self.shown += 1

    def hide_event(self):
        pass

    def render(self, rect):
        self.rendered += 1


def _pkg(name):
    if name not in sys.modules:
        mod = types.ModuleType(name)
        mod.__path__ = []
        sys.modules[name] = mod


def _install_stubs():
    rl = types.ModuleType("raylib_nb")

    class Rectangle:
        def __init__(self, x=0, y=0, w=0, h=0):
            self.x, self.y, self.width, self.height = x, y, w, h

    class Vector2:
        def __init__(self, x=0, y=0):
            self.x, self.y = x, y

    class Color:
        def __init__(self, r=0, g=0, b=0, a=255):
            self.r, self.g, self.b, self.a = r, g, b, a

    rl.Rectangle = Rectangle
    rl.Vector2 = Vector2
    rl.Color = Color
    for name in ("draw_text_ex", "draw_triangle", "draw_circle_v", "draw_rectangle_rounded",
                 "draw_line", "draw_ring", "draw_rectangle_rec"):
        setattr(rl, name, lambda *a, **k: None)
    sys.modules["raylib_nb"] = rl
    sys.modules["pyray"] = rl

    for name in ("openpilot", "openpilot.common", "openpilot.selfdrive",
                 "openpilot.selfdrive.ui", "openpilot.selfdrive.ui.layouts",
                 "openpilot.selfdrive.ui.layouts.settings", "openpilot.system",
                 "openpilot.system.ui", "openpilot.system.ui.lib",
                 "openpilot.system.ui.widgets"):
        _pkg(name)

    params_mod = types.ModuleType("openpilot.common.params")
    params_mod.Params = FakeParams
    sys.modules["openpilot.common.params"] = params_mod

    widgets = sys.modules["openpilot.system.ui.widgets"]

    class Widget:
        def __init__(self):
            self._rect = None
            self.is_visible = True

        def set_rect(self, rect):
            self._rect = rect

        def set_parent_rect(self, parent_rect):
            if self._rect is None:
                self._rect = Rectangle(0, 0, parent_rect.width, parent_rect.height)

        def set_visible(self, visible):
            self.is_visible = bool(visible)

        def render(self, rect=None):
            self._update_state()
            return self._render(rect)

        def _update_state(self):
            pass

        def _render(self, rect):
            pass

    widgets.Widget = Widget

    button_mod = types.ModuleType("openpilot.system.ui.widgets.button")

    class ButtonStyle:
        LIST_ACTION = "list_action"

    class Button(Widget):
        def __init__(self, text="", button_style=None, text_padding=0, click_callback=None, **kwargs):
            super().__init__()
            self.text = text
            self.click_callback = click_callback
            self.enabled = True

        def render(self, rect=None):
            return None

    button_mod.Button = Button
    button_mod.ButtonStyle = ButtonStyle
    sys.modules["openpilot.system.ui.widgets.button"] = button_mod

    list_view = types.ModuleType("openpilot.system.ui.widgets.list_view")

    class ItemAction(Widget):
        def __init__(self, width=100, enabled=True):
            super().__init__()
            self._rect = Rectangle(0, 0, width, 0)
            self.enabled = enabled

        def get_width_hint(self):
            return self._rect.width

        def set_enabled(self, enabled):
            self.enabled = enabled

        def _handle_mouse_release(self, mouse_pos):
            pass

    class ListItem(Widget):
        def __init__(self, title=None, icon=None, description=None, description_visible=False,
                     callback=None, action_item=None):
            super().__init__()
            self.title = title
            self.description = description
            self.icon = icon
            self.action_item = action_item
            self.callback = callback
            self.is_visible = True

        @property
        def visible(self):
            return self.is_visible


    def make_item(state=False):
        return FakeItem(FakeAction(state))

    def toggle_item(title, description, state=False, callback=None, icon=None):
        item = make_item(state)
        item.callback = callback
        item.icon = icon
        return item

    def multiple_button_item(title, description, buttons=None, button_width=0,
                             callback=None, selected_index=0, icon=None):
        item = make_item(False)
        item.callback = callback
        item.icon = icon
        item.buttons = buttons
        item.action_item.set_selected_button(selected_index)
        return item

    def button_item(*args, **kwargs):
        item = make_item(False)
        item.callback = kwargs.get("callback")
        return item

    def text_item(*args, **kwargs):
        return make_item(False)

    list_view.ItemAction = ItemAction
    list_view.ListItem = ListItem
    list_view.toggle_item = toggle_item
    list_view.multiple_button_item = multiple_button_item
    list_view.button_item = button_item
    list_view.text_item = text_item
    sys.modules["openpilot.system.ui.widgets.list_view"] = list_view

    app = types.ModuleType("openpilot.system.ui.lib.application")
    gui_app_stub = types.SimpleNamespace(font=lambda weight: object(),
                                         modal_overlay=None, modal_callback=None)
    gui_app_stub.set_modal_overlay = lambda overlay, callback=None: (
      setattr(gui_app_stub, "modal_overlay", overlay),
      setattr(gui_app_stub, "modal_callback", callback))
    app.gui_app = gui_app_stub
    app.FontWeight = types.SimpleNamespace(THIN=0, LIGHT=1, NORMAL=2, MEDIUM=3, BOLD=4)
    sys.modules["openpilot.system.ui.lib.application"] = app

    tm = types.ModuleType("openpilot.system.ui.lib.text_measure")
    tm.measure_text_cached = lambda font, text, size: Vector2(len(str(text)) * size * 0.5, size)
    sys.modules["openpilot.system.ui.lib.text_measure"] = tm

    scroller = types.ModuleType("openpilot.system.ui.widgets.scroller_tici")
    scroller.Scroller = FakeScroller
    sys.modules["openpilot.system.ui.widgets.scroller_tici"] = scroller

    ml = types.ModuleType("openpilot.system.ui.lib.multilang")
    ml.tr = lambda s: s
    ml.tr_noop = lambda s: s
    sys.modules["openpilot.system.ui.lib.multilang"] = ml

    ui_state_mod = types.ModuleType("openpilot.selfdrive.ui.ui_state")
    ui_state_mod.ui_state = types.SimpleNamespace(update_params=lambda: None)
    sys.modules["openpilot.selfdrive.ui.ui_state"] = ui_state_mod

    # 自定义参数子页桩：辅助页点击「自定义参数」时只验证打开动作，
    # 真实子页由 tools/torque_tuning_ui_smoke.py 覆盖。
    tt_mod = types.ModuleType("openpilot.selfdrive.ui.layouts.settings.torque_tuning")
    tt_mod.TorqueTuningOverlay = lambda: "torque_tuning_overlay"
    sys.modules["openpilot.selfdrive.ui.layouts.settings.torque_tuning"] = tt_mod


def _load(path):
    spec = importlib.util.spec_from_file_location("assist_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(tree: str) -> int:
    panel_path = os.path.join(tree, "openpilot", "selfdrive", "ui", "layouts", "settings", "assist.py")
    if not os.path.isfile(panel_path):
        panel_path = os.path.join(tree, "selfdrive", "ui", "layouts", "settings", "assist.py")
    if not os.path.isfile(panel_path):
        print(f"FAIL 找不到文件: {panel_path}")
        return 1

    _install_stubs()
    mod = _load(panel_path)
    layout = mod.AssistLayout()
    failures = []

    if len(layout._scroller.items) != 32:
        failures.append(f"辅助页应有 32 项，实际 {len(layout._scroller.items)}")
    if layout._mads_main.action_item.get_state():
        failures.append("MadsMainCruiseAllowed 默认应为关")
    if layout._mads_uem.action_item.get_state():
        failures.append("MadsUnifiedEngagementMode 默认应为关")
    if layout._mads_main.action_item.enabled:
        failures.append("MADS 总开关关闭时 Main 行应置灰")
    if layout._mads_uem.action_item.enabled:
        failures.append("MADS 总开关关闭时 UEM 行应置灰")

    layout._on_mads(True)
    if not layout._mads_main.action_item.enabled or not layout._mads_uem.action_item.enabled:
        failures.append("打开 MADS 后 Main/UEM 行应可用")
    layout._on_mads_main(True)
    layout._on_mads_uem(True)
    params = layout._params
    if params.data.get("MadsMainCruiseAllowed") is not True:
        failures.append("MadsMainCruiseAllowed 未写入 True")
    if params.data.get("MadsUnifiedEngagementMode") is not True:
        failures.append("MadsUnifiedEngagementMode 未写入 True")
    if not layout._mads_main.action_item.get_state():
        failures.append("_refresh 未回读 MadsMainCruiseAllowed")
    if not layout._mads_uem.action_item.get_state():
        failures.append("_refresh 未回读 MadsUnifiedEngagementMode")

    layout._on_mads(False)
    if layout._mads_main.action_item.enabled or layout._mads_uem.action_item.enabled:
        failures.append("再次关闭 MADS 后 Main/UEM 行应重新置灰")

    layout._on_start_accel(2)
    layout._on_stop_accel(1)
    if str(layout._params.data.get("EplStartAccelMode")) != "2":
        failures.append("EplStartAccelMode 未写入 2")
    if str(layout._params.data.get("EplStopAccelMode")) != "1":
        failures.append("EplStopAccelMode 未写入 1")
    if layout._start_accel.action_item.get_selected_button() != 2:
        failures.append("_refresh 未回读 EplStartAccelMode")
    if layout._stop_accel.action_item.get_selected_button() != 1:
        failures.append("_refresh 未回读 EplStopAccelMode")

    layout._on_curve_center(2)
    layout._on_curve_speed(3)
    if str(layout._params.data.get("EplCurveCenteringMode")) != "2":
        failures.append("EplCurveCenteringMode 未写入 2")
    if str(layout._params.data.get("EplCurveSpeedFactor")) != "100":
        failures.append("EplCurveSpeedFactor 未写入 100")
    if layout._curve_center.action_item.get_selected_button() != 2:
        failures.append("_refresh 未回读 EplCurveCenteringMode")
    if layout._curve_speed.action_item.get_selected_button() != 3:
        failures.append("_refresh 未回读 EplCurveSpeedFactor")

    if layout._dec.action_item.get_state():
        failures.append("EplDynamicExperimentalControl 默认应为关")
    layout._on_dec(True)
    if layout._params.data.get("EplDynamicExperimentalControl") is not True:
        failures.append("EplDynamicExperimentalControl 未写入 True")
    if not layout._dec.action_item.get_state():
        failures.append("_refresh 未回读 EplDynamicExperimentalControl")

    if layout._enforce_torque.action_item.get_state():
        failures.append("EnforceTorqueControl 默认应为关")
    layout._on_enforce_torque(True)
    if layout._params.data.get("EnforceTorqueControl") is not True:
        failures.append("EnforceTorqueControl 未写入 True")
    if not layout._enforce_torque.action_item.get_state():
        failures.append("_refresh 未回读 EnforceTorqueControl")
    layout._on_enforce_torque(False)
    if layout._params.data.get("EnforceTorqueControl") is not False:
        failures.append("EnforceTorqueControl 未写入 False")

    if layout._torque_custom.callback is None:
        failures.append("自定义参数按钮未绑定回调")
    else:
        layout._torque_custom.callback()
        gui_app = sys.modules["openpilot.system.ui.lib.application"].gui_app
        if gui_app.modal_overlay != "torque_tuning_overlay":
            failures.append("自定义参数按钮未打开子页覆盖层")

    layout.show_event()
    layout._render(None)
    if layout._scroller.shown != 1 or layout._scroller.rendered != 1:
        failures.append("show_event/_render 未走到 Scroller")

    if failures:
        for f in failures:
            print(f"FAIL {f}")
        return 1
    print("SMOKE-OK")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="辅助设置页（1.0 树）桩冒烟")
    ap.add_argument("--tree", default=DEFAULT_TREE, help=f"openpilot 树路径，默认 {DEFAULT_TREE}")
    args = ap.parse_args()
    return run(args.tree)


if __name__ == "__main__":
    sys.exit(main())
