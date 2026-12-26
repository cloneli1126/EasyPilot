"""用桩把行车页 HUD 构造 + 渲染一帧走一遍。

本机没有 raylib、没有屏幕，但 **API 名字写错**（draw_ring vs DrawRing）、
**字段名写错**（font / is_metric / get_frame_time）这类问题只在运行期暴露，
静态看代码看不出来。这里把 raylib_nb 与 openpilot 的依赖全换成桩，
真实加载 speed_ring.py / glass_panel.py / hud_renderer.py，跑一帧 _render()，
再用调用记录确认速度环确实画了。

用法：
  python tools/hud_smoke.py [--tree TREE路径]

默认 tree 为 H:\\Openpilot\\official\\openpilot-1.0。

不做的事：不验证像素、不验证布局尺寸、不碰真 Params。
"""

import argparse
import importlib.util
import os
import sys
import types

DEFAULT_TREE = r"H:\Openpilot\official\openpilot-1.0"

# 需要被记录下来的绘制调用（名字必须与 raylib_nb 的真实 API 一致）
DRAW_FUNCS = (
    "draw_ring", "draw_rectangle_rounded", "draw_rectangle_rounded_lines_ex",
    "draw_circle_v", "draw_circle", "draw_text_ex", "draw_rectangle",
    "draw_rectangle_gradient_v",
)


class Recorder:
    def __init__(self):
        self.calls = []

    def names(self):
        return [c[0] for c in self.calls]


class Color:
    def __init__(self, r, g, b, a=255):
        self.r, self.g, self.b, self.a = int(r), int(g), int(b), int(a)

    def __repr__(self):
        return f"Color({self.r},{self.g},{self.b},{self.a})"


class Rect:
    def __init__(self, x, y, w, h):
        self.x, self.y, self.width, self.height = x, y, w, h


class Vec2:
    def __init__(self, x, y):
        self.x, self.y = x, y


def _install_raylib(rec: Recorder):
    rl = types.ModuleType("raylib_nb")
    rl.Color = Color
    rl.Rectangle = Rect
    rl.Vector2 = Vec2
    rl.Font = type("Font", (), {"texture": types.SimpleNamespace(id=1)})
    rl.BLANK = Color(0, 0, 0, 0)

    for name in DRAW_FUNCS:
        def make(n):
            def _fn(*args, **kwargs):
                rec.calls.append((n, args, kwargs))
            return _fn
        setattr(rl, name, make(name))

    def measure(font, text, size, spacing=0):
        return Vec2(len(str(text)) * size * 0.5, size)

    rl.measure_text_ex = measure
    rl.get_frame_time = lambda: 1.0 / 60.0
    sys.modules["raylib_nb"] = rl
    return rl


def _install_packages():
    for pkg in ("openpilot", "openpilot.common", "openpilot.selfdrive",
                "openpilot.selfdrive.ui", "openpilot.selfdrive.ui.onroad",
                "openpilot.system", "openpilot.system.ui", "openpilot.system.ui.lib"):
        sys.modules.setdefault(pkg, types.ModuleType(pkg))


def _install_openpilot_stubs():
    constants = types.ModuleType("openpilot.common.constants")

    class CV:
        MS_TO_KPH = 3.6
        MS_TO_MPH = 2.2369362920544

    constants.CV = CV
    sys.modules["openpilot.common.constants"] = constants

    # 限速圆标的数据源：固定返回 80 km/h，确认 HUD 真的把它画出来
    params_mod = types.ModuleType("openpilot.common.params")

    class Params:
        def get(self, key):
            return b"80" if key == "EplSpeedLimit" else None

    params_mod.Params = Params
    sys.modules["openpilot.common.params"] = params_mod

    application = types.ModuleType("openpilot.system.ui.lib.application")

    class FontWeight:
        MEDIUM = "medium"
        SEMI_BOLD = "semi-bold"
        BOLD = "bold"

    application.FontWeight = FontWeight
    application.gui_app = types.SimpleNamespace(font=lambda w: types.SimpleNamespace(texture=types.SimpleNamespace(id=1)))
    application.FONT_SCALE = 1.0
    sys.modules["openpilot.system.ui.lib.application"] = application

    multilang = types.ModuleType("openpilot.system.ui.lib.multilang")
    multilang.tr = lambda s: s
    sys.modules["openpilot.system.ui.lib.multilang"] = multilang

    text_measure = types.ModuleType("openpilot.system.ui.lib.text_measure")

    def measure_text_cached(font, text, size, spacing=0):
        return Vec2(len(str(text)) * size * 0.5, size)

    text_measure.measure_text_cached = measure_text_cached
    sys.modules["openpilot.system.ui.lib.text_measure"] = text_measure

    widgets = types.ModuleType("openpilot.system.ui.widgets")

    class Widget:
        def __init__(self):
            self._rect = Rect(0, 0, 0, 0)

        def set_rect(self, rect):
            self._rect = rect

        def render(self, rect=None):
            self._update_state()
            return self._render(rect if rect is not None else self._rect)

        def _update_state(self):
            pass

        def _handle_mouse_event(self, event):
            pass

    widgets.Widget = Widget
    sys.modules["openpilot.system.ui.widgets"] = widgets

    # ui_state：给 _update_state 一份能读的假车况
    ui_state_mod = types.ModuleType("openpilot.selfdrive.ui.ui_state")

    class UIStatus:
        ENGAGED = "engaged"
        DISENGAGED = "disengaged"
        OVERRIDE = "override"

    car_state = types.SimpleNamespace(vCruiseCluster=100.0, vEgoCluster=18.0, vEgo=18.0)
    ui_state_mod.UIStatus = UIStatus
    ui_state_mod.ui_state = types.SimpleNamespace(
        sm={"carState": car_state},
        is_metric=True,
        status=UIStatus.DISENGAGED,
        received_since_started=lambda key: True,
    )
    sys.modules["openpilot.selfdrive.ui.ui_state"] = ui_state_mod

    # chip 渲染器：本工具只关心 HUD 自身
    chip_mod = types.ModuleType("openpilot.selfdrive.ui.onroad.epl_chip")

    class EplChipRenderer:
        def render(self, rect):
            pass

    chip_mod.EplChipRenderer = EplChipRenderer
    sys.modules["openpilot.selfdrive.ui.onroad.epl_chip"] = chip_mod


def _load(modname, path):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


def run(tree: str) -> int:
    root = os.path.join(tree, "openpilot", "selfdrive", "ui")
    if not os.path.isdir(root):
        print(f"FAIL 找不到 UI 目录: {root}")
        return 1

    rec = Recorder()
    _install_raylib(rec)
    _install_packages()
    _install_openpilot_stubs()

    _load("openpilot.selfdrive.ui.epl_theme", os.path.join(root, "epl_theme.py"))
    speed_ring = _load("openpilot.selfdrive.ui.speed_ring", os.path.join(root, "speed_ring.py"))
    _load("openpilot.selfdrive.ui.glass_panel", os.path.join(root, "glass_panel.py"))
    segmented = _load("openpilot.selfdrive.ui.segmented", os.path.join(root, "segmented.py"))
    hud_mod = _load("openpilot.selfdrive.ui.onroad.hud_renderer",
                    os.path.join(root, "onroad", "hud_renderer.py"))

    rect = Rect(0, 0, 2160, 1080)
    hud = hud_mod.HudRenderer()
    hud.render(rect)

    names = rec.names()
    failures = []

    # 分段控件：构造 + 渲染 + 点击命中
    before = len(rec.calls)
    seg = segmented.SegmentedControl(["舒适", "标准", "运动"])
    seg.set_rect(Rect(100, 100, 520, 96))
    seg.render()
    drawn = len(rec.calls) - before
    if drawn < 3:
        failures.append(f"分段控件几乎没画东西（{drawn} 次绘制调用）")
    seg._handle_mouse_event(types.SimpleNamespace(
        pos=Vec2(100 + 400, 148), left_released=True))
    if seg.selected != 2:
        failures.append(f"点击第 3 段后选中为 {seg.selected}，期望 2")

    if names.count("draw_ring") < 2:
        failures.append(f"速度环没画出来（draw_ring 调用 {names.count('draw_ring')} 次）")
    if "draw_text_ex" not in names:
        failures.append("没有任何文字绘制（draw_text_ex）")
    if names.count("draw_rectangle_rounded") < 1:
        failures.append("MAX 速度框没画（draw_rectangle_rounded 未调用）")
    if names.count("draw_circle_v") < 1:
        failures.append("限速圆标没画（draw_circle_v 未调用）")
    texts = [str(c[1][1]) for c in rec.calls if c[0] == "draw_text_ex" and len(c[1]) > 1]
    if "80" not in texts:
        failures.append("限速圆标文字 80 没画")

    # 速度环几何应当落在屏幕内
    center, radius = speed_ring.hud_ring_geometry(rect)
    if center.x - radius < 0 or center.y - radius < 0:
        failures.append(f"速度环跑出屏幕: center=({center.x:.0f},{center.y:.0f}) r={radius:.0f}")

    if failures:
        print("FAIL")
        for f in failures:
            print("  -", f)
        return 1

    print("PASS")
    print(f"  绘制调用: {len(names)} 次，其中 draw_ring {names.count('draw_ring')} 次")
    print(f"  速度环: center=({center.x:.0f}, {center.y:.0f}) radius={radius:.0f} @2160x1080")
    print(f"  平滑后速度: {hud._speed_ring.speed:.1f} km/h")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tree", default=DEFAULT_TREE, help=f"openpilot 1.0 树路径（默认 {DEFAULT_TREE}）")
    args = parser.parse_args()
    return run(args.tree)


if __name__ == "__main__":
    sys.exit(main())
