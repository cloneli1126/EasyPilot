"""视觉设置面板（1.0 树 layouts/settings/visuals.py）桩渲染冒烟。

本机没有 raylib，用桩加载树里的 visuals.py 与 epl_visual_settings.py，
验证：构造、默认全关、各组回调写 Params、索引夹紧、高清视频触发重启参数、
Scroller 分组数与项数、从 Params 回读状态。

用法：
  python tools/visuals_ui_smoke.py [--tree TREE路径]
"""

import argparse
import importlib.util
import os
import sys
import types

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

STATE_KEYS = (
    "EplShowTurnSignals", "EplHideSpeed", "EplShowTrueSpeed", "EplLeadDataMode",
    "EplDevUiPos", "EplBlindspotWarning", "EplRainbowMode", "EplStandstillTimer",
    "EplLeadStartAlert", "EplDisableNoGpsAlert", "EplHighQualityVideo",
)


class FakeParams:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def get_bool(self, key):
        return bool(self.data.get(key))

    def put(self, key, value):
        self.data[key] = value

    def put_bool(self, key, value):
        self.data[key] = bool(value)


class FakeAction:
    def __init__(self, state=False):
        self.state = state
        self.selected = 0

    def set_state(self, state):
        self.state = bool(state)

    def get_state(self):
        return self.state

    def set_selected_button(self, index):
        self.selected = int(index)

    def get_selected_button(self):
        return self.selected


class FakeItem:
    def __init__(self, action_item):
        self.action_item = action_item


class FakeScroller:
    def __init__(self, items, **kwargs):
        self.items = items
        self.kwargs = kwargs
        self.shown = 0
        self.hidden = 0
        self.rendered = 0
        state = {"shown": 0, "hidden": 0, "rendered": 0}
        self._state = state

    def show_event(self):
        self.shown += 1

    def hide_event(self):
        self.hidden += 1

    def render(self, rect):
        self.rendered += 1


def _pkg(name):
    if name not in sys.modules:
        mod = types.ModuleType(name)
        mod.__path__ = []
        sys.modules[name] = mod
    return sys.modules[name]


def _install_stubs():
    rl = types.ModuleType("raylib_nb")
    rl.Rectangle = type("Rectangle", (), {})
    sys.modules["raylib_nb"] = rl
    sys.modules["pyray"] = rl  # 0.10.x 树导入 pyray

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

        def render(self, rect=None):
            self._update_state()
            return self._render(rect)

        def _update_state(self):
            pass

        def _render(self, rect):
            pass

    widgets.Widget = Widget

    list_view = types.ModuleType("openpilot.system.ui.widgets.list_view")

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
        return make_item(False)

    def text_item(*args, **kwargs):
        return make_item(False)

    list_view.toggle_item = toggle_item
    list_view.multiple_button_item = multiple_button_item
    list_view.button_item = button_item
    list_view.text_item = text_item
    sys.modules["openpilot.system.ui.widgets.list_view"] = list_view

    scroller = types.ModuleType("openpilot.system.ui.widgets.scroller_tici")
    scroller.Scroller = FakeScroller
    sys.modules["openpilot.system.ui.widgets.scroller_tici"] = scroller

    ml = types.ModuleType("openpilot.system.ui.lib.multilang")
    ml.tr = lambda s: s
    ml.tr_noop = lambda s: s
    sys.modules["openpilot.system.ui.lib.multilang"] = ml

    ui_state_mod = types.ModuleType("openpilot.selfdrive.ui.ui_state")
    calls = []

    def update_params():
        calls.append("update_params")

    ui_state_mod.ui_state = types.SimpleNamespace(update_params=update_params, _calls=calls)
    sys.modules["openpilot.selfdrive.ui.ui_state"] = ui_state_mod
    return ui_state_mod


def _load(modname, path):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


def run(tree: str) -> int:
    ui_dir = os.path.join(tree, "openpilot", "selfdrive", "ui")
    if not os.path.isdir(ui_dir):
        ui_dir = os.path.join(tree, "selfdrive", "ui")  # 0.10.x 扁平布局
    settings_dir = os.path.join(ui_dir, "layouts", "settings")
    vs_path = os.path.join(ui_dir, "epl_visual_settings.py")
    panel_path = os.path.join(settings_dir, "visuals.py")
    for p in (vs_path, panel_path):
        if not os.path.isfile(p):
            print(f"FAIL 找不到文件: {p}")
            return 1

    ui_state_mod = _install_stubs()
    vs = _load("openpilot.selfdrive.ui.epl_visual_settings", vs_path)
    mod = _load("openpilot.selfdrive.ui.layouts.settings.visuals", panel_path)

    failures = []
    layout = mod.VisualsLayout()
    params = layout._params

    # 1. 构造 / 默认全关 / 分组与项数
    if layout._turn_signals.action_item.get_state():
        failures.append("默认状态应为全关")
    if len(layout._scroller.items) != 14:
        failures.append(f"面板应有 14 项，实际 {len(layout._scroller.items)}")
    if len(layout._scroller.kwargs.get("group_breaks") or []) != 3:
        failures.append("应分四组（三处 group_breaks）")
    if len(layout._lead_data.buttons) != len(vs.LEAD_DATA_LABELS):
        failures.append("追踪车辆数据分段按钮数不对")
    if len(layout._dev_ui.buttons) != len(vs.DEV_UI_LABELS):
        failures.append("开发人员 UI 分段按钮数不对")

    # 2. 回调写 Params（布尔）
    layout._turn_signals.callback(True)
    layout._hide_speed.callback(True)
    layout._true_speed.callback(True)
    layout._blindspot.callback(True)
    layout._rainbow.callback(True)
    layout._standstill.callback(True)
    layout._lead_start.callback(True)
    layout._gps_alert.callback(True)
    layout._limit_cruise.callback(True)
    for key in ("EplShowTurnSignals", "EplHideSpeed", "EplShowTrueSpeed",
                "EplBlindspotWarning", "EplRainbowMode", "EplStandstillTimer",
                "EplLeadStartAlert", "EplDisableNoGpsAlert", "EplSpeedLimitCruise"):
        if params.data.get(key) is not True:
            failures.append(f"{key} 未写入 True: {params.data.get(key)!r}")

    # 3. 分段控件回调 + 越界夹紧
    layout._lead_data.callback(3)
    if params.data.get("EplLeadDataMode") != 3:
        failures.append(f"EplLeadDataMode={params.data.get('EplLeadDataMode')!r}")
    layout._lead_data.callback(99)
    if params.data.get("EplLeadDataMode") != vs.LEAD_DATA_MAX:
        failures.append(f"EplLeadDataMode 越界未夹紧: {params.data.get('EplLeadDataMode')!r}")
    layout._dev_ui.callback(2)
    if params.data.get("EplDevUiPos") != 2:
        failures.append(f"EplDevUiPos={params.data.get('EplDevUiPos')!r}")
    layout._dev_ui.callback(-5)
    if params.data.get("EplDevUiPos") != 0:
        failures.append(f"EplDevUiPos 负数未夹紧: {params.data.get('EplDevUiPos')!r}")

    # 4. 高清视频：写开关并请求切一次 Onroad 使 loggerd 重读
    layout._hq_video.callback(True)
    if params.data.get("EplHighQualityVideo") is not True:
        failures.append("EplHighQualityVideo 未写入")
    if params.data.get("OnroadCycleRequested") is not True:
        failures.append("录制高清视频未触发 OnroadCycleRequested")

    # 5. _refresh 回读：状态与选中项同步
    layout._refresh()
    if layout._turn_signals.action_item.get_state() is not True:
        failures.append("_refresh 未回读 EplShowTurnSignals")
    if layout._lead_data.action_item.get_selected_button() != vs.LEAD_DATA_MAX:
        failures.append("_refresh 未回读 EplLeadDataMode")
    if layout._dev_ui.action_item.get_selected_button() != 0:
        failures.append("_refresh 未回读 EplDevUiPos")

    # 6. show_event 刷新参数 + 转发 Scroller；render 转发
    layout.show_event()
    if "update_params" not in ui_state_mod.ui_state._calls:
        failures.append("show_event 未调用 ui_state.update_params")
    if layout._scroller.shown != 1:
        failures.append("show_event 未转发给 Scroller")
    layout.render(None)
    if layout._scroller.rendered != 1:
        failures.append("render 未转发给 Scroller")
    layout.hide_event()
    if layout._scroller.hidden != 1:
        failures.append("hide_event 未转发给 Scroller")

    if failures:
        print("FAIL")
        for f in failures:
            print("  -", f)
        return 1
    print("PASS")
    print("  VisualsLayout 构造 / 默认全关 / 回调写参数 / 夹紧 / 回读 / 分组 / 渲染 全部通过")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tree", default=DEFAULT_TREE, help=f"openpilot 1.0 树路径（默认 {DEFAULT_TREE}）")
    args = parser.parse_args()
    return run(args.tree)


if __name__ == "__main__":
    sys.exit(main())
