#!/usr/bin/env python3
"""用桩把 0.10.3 设置页「软件」在线更新面板构造 + 交互 + 渲染走一遍。

真实加载部署树里的 `selfdrive/ui/layouts/settings/software.py`，用内存假 Params、
假 Scroller / list_view / ConfirmDialog 验证：
  - 状态 JSON 解析与当前/最新/更新内容/更新源文案
  - 检查更新、安装（确认框确认/取消）、回滚的请求序号递增
  - 行车中（onroad）禁用并弹提示、不写请求序号
  - 按钮文案/可见性/错误状态

用法： python tools/software_ui_smoke.py [--tree TREE路径]
"""

import argparse
import importlib.util
import json
import os
import sys
import types

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class Rect:
    def __init__(self, x=0, y=0, w=0, h=0):
        self.x, self.y, self.width, self.height = float(x), float(y), float(w), float(h)


class Vec2:
    def __init__(self, x=0, y=0):
        self.x, self.y = float(x), float(y)


def _pkg(name):
    mod = types.ModuleType(name)
    mod.__path__ = []
    sys.modules[name] = mod
    return mod


class FakeParams:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.puts = []

    def get(self, key, *a, **k):
        if key not in self.data:
            return None
        v = self.data[key]
        if isinstance(v, (bytes, bytearray)):
            return bytes(v)
        if isinstance(v, bool):
            return b"1" if v else b"0"
        return str(v).encode("utf-8")

    def put(self, key, value, *a, **k):
        self.data[key] = value
        self.puts.append((key, value))

    def get_bool(self, key, *a, **k):
        return str(self.data.get(key, "")).strip().lower() in ("1", "true", "yes")

    def put_bool(self, key, value, *a, **k):
        self.put(key, 1 if value else 0)


class FakeAction:
    def __init__(self, text=None, enabled=True):
        self._text = text
        self._enabled = enabled

    @property
    def text(self):
        return self._text() if callable(self._text) else (self._text or "")

    @property
    def enabled(self):
        return self._enabled() if callable(self._enabled) else bool(self._enabled)

    def set_enabled(self, enabled):
        self._enabled = enabled


class FakeListItem:
    def __init__(self, title=None, description=None, action_item=None, callback=None, enabled=True):
        self._title = title
        self._description = description
        self.action_item = action_item or FakeAction()
        self.callback = callback
        self._enabled = enabled
        self._visible = True
        self._rect = Rect(0, 0, 800, 180)

    @property
    def title(self):
        return self._title() if callable(self._title) else (self._title or "")

    @property
    def description(self):
        return self._description() if callable(self._description) else (self._description or "")

    @property
    def rect(self):
        return self._rect

    @property
    def is_visible(self):
        return self._visible

    def set_visible(self, visible):
        self._visible = visible

    def set_rect(self, rect):
        self._rect = rect

    def render(self, rect=None):
        return None


class FakeScroller:
    def __init__(self, items, **kwargs):
        self.items = list(items)
        self.kwargs = kwargs
        self.shown = 0
        self.hidden = 0
        self.rendered = 0

    def show_event(self):
        self.shown += 1

    def hide_event(self):
        self.hidden += 1

    def render(self, rect=None):
        self.rendered += 1


class FakeGuiApp:
    def __init__(self):
        self.modal = None
        self.callback = None

    def set_modal_overlay(self, dialog, callback=None):
        self.modal = dialog
        self.callback = callback


def _install_stubs():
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
            self._rect = Rect(0, 0, 800, 600)
            self._visible = True

        @property
        def rect(self):
            return self._rect

        def set_rect(self, rect):
            self._rect = rect

        @property
        def is_visible(self):
            return self._visible

        def set_visible(self, visible):
            self._visible = visible

        def render(self, rect=None):
            self._update_state()
            return self._render(rect if rect is not None else self._rect)

        def _update_state(self):
            pass

        def _render(self, rect):
            pass

    class DialogResult:
        CONFIRM = 1
        CANCEL = 0

    widgets.Widget = Widget
    widgets.DialogResult = DialogResult

    app = types.ModuleType("openpilot.system.ui.lib.application")
    app.gui_app = FakeGuiApp()
    sys.modules["openpilot.system.ui.lib.application"] = app

    confirm = types.ModuleType("openpilot.system.ui.widgets.confirm_dialog")

    class ConfirmDialog:
        def __init__(self, text, confirm_text=""):
            self.text = text
            self.confirm_text = confirm_text

    def alert_dialog(text):
        return {"alert": text}

    confirm.ConfirmDialog = ConfirmDialog
    confirm.alert_dialog = alert_dialog
    sys.modules["openpilot.system.ui.widgets.confirm_dialog"] = confirm

    list_view = types.ModuleType("openpilot.system.ui.widgets.list_view")

    class ListItem(FakeListItem):
        def __init__(self, title=None, icon=None, description=None, description_visible=False,
                     callback=None, action_item=None):
            super().__init__(title=title, description=description, action_item=action_item, callback=callback)
            self.icon = icon

    def button_item(title, button_text, description=None, callback=None, enabled=True):
        return FakeListItem(title=title, description=description,
                            action_item=FakeAction(button_text, enabled),
                            callback=callback, enabled=enabled)

    def text_item(title, value, description=None, callback=None, enabled=True):
        return FakeListItem(title=title, description=description,
                            action_item=FakeAction(value, enabled),
                            callback=callback, enabled=enabled)

    list_view.ListItem = ListItem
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

    class UIState:
        def __init__(self):
            self.offroad = True
            self.onroad = False
            self.engaged = False

        def is_offroad(self):
            return self.offroad

        def is_onroad(self):
            return self.onroad

        def update_params(self):
            pass

    ui_state_mod = types.ModuleType("openpilot.selfdrive.ui.ui_state")
    ui_state_mod.ui_state = UIState()
    sys.modules["openpilot.selfdrive.ui.ui_state"] = ui_state_mod
    return app.gui_app, widgets.DialogResult, ui_state_mod.ui_state


def _load(modname, path):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(tree):
    app, DialogResult, ui_state = _install_stubs()
    path = os.path.join(tree, "selfdrive", "ui", "layouts", "settings", "software.py")
    mod = _load("epl_software_ui", path)
    params = FakeParams()
    mod.Params = lambda: params  # 面板 __init__ 自己创建 Params
    layout = mod.SoftwareLayout()
    assert layout._scroller is not None
    assert len(layout._scroller.items) == 9

    # 1) 未检查状态：显示未记录/未检查，安装禁用
    layout.show_event()
    assert layout._installed_text() == "未记录"
    assert layout._latest_text() == "未检查"
    assert layout._can_check()
    assert not layout._can_install()
    assert not layout._can_rollback()
    layout.render(Rect(0, 0, 800, 600))
    assert layout._scroller.shown == 1 and layout._scroller.rendered == 1

    # 2) 检查更新请求
    layout._check_btn.callback()
    assert params.data["EplUpdateRefresh"] == 1
    assert layout._pending_active()
    assert "检查" in layout._status_text()

    # 3) 守护进程写入 available 状态：显示、安装可用、备注行可见
    status = {
        "state": "available", "installed": "20261229.1", "latest": "20261229.2",
        "title": "修复示例", "notes": "改了两处", "progress": 0,
        "message": "发现新版本 20261229.2，3 个文件 / 12.0 KB",
        "files": 3, "size": 12288, "needs_rebuild": False,
        "can_rollback": True, "updated_at": 1000,
    }
    params.data["EplUpdateStatus"] = json.dumps(status, ensure_ascii=False)
    layout._refresh()
    assert not layout._pending_active()
    assert layout._installed_text() == "20261229.1"
    assert "20261229.2" in layout._latest_text()
    assert "发现新版本" in layout._status_text()
    assert layout._notes_item.is_visible
    assert "改了两处" in layout._notes_desc()
    assert layout._can_install()
    assert layout._can_rollback()
    assert layout._rollback_btn.is_visible
    assert "3 个文件" in layout._install_desc()
    assert "自动重启" in layout._install_desc()

    # 4) 安装：确认框 -> CONFIRM 后请求 +1；取消不写
    layout._install_btn.callback()
    assert app.modal is not None and app.callback is not None
    before = params.data.get("EplUpdateRequest", 0)
    app.callback(DialogResult.CANCEL)
    assert params.data.get("EplUpdateRequest", 0) == before
    layout._install_btn.callback()
    app.callback(DialogResult.CONFIRM)
    assert params.data["EplUpdateRequest"] == before + 1
    assert layout._pending_active()

    # 5) downloading 状态：进度、按钮禁用
    status2 = dict(status, state="downloading", progress=42, message="正在下载补丁 1/3", updated_at=1001)
    params.data["EplUpdateStatus"] = json.dumps(status2, ensure_ascii=False)
    layout._refresh()
    assert "42%" in layout._status_text()
    assert layout._install_button_text() == "42%"
    assert not layout._can_check() and not layout._can_install()

    # 6) 回滚确认
    status3 = dict(status, state="done", progress=100, message="更新完成，重启设备后生效",
                   installed="20261229.2", updated_at=1002)
    params.data["EplUpdateStatus"] = json.dumps(status3, ensure_ascii=False)
    layout._refresh()
    assert not layout._pending_active()
    assert layout._can_check()
    layout._rollback_btn.callback()
    assert app.callback is not None
    rb_before = params.data.get("EplUpdateRollback", 0)
    app.callback(DialogResult.CONFIRM)
    assert params.data["EplUpdateRollback"] == rb_before + 1

    # 7) 错误状态与 notes 隐藏
    status4 = {"state": "error", "installed": "", "latest": "", "title": "", "notes": "",
               "progress": 0, "message": "检查失败：网络不可达", "files": 0, "size": 0,
               "needs_rebuild": False, "can_rollback": False, "updated_at": 1003}
    params.data["EplUpdateStatus"] = json.dumps(status4, ensure_ascii=False)
    layout._refresh()
    assert "检查失败" in layout._status_text()
    assert not layout._notes_item.is_visible
    assert not layout._can_install() and not layout._can_rollback()
    assert not layout._rollback_btn.is_visible

    # 8) 行车中：警告行可见、按钮禁用、点击只弹提示不写请求
    ui_state.offroad = False
    ui_state.onroad = True
    params.data["EplUpdateRefresh"] = 5
    layout._refresh()
    assert layout._onroad_label.is_visible
    assert not layout._can_check() and not layout._can_install() and not layout._can_rollback()
    layout._on_check()
    assert params.data["EplUpdateRefresh"] == 5
    assert isinstance(app.modal, dict) and "alert" in app.modal

    # 9) 自定义更新源
    params.data["EplUpdateUrl"] = "https://example.test/epl/updates/latest.json"
    layout._refresh()
    assert layout._source_text() == "https://example.test/epl/updates/latest.json"
    return "software_ui_smoke ok"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", default=DEFAULT_TREE)
    args = ap.parse_args()
    msg = run(os.path.abspath(args.tree))
    print(msg)


if __name__ == "__main__":
    main()
