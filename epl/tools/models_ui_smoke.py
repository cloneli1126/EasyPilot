"""用桩把 0.10.3 设置页「Models」面板构造 + 交互 + 渲染一帧走一遍。

本机没有 raylib、没有屏幕，真跑 UI 不可能；但 Params 键写错、属性名撞方法名
（比如按钮叫 self._refresh 盖掉 _refresh()）、控件方法不存在这类问题只在运行期
暴露。这里把 raylib_nb / list_view / Scroller / Params 换成轻量桩，真实加载
树里的 `models.py` 与 `epl_models.py`，把刷新 / 选中 / 切回内置 / 状态文案都走一遍。

用法：
  python tools/models_ui_smoke.py [--tree TREE路径]

不做的事：不验证像素、不验证布局尺寸、不碰真 Params（内存假 Params）。
"""

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class Rect:
    def __init__(self, x=0, y=0, w=0, h=0):
        self.x, self.y, self.width, self.height = float(x), float(y), float(w), float(h)


class Vec2:
    def __init__(self, x=0, y=0):
        self.x, self.y = float(x), float(y)


class Color:
    def __init__(self, r=0, g=0, b=0, a=255):
        self.r, self.g, self.b, self.a = r, g, b, a


class Texture:
    width = height = 64
    id = 1


def _install_raylib():
    rl = types.ModuleType("raylib_nb")
    rl.Rectangle = Rect
    rl.Vector2 = Vec2
    rl.Color = Color
    for name in ("draw_rectangle_rounded", "draw_rectangle_rounded_lines_ex", "draw_text_ex",
                 "draw_line", "draw_rectangle", "draw_texture_pro", "draw_texture_ex",
                 "begin_scissor_mode", "end_scissor_mode", "draw_ring", "draw_circle_v",
                 "draw_circle", "draw_rectangle_gradient_v", "draw_triangle"):
        setattr(rl, name, lambda *a, **k: None)
    rl.measure_text_ex = lambda font, text, size, spacing=0: Vec2(len(str(text)) * size * 0.5, size)
    rl.check_collision_point_rec = lambda point, rect: (
        rect.x <= point.x <= rect.x + rect.width and rect.y <= point.y <= rect.y + rect.height)
    rl.get_frame_time = lambda: 1.0 / 60.0
    rl.get_time = lambda: 0.0
    rl.WHITE = Color(255, 255, 255)
    rl.BLACK = Color(0, 0, 0)
    rl.GRAY = Color(128, 128, 128)
    rl.BLANK = Color(0, 0, 0, 0)
    sys.modules["raylib_nb"] = rl
    sys.modules["pyray"] = rl
    return rl


def _pkg(name):
    mod = types.ModuleType(name)
    mod.__path__ = []
    sys.modules[name] = mod
    return mod


class FakeParams:
    """模仿真实 Params：get() 返回 bytes（INT 也是），put() 收 str/int。"""

    def __init__(self):
        self.data = {}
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
        self._state = False

    @property
    def text(self):
        return self._text() if callable(self._text) else (self._text or "")

    @property
    def enabled(self):
        return self._enabled() if callable(self._enabled) else bool(self._enabled)

    def set_enabled(self, enabled):
        self._enabled = enabled

    def set_state(self, state):
        self._state = bool(state)


class FakeListItem:
    def __init__(self, title=None, description=None, action_item=None, callback=None, enabled=True):
        self._title = title
        self._description = description
        self.action_item = action_item or FakeAction()
        self.callback = callback
        self._visible = True
        self._rect = Rect(0, 0, 900, 180)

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
        self.rendered = 0
        self.shown = 0
        self.hidden = 0

    def show_event(self):
        self.shown += 1

    def hide_event(self):
        self.hidden += 1

    def render(self, rect=None):
        self.rendered += 1


def _install_stubs():
    for name in ("openpilot", "openpilot.common", "openpilot.selfdrive",
                 "openpilot.selfdrive.controls", "openpilot.selfdrive.controls.lib",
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
            self._rect = Rect(0, 0, 0, 0)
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

    widgets.Widget = Widget

    app = types.ModuleType("openpilot.system.ui.lib.application")
    app.gui_app = types.SimpleNamespace(font=lambda weight: object())
    app.FontWeight = types.SimpleNamespace(THIN=0, LIGHT=1, NORMAL=2, MEDIUM=3, BOLD=4)
    sys.modules["openpilot.system.ui.lib.application"] = app

    tm = types.ModuleType("openpilot.system.ui.lib.text_measure")
    tm.measure_text_cached = lambda font, text, size: Vec2(len(str(text)) * size * 0.5, size)
    sys.modules["openpilot.system.ui.lib.text_measure"] = tm

    list_view = types.ModuleType("openpilot.system.ui.widgets.list_view")

    class ItemAction(Widget):
        def __init__(self, width=100, enabled=True):
            super().__init__()
            self._rect = Rect(0, 0, width, 0)
            self._enabled = enabled

        def get_width_hint(self):
            return self._rect.width

        def set_enabled(self, enabled):
            self._enabled = enabled

        @property
        def enabled(self):
            return self._enabled() if callable(self._enabled) else bool(self._enabled)

        def _handle_mouse_release(self, mouse_pos):
            pass

    class ListItem(FakeListItem):
        def __init__(self, title=None, icon=None, description=None, description_visible=False,
                     callback=None, action_item=None):
            super().__init__(title=title, description=description, action_item=action_item, callback=callback)
            self.icon = icon

    class FakeMultipleAction(FakeAction):
        def __init__(self, buttons, selected_index, callback):
            super().__init__("")
            self.buttons = buttons
            self.selected_button = selected_index
            self.callback = callback

        def set_selected_button(self, index):
            self.selected_button = index

        def get_selected_button(self):
            return self.selected_button

    def button_item(title, button_text, description=None, callback=None, enabled=True):
        return FakeListItem(title=title, description=description,
                            action_item=FakeAction(button_text, enabled),
                            callback=callback, enabled=enabled)

    def text_item(title, value, description=None, callback=None, enabled=True):
        return FakeListItem(title=title, description=description,
                            action_item=FakeAction(value, enabled),
                            callback=callback, enabled=enabled)

    def multiple_button_item(title, description, buttons, selected_index=0, callback=None,
                             button_width=250, icon=""):
        action = FakeMultipleAction(buttons, selected_index, callback)
        return FakeListItem(title=title, description=description, action_item=action)

    class FakeToggleAction(ItemAction):
        def __init__(self, initial_state=False, callback=None, enabled=True):
            super().__init__(width=100, enabled=enabled)
            self._state = bool(initial_state)
            self.callback = callback

        def set_state(self, state):
            self._state = bool(state)

        def _handle_mouse_release(self, mouse_pos):
            enabled = self._enabled() if callable(self._enabled) else bool(self._enabled)
            if enabled and self.callback:
                self.callback(not self._state)

    def toggle_item(title, description=None, initial_state=False, callback=None, enabled=True):
        action = FakeToggleAction(initial_state, callback, enabled)
        return FakeListItem(title=title, description=description, action_item=action)

    list_view.ItemAction = ItemAction
    list_view.ListItem = ListItem
    list_view.button_item = button_item
    list_view.text_item = text_item
    list_view.multiple_button_item = multiple_button_item
    list_view.toggle_item = toggle_item
    sys.modules["openpilot.system.ui.widgets.list_view"] = list_view

    scroller = types.ModuleType("openpilot.system.ui.widgets.scroller_tici")
    scroller.Scroller = FakeScroller
    sys.modules["openpilot.system.ui.widgets.scroller_tici"] = scroller

    ml = types.ModuleType("openpilot.system.ui.lib.multilang")
    ml.tr = lambda s: s
    ml.tr_noop = lambda s: s
    sys.modules["openpilot.system.ui.lib.multilang"] = ml

    ui_state_mod = types.ModuleType("openpilot.selfdrive.ui.ui_state")
    ui_state_mod.ui_state = types.SimpleNamespace(update_params=lambda: None, CP=None)
    sys.modules["openpilot.selfdrive.ui.ui_state"] = ui_state_mod


def _load(modname, path):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def _prepare_root(root: str):
    """准备一份公共 v25 catalog 缓存 + 已安装的 m1（20Hz），未安装的 m2（非 20Hz）。"""
    m1_name = "driving_m1_tinygrad.pkl"
    m2_name = "driving_m2_tinygrad.pkl"
    m1_data = b"a" * 10
    m2_data = b"b" * 12

    def bundle(short_name, display_name, file_name, data, folder, build_time, is_20hz):
        return {
            "short_name": short_name,
            "display_name": display_name,
            "generation": 12,
            "build_time": build_time,
            "minimum_selector_version": 21,
            "runner": "tinygrad",
            "is_20hz": is_20hz,
            "overrides": {"folder": folder},
            "models": [{
                "type": "chunked",
                "artifact": {
                    "file_name": file_name,
                    "download_uri": {
                        "url": f"models/{short_name}/{file_name}",
                        "sha256": _sha(data),
                    },
                },
            }],
        }

    data = {
        "tinygrad_ref": "test",
        "bundles": [
            bundle("m1", "一号模型", m1_name, m1_data, "稳定版", "2026-11-20T08:30:00Z", True),
            bundle("m2", "二号模型", m2_name, m2_data, "激进版", "2026-12-01", False),
        ],
    }
    _write_json(os.path.join(root, "catalog.json"), {
        "catalog_url": "https://example.test/driving_models_v25.json",
        "fetched_at": 1700000000,
        "data": data,
    })
    os.makedirs(os.path.join(root, "m1"), exist_ok=True)
    with open(os.path.join(root, "m1", m1_name), "wb") as f:
        f.write(m1_data)
    _write_json(os.path.join(root, "m1", "manifest.json"), {
        "schema": 1, "id": "m1", "name": "一号模型", "version": "g12",
        "pipeline": "sunnypilot-2026", "artifact": m1_name,
        "is_20hz": True, "generation": 12, "overrides": {"folder": "稳定版"},
        "installed_at": 123,
        "files": [{"name": m1_name, "sha256": _sha(m1_data), "size": 0}],
    })


def run(tree: str) -> int:
    drv = os.path.join(tree, "selfdrive")
    if not os.path.isdir(drv):
        drv = os.path.join(tree, "openpilot", "selfdrive")
    ui_dir = os.path.join(drv, "ui")
    lib_dir = os.path.join(drv, "controls", "lib")
    models_path = os.path.join(ui_dir, "layouts", "settings", "models.py")
    epl_models_path = os.path.join(lib_dir, "epl_models.py")
    for path in (models_path, epl_models_path):
        if not os.path.isfile(path):
            print(f"FAIL 找不到文件: {path}")
            return 1

    root = tempfile.mkdtemp(prefix="epl_models_ui_")
    old_env = os.environ.get("EPL_MODELS_ROOT")
    old_nnlc_env = os.environ.get("EPL_NNLC_ROOT")
    os.environ["EPL_MODELS_ROOT"] = root
    os.environ["EPL_NNLC_ROOT"] = os.path.join(root, "nnlc")
    failures = []
    try:
        # 参数键必须真的存在于 params_keys.h；桩 Params 不校验键名，曾漏掉 EplModelClearCache。
        params_keys_path = os.path.join(os.path.dirname(drv), "common", "params_keys.h")
        if os.path.isfile(params_keys_path):
            keys_text = open(params_keys_path, encoding="utf-8").read()
            for key in ("EplModelActive", "EplModelCatalogUrl", "EplModelDownloading", "EplModelError",
                        "EplModelProgress", "EplModelRefresh", "EplModelRequest", "EplModelWant",
                        "EplModelClearCache", "EplModelFavorites", "EplModelFilter",
                        "EplNnlcEnabled", "EplNnlcActive", "EplNnlcWant", "EplNnlcRequest",
                        "EplNnlcRefresh", "EplNnlcLikeRequest", "EplNnlcLikeId", "EplNnlcLikeWant",
                        "EplNnlcUpload", "EplNnlcError", "EplNnlcNotice", "EplNnlcDownloading",
                        "EplNnlcProgress", "EplNnlcToken"):
                if f'"{key}"' not in keys_text:
                    failures.append(f"params_keys.h 未注册 {key}")
        else:
            failures.append(f"找不到参数键表: {params_keys_path}")

        _install_raylib()
        _install_stubs()
        _prepare_root(root)

        em = _load("openpilot.selfdrive.controls.lib.epl_models", epl_models_path)
        lib_pkg = sys.modules["openpilot.selfdrive.controls.lib"]
        lib_pkg.epl_models = em
        nn = None
        nnlc_path = os.path.join(lib_dir, "epl_nnlc.py")
        if os.path.isfile(nnlc_path):
            nn = _load("openpilot.selfdrive.controls.lib.epl_nnlc", nnlc_path)
            lib_pkg.epl_nnlc = nn

        mod = _load("openpilot.selfdrive.ui.layouts.settings.models", models_path)

        # 1. 构造（会调用 _refresh()）：若按钮属性盖掉了同名方法，这里就 TypeError
        layout = mod.ModelsLayout()
        if not callable(getattr(layout, "_refresh", None)):
            failures.append("_refresh 不是可调用方法（被同名按钮属性覆盖了？）")
        params = layout._params
        if len(layout._entries) != 2:
            failures.append(f"catalog 加载到 {len(layout._entries)} 个模型，期望 2")
        if layout._rows[0].is_visible is not True or layout._rows[1].is_visible is not True:
            failures.append("前两行模型应可见")
        if layout._rows[2].is_visible is not False:
            failures.append("第 3 行（无数据）应隐藏")

        # 2. 文案 / 按钮状态
        if layout._current_text() != "官方内置":
            failures.append(f"未选模型时当前模型文案为 {layout._current_text()!r}")
        if layout._row_title(0) != "一号模型 (g12)":
            failures.append(f"行标题不对: {layout._row_title(0)!r}")
        if layout._row_button(0) != "切换":
            failures.append(f"已安装的 m1 按钮应为 切换，实际 {layout._row_button(0)!r}")
        if layout._row_button(1) != "下载":
            failures.append(f"未安装的 m2 按钮应为 下载，实际 {layout._row_button(1)!r}")
        if "稳定版" not in layout._row_desc(0):
            failures.append(f"行描述缺 description: {layout._row_desc(0)!r}")
        if layout._stock_button() != "当前":
            failures.append(f"内置模型按钮文案不对: {layout._stock_button()!r}")

        # 3. 刷新按钮 → EplModelRefresh +1
        before = params.data.get("EplModelRefresh", 0)
        layout._on_refresh()
        if params.data.get("EplModelRefresh") != before + 1:
            failures.append(f"点刷新后 EplModelRefresh={params.data.get('EplModelRefresh')!r}")
        if not layout._note:
            failures.append("点刷新后没有提示文案")

        # 4. 点 m2 行 → 先写 Want 再 +1 Request
        layout._on_row(1)
        if params.data.get("EplModelWant") != "m2":
            failures.append(f"点 m2 后 EplModelWant={params.data.get('EplModelWant')!r}")
        if params.data.get("EplModelRequest") != 1:
            failures.append(f"点 m2 后 EplModelRequest={params.data.get('EplModelRequest')!r}")

        # 5. 下载中 / 已激活状态
        params.data["EplModelActive"] = "m1"
        params.data["EplModelDownloading"] = "m2"
        params.data["EplModelProgress"] = 42
        layout._refresh()
        if layout._current_text() != "一号模型":
            failures.append(f"激活 m1 后当前模型文案: {layout._current_text()!r}")
        if "正在下载" not in layout._status_text() or "42%" not in layout._status_text():
            failures.append(f"下载中文案不对: {layout._status_text()!r}")
        if layout._row_button(0) != "当前" or layout._row_enabled(0):
            failures.append("当前模型行应为「当前」且不可点")
        if layout._row_button(1) != "42%" or layout._row_enabled(1):
            failures.append("下载中的行应显示百分比且不可点")
        if layout._stock_button() != "切换":
            failures.append(f"激活自定义模型后内置按钮应为 切换: {layout._stock_button()!r}")

        # 6. 错误优先于其他状态
        params.data["EplModelError"] = "下载失败：HTTP 404"
        layout._refresh()
        if layout._status_text() != "下载失败：HTTP 404":
            failures.append(f"错误文案没优先显示: {layout._status_text()!r}")
        params.data["EplModelError"] = ""
        params.data["EplModelDownloading"] = ""
        layout._refresh()

        # 7. 切回内置
        layout._on_stock()
        if params.data.get("EplModelWant") != "stock":
            failures.append(f"切回内置后 EplModelWant={params.data.get('EplModelWant')!r}")
        if params.data.get("EplModelRequest") != 2:
            failures.append(f"切回内置后 EplModelRequest={params.data.get('EplModelRequest')!r}")

        # 8. 活跃 id 但文件缺失 → 明确提示回落
        params.data["EplModelActive"] = "ghost"
        layout._refresh()
        if "文件缺失" not in layout._current_text():
            failures.append(f"缺失目录的提示不对: {layout._current_text()!r}")
        params.data["EplModelActive"] = ""

        # 9. 每 60 帧自动刷新 + 渲染
        layout._frame = 59
        params.data["EplModelActive"] = "m1"
        layout.render(Rect(0, 0, 1500, 900))
        if layout._current_text() != "一号模型":
            failures.append("_update_state 到第 60 帧没有重新读 Params")
        if layout._scroller.rendered != 1:
            failures.append(f"Scroller.render 调用 {layout._scroller.rendered} 次，期望 1")
        layout.show_event()
        if layout._scroller.shown != 1:
            failures.append("show_event 没有转发给 Scroller")
        layout.hide_event()
        if layout._scroller.hidden != 1:
            failures.append("hide_event 没有转发给 Scroller")

        # 10. Scroller 分组：三处 break（清理缓存按钮 / 官方内置 / NNLC 区块）
        if len(layout._scroller.kwargs.get("group_breaks") or []) != 3:
            failures.append("Models 面板应传三个 group_breaks（清理缓存按钮、官方内置、NNLC 区块）")

        # 11. 缓存占用显示 + 清理按钮
        os.makedirs(os.path.join(root, "m2"))
        with open(os.path.join(root, "m2", "x.pkl"), "wb") as f:
            f.write(b"unused")
        os.makedirs(os.path.join(root, ".cache", "m3"))
        with open(os.path.join(root, ".cache", "m3", "y.part"), "wb") as f:
            f.write(b"partial")
        layout._installed_at = 0.0
        params.data["EplModelActive"] = "m1"
        layout._refresh()
        if "可清理：" not in layout._cache_text() or "1 个未使用模型" not in layout._cache_text():
            failures.append(f"缓存占用文案不对: {layout._cache_text()!r}")
        if not layout._cache_clearable():
            failures.append("存在可清理缓存时按钮应可用")
        layout._on_clear_cache()
        if params.data.get("EplModelClearCache") != 1:
            failures.append(f"点清理后 EplModelClearCache={params.data.get('EplModelClearCache')!r}")
        if "正在清理" not in layout._status_text():
            failures.append(f"清理中文案不对: {layout._status_text()!r}")
        # 模拟守护进程删完：m2 与 .cache 消失 → 文案归零、按钮禁用
        shutil.rmtree(os.path.join(root, "m2"))
        shutil.rmtree(os.path.join(root, ".cache"))
        layout._installed_at = 0.0
        layout._refresh()
        if layout._cache_text() != "可清理：0 MB":
            failures.append(f"清理后缓存文案不对: {layout._cache_text()!r}")
        if layout._cache_clearable():
            failures.append("清理完成后按钮应禁用")
        # 下载中不可清理
        os.makedirs(os.path.join(root, "m2"))
        with open(os.path.join(root, "m2", "x.pkl"), "wb") as f:
            f.write(b"unused")
        params.data["EplModelDownloading"] = "m2"
        layout._installed_at = 0.0
        layout._refresh()
        if layout._cache_clearable():
            failures.append("下载进行中时清理按钮应禁用")
        params.data["EplModelDownloading"] = ""

        # 12. 收藏 / 更新时间 / 20Hz 筛选
        layout._installed_at = 0.0
        layout._refresh()
        if "更新 2026-11-20" not in layout._row_desc(0):
            failures.append(f"行描述缺更新时间: {layout._row_desc(0)!r}")
        row_action = layout._rows[0].action_item
        row_action.set_rect(Rect(0, 0, 346, 100))
        row_action.render(Rect(0, 0, 346, 100))
        row_action._handle_mouse_release(Vec2(42, 50))  # 点星标
        layout._refresh()
        if params.data.get("EplModelFavorites") != "m1":
            failures.append(f"点星标后 Favorites={params.data.get('EplModelFavorites')!r}")
        if not layout._row_fav(0) or not layout._row_title(0).startswith("★ "):
            failures.append(f"收藏后标题未带星: {layout._row_title(0)!r}")
        if layout._row_title(0) != "★ 一号模型 (g12)":
            failures.append(f"收藏后标题不对: {layout._row_title(0)!r}")

        layout._on_filter(2)  # 20Hz
        if len(layout._visible) != 1 or layout._entry(0) is None or layout._entry(0).id != "m1":
            failures.append(f"20Hz 筛选结果不对: {[e.id for e in layout._visible]}")
        if layout._rows[1].is_visible:
            failures.append("筛选后多余行应隐藏")
        layout._on_filter(1)  # 收藏
        if [e.id for e in layout._visible] != ["m1"]:
            failures.append(f"收藏筛选结果不对: {[e.id for e in layout._visible]}")
        if params.data.get("EplModelFilter") != 1:
            failures.append(f"筛选参数未写入: {params.data.get('EplModelFilter')!r}")
        layout._on_filter(0)  # 全部
        if len(layout._visible) != 2 or not layout._rows[1].is_visible:
            failures.append("切回全部后两行应可见")
        layout._on_fav(0)  # 取消收藏
        if params.data.get("EplModelFavorites") != "" or layout._row_fav(0):
            failures.append("取消收藏后状态不对")
        if layout._row_title(0) != "一号模型 (g12)":
            failures.append(f"取消收藏后标题不对: {layout._row_title(0)!r}")
        # 收藏筛选下空列表也能安全渲染/点击
        layout._on_filter(1)
        if layout._visible:
            failures.append("无收藏时收藏筛选应为空")
        layout._on_fav(0)
        layout._on_filter(0)

        # 13. 分页：公共 v25 可能有 80+ 条，每页 12 条
        many = []
        for i in range(13):
            name = f"driving_p{i}_tinygrad.pkl"
            data = bytes([i]) * (20 + i)
            many.append({
                "short_name": f"p{i}", "display_name": f"分页模型 {i}",
                "generation": 12, "build_time": "2026-12-01T00:00:00Z",
                "minimum_selector_version": 21, "runner": "tinygrad", "is_20hz": True,
                "overrides": {"folder": "测试"},
                "models": [{"type": "chunked", "artifact": {
                    "file_name": name,
                    "download_uri": {"url": f"models/p{i}/{name}", "sha256": _sha(data)},
                }}],
            })
        cat_path = os.path.join(root, "catalog.json")
        with open(cat_path, "w", encoding="utf-8") as f:
            json.dump({"catalog_url": "https://example.test/driving_models_v25.json",
                       "fetched_at": 1700000000, "data": {"bundles": many}}, f)
        os.utime(cat_path, (1700000100, 1700000100))
        layout._refresh()
        if len(layout._entries) != 13:
            failures.append(f"分页列表加载到 {len(layout._entries)} 条，期望 13")
        if layout._total_pages() != 2 or len(layout._visible) != 12:
            failures.append(f"分页不对: pages={layout._total_pages()} visible={len(layout._visible)}")
        if not layout._rows[11].is_visible:
            failures.append("第一页第 12 行应可见")
        layout._on_page(1)
        if len(layout._visible) != 1 or layout._visible[0].id != "p12":
            failures.append(f"第二页内容不对: {[e.id for e in layout._visible]}")
        if layout._rows[1].is_visible or not layout._rows[0].is_visible:
            failures.append("第二页多余行应隐藏")
        layout._on_page(0)
        if len(layout._visible) != 12 or layout._visible[0].id != "p0":
            failures.append("回到第一页后内容不对")

        # 14. NNLC 区块：内置唐模型解析、市场缓存、启用开关、点赞与切换
        if nn is not None:
            nn_root = os.path.join(root, "nnlc")
            os.makedirs(os.path.join(nn_root, "models"), exist_ok=True)
            car = "BYD_TANG_DMI_21"
            builtin = nn.find_builtin_path(car)
            if not builtin:
                failures.append("运行树 epl_nnlc 找不到内置 BYD_TANG_DMI_21 模型")
            else:
                with open(builtin, "rb") as f:
                    model_bytes = f.read()
                with open(os.path.join(nn_root, "models", "n1.json"), "wb") as f:
                    f.write(model_bytes)
                _write_json(os.path.join(nn_root, "models", "n1.meta.json"), {
                    "id": "n1", "car": car, "name": "市场唐模型",
                    "sha256": _sha(model_bytes),
                })
                _write_json(os.path.join(nn_root, "catalog.json"), {
                    "schema": 1, "car": car, "fetched_at": 1700000000,
                    "models": [{
                        "id": "n1", "car": car, "name": "市场唐模型",
                        "description": "测试模型", "sha256": _sha(model_bytes),
                        "size": len(model_bytes), "likes": 2, "downloads": 5,
                        "liked": False, "author": "设备 abcdef",
                    }],
                })
                sys.modules["openpilot.selfdrive.ui.ui_state"].ui_state.CP = \
                    types.SimpleNamespace(carFingerprint=car)
                layout._nnlc_catalog_mtime = -1.0
                layout._refresh()
                if layout._nnlc_car != car or layout._nnlc_resolved.get("source") != "builtin":
                    failures.append(f"NNLC 内置解析不对: car={layout._nnlc_car} "
                                    f"resolved={layout._nnlc_resolved}")
                if layout._nnlc_builtin_button() != "当前":
                    failures.append(f"NNLC 内置按钮文案: {layout._nnlc_builtin_button()!r}")
                if "未启用" not in layout._nnlc_status_text() or "市场 1 个模型" not in layout._nnlc_status_text():
                    failures.append(f"NNLC 状态文案不对: {layout._nnlc_status_text()!r}")
                if layout._nnlc_row_title(0) != "市场唐模型" or layout._nnlc_row_button(0) != "使用":
                    failures.append(f"NNLC 市场行不对: {layout._nnlc_row_title(0)!r} "
                                    f"{layout._nnlc_row_button(0)!r}")
                if "赞 2" not in layout._nnlc_row_desc(0) or "下载 5" not in layout._nnlc_row_desc(0):
                    failures.append(f"NNLC 行描述不对: {layout._nnlc_row_desc(0)!r}")
                layout._on_nnlc_toggle(True)
                if str(params.data.get("EplNnlcEnabled")) != "1" or \
                        "已启用" not in layout._nnlc_status_text():
                    failures.append("NNLC 启用开关未写入或状态未更新")
                layout._on_nnlc_toggle(False)
                # 点赞星标（左侧）
                row_action = layout._nnlc_rows[0].action_item
                row_action.set_rect(Rect(0, 0, 346, 100))
                row_action.render(Rect(0, 0, 346, 100))
                row_action._handle_mouse_release(Vec2(42, 50))
                if (params.data.get("EplNnlcLikeId") != "n1" or
                        params.data.get("EplNnlcLikeWant") != "1" or
                        params.data.get("EplNnlcLikeRequest") != 1):
                    failures.append("NNLC 点赞请求参数不对")
                # 主按钮切到市场模型
                row_action._handle_mouse_release(Vec2(150, 50))
                if (params.data.get("EplNnlcWant") != "market:n1" or
                        params.data.get("EplNnlcRequest") != 1):
                    failures.append("NNLC 市场切换请求参数不对")
                # 模拟市场模型已激活
                params.data["EplNnlcActive"] = "market:n1"
                layout._refresh()
                if layout._nnlc_resolved.get("source") != "market" or \
                        layout._nnlc_current_text() != "市场唐模型":
                    failures.append(f"NNLC 市场模型激活文案不对: {layout._nnlc_current_text()!r}")
                if layout._nnlc_row_button(0) != "当前" or \
                        not layout._nnlc_row_title(0).startswith("● "):
                    failures.append("NNLC 当前市场行标记不对")
                # 市场文件缺失回退内置
                os.remove(os.path.join(nn_root, "models", "n1.json"))
                layout._refresh()
                if layout._nnlc_resolved.get("source") != "builtin":
                    failures.append("NNLC 市场文件缺失时未回退内置")
                # 导入目录发布按钮可用
                os.makedirs(os.path.join(nn_root, "import"), exist_ok=True)
                with open(os.path.join(nn_root, "import", "to_publish.json"), "wb") as f:
                    f.write(model_bytes)
                layout._refresh()
                if not layout._nnlc_import_files:
                    failures.append("NNLC 导入目录没有被发现")
                layout._on_nnlc_upload()
                if params.data.get("EplNnlcUpload") != 1:
                    failures.append("NNLC 发布按钮未写 EplNnlcUpload")
    finally:
        if old_env is None:
            os.environ.pop("EPL_MODELS_ROOT", None)
        else:
            os.environ["EPL_MODELS_ROOT"] = old_env
        if old_nnlc_env is None:
            os.environ.pop("EPL_NNLC_ROOT", None)
        else:
            os.environ["EPL_NNLC_ROOT"] = old_nnlc_env
        shutil.rmtree(root, ignore_errors=True)

    if failures:
        print("FAIL")
        for f in failures:
            print("  -", f)
        return 1
    print("PASS")
    print("  ModelsLayout 构造 / 刷新 / 选中 / 切回内置 / 下载状态 / 错误提示 / 渲染 全部通过")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tree", default=DEFAULT_TREE, help=f"openpilot 0.10.3 树路径（默认 {DEFAULT_TREE}）")
    args = parser.parse_args()
    return run(args.tree)


if __name__ == "__main__":
    sys.exit(main())
