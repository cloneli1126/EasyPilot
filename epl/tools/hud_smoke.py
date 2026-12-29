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

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# 需要被记录下来的绘制调用（名字必须与 raylib_nb 的真实 API 一致）
DRAW_FUNCS = (
    "draw_ring", "draw_rectangle_rounded", "draw_rectangle_rounded_lines_ex",
    "draw_circle_v", "draw_circle", "draw_text_ex", "draw_rectangle",
    "draw_rectangle_gradient_v", "draw_triangle_fan", "draw_line",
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
    sys.modules["pyray"] = rl  # 0.10.x 树导入 pyray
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

    car_state = types.SimpleNamespace(
        vCruiseCluster=100.0, vEgoCluster=18.0, vEgo=18.0,
        leftBlinker=False, rightBlinker=False, leftBlindspot=False, rightBlindspot=False,
        steeringAngleDeg=0.0, steeringRateDeg=0.0,
    )

    class _FakeParams:
        def __init__(self):
            self.data = {}

        def put(self, key, value):
            self.data[key] = value

        def put_bool(self, key, value):
            self.data[key] = bool(value)

        def get(self, key):
            return self.data.get(key)

    controls_state = types.SimpleNamespace(vCruiseDEPRECATED=100.0)
    ui_state_mod.UIStatus = UIStatus
    ui_state_mod.ui_state = types.SimpleNamespace(
        sm={"carState": car_state, "controlsState": controls_state},
        is_metric=True,
        status=UIStatus.DISENGAGED,
        received_since_started=lambda key: True,
        params=_FakeParams(),
    )
    sys.modules["openpilot.selfdrive.ui.ui_state"] = ui_state_mod

    # 0.10.x HUD 还保留 Experimental 按钮
    exp_mod = types.ModuleType("openpilot.selfdrive.ui.onroad.exp_button")

    class ExpButton:
        def __init__(self, *args, **kwargs):
            self.is_pressed = False

        def render(self, rect):
            pass

    exp_mod.ExpButton = ExpButton
    sys.modules["openpilot.selfdrive.ui.onroad.exp_button"] = exp_mod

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
        root = os.path.join(tree, "selfdrive", "ui")  # 0.10.x 扁平布局
    if not os.path.isdir(root):
        print(f"FAIL 找不到 UI 目录: {root}")
        return 1

    rec = Recorder()
    _install_raylib(rec)
    _install_packages()
    _install_openpilot_stubs()

    _load("openpilot.selfdrive.ui.epl_theme", os.path.join(root, "epl_theme.py"))
    vs = _load("openpilot.selfdrive.ui.epl_visual_settings", os.path.join(root, "epl_visual_settings.py"))
    speed_ring = _load("openpilot.selfdrive.ui.speed_ring", os.path.join(root, "speed_ring.py"))
    _load("openpilot.selfdrive.ui.glass_panel", os.path.join(root, "glass_panel.py"))
    segmented = _load("openpilot.selfdrive.ui.segmented", os.path.join(root, "segmented.py"))
    _load("openpilot.selfdrive.ui.tuning_curve", os.path.join(root, "tuning_curve.py"))
    _load("openpilot.selfdrive.ui.steer_limit_test", os.path.join(root, "steer_limit_test.py"))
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

    # ---- 视觉设置：隐藏车速（show_value=False 不画中心数字）----
    ring_before = len(rec.calls)
    test_ring = speed_ring.SpeedRing()
    test_ring.update(18.0, 1.0 / 60.0)
    test_ring.render(center, radius, hud._font_bold, hud._font_medium, unit="KM/H",
                     font_size=160, show_value=False)
    hidden_texts = [str(c[1][1]) for c in rec.calls[ring_before:]
                    if c[0] == "draw_text_ex" and len(c[1]) > 1]
    if "18" in hidden_texts:
        failures.append("隐藏车速开启后仍画出了速度数字 18")
    if len(rec.calls) - ring_before < 1:
        failures.append("隐藏车速后速度环圆弧也没画")

    # ---- 视觉设置：全开场景（静止 + 转向灯 + 盲点 + 前车起步 + 校准 + 开发人员 UI）----
    state = hud_mod.ui_state
    car = state.sm["carState"]
    car.vEgo = 0.0
    car.vEgoCluster = 0.0
    car.leftBlinker = True
    car.rightBlinker = False
    car.leftBlindspot = True
    car.rightBlindspot = False
    state.sm["radarState"] = types.SimpleNamespace(
        leadOne=types.SimpleNamespace(present=True, dRel=10.0, vRel=0.0))
    state.sm["extrinsicsCalibration"] = types.SimpleNamespace(calStatus=0, calPerc=0)
    state.sm["liveCalibration"] = types.SimpleNamespace(calStatus=0, calPerc=0)  # 0.10.x
    state.sm["selfdriveState"] = types.SimpleNamespace(active=True)
    state.sm["carControl"] = types.SimpleNamespace(latActive=False)
    state.epl_visual = vs.VisualSettings(
        show_turn_signals=True, hide_speed=True, show_true_speed=True,
        lead_data_mode=vs.LEAD_DATA_ALL, dev_ui_pos=vs.DEV_UI_RIGHT_BOTTOM,
        blindspot_warning=True, rainbow_mode=True, standstill_timer=True,
        lead_start_alert=True,
    )
    # 冻结 hud 内的 time.monotonic，保证转向灯处于点亮相位、静止计时稳定
    hud_mod.time = types.SimpleNamespace(monotonic=lambda: 0.0)

    before2 = len(rec.calls)
    hud.render(rect)                      # 第一帧：记录前车最小车距 10m
    car.vEgo = 0.0
    state.sm["radarState"].leadOne.dRel = 12.0
    state.sm["radarState"].leadOne.vRel = 1.0
    hud.render(rect)                      # 第二帧：前车驶离 → 触发提醒
    calls2 = rec.calls[before2:]
    names2 = [c[0] for c in calls2]
    texts2 = [str(c[1][1]) for c in calls2 if c[0] == "draw_text_ex" and len(c[1]) > 1]

    if "前车起步 ↑" not in texts2:
        failures.append("前车起步提醒没画出来")
    if not any(t in texts2 for t in ("静止 00:00",)):
        failures.append("静止计时器没画出来")
    if "校准进行中：0% / 车速需高于 24 km/h" not in texts2:
        failures.append("校准进度提示没画出来或文案不对")
    if not any(t.startswith("fps ") for t in texts2):
        failures.append("开发人员 UI（fps）没画出来")
    if not any(t.startswith("bsd ") for t in texts2):
        failures.append("开发人员 UI（bsd）没画出来")
    if names2.count("draw_triangle_fan") < 1:
        failures.append("转向灯箭头没画（draw_triangle_fan 未调用）")
    # 盲点条 + 多个胶囊都会用 draw_rectangle_rounded
    if names2.count("draw_rectangle_rounded") < 3:
        failures.append(f"盲点/胶囊未画全（draw_rectangle_rounded {names2.count('draw_rectangle_rounded')} 次）")
    # 校准胶囊边框
    if names2.count("draw_rectangle_rounded_lines_ex") < 2:
        failures.append("前车起步/校准胶囊边框没画")

    # 关闭视觉开关后不应再出现这些提示（默认行为 = 原版）
    state.epl_visual = vs.DEFAULT_VISUAL_SETTINGS
    before3 = len(rec.calls)
    hud.render(rect)
    names3 = [c[0] for c in rec.calls[before3:]]
    texts3 = [str(c[1][1]) for c in rec.calls[before3:] if c[0] == "draw_text_ex" and len(c[1]) > 1]
    if "前车起步 ↑" in texts3 or any(t.startswith("fps ") for t in texts3):
        failures.append("关闭视觉开关后仍画了提醒/开发人员 UI")
    if names3.count("draw_triangle_fan") != 0:
        failures.append("关闭视觉开关后仍画了转向灯")

    # ---- P2-7：调参曲线（模式 1：横向加速度期望/实际）----
    state.sm["controlsState"] = types.SimpleNamespace(
        vCruiseDEPRECATED=100.0,
        lateralControlState=types.SimpleNamespace(
            torqueState=types.SimpleNamespace(desiredLateralAccel=1.0, actualLateralAccel=0.5)),
    )
    state.epl_visual = vs.VisualSettings(tuning_curve_mode=1)
    before4 = len(rec.calls)
    hud.render(rect)
    hud.render(rect)
    names4 = [c[0] for c in rec.calls[before4:]]
    texts4 = [str(c[1][1]) for c in rec.calls[before4:] if c[0] == "draw_text_ex" and len(c[1]) > 1]
    if not any("调参曲线" in t for t in texts4):
        failures.append("调参曲线面板没画出来")
    if names4.count("draw_line") < 2:
        failures.append("调参曲线没有画出期望/实际曲线")

    # ---- P2-7：转向极限测试（静止人工左右打方向，只读记录）----
    state.sm["controlsState"] = types.SimpleNamespace(vCruiseDEPRECATED=100.0)
    car.vEgo = 0.0
    state.epl_visual = vs.VisualSettings(steer_limit_test=True, steer_limit_rounds=1)
    before5 = len(rec.calls)
    hud.render(rect)                      # 启动测试
    texts5 = [str(c[1][1]) for c in rec.calls[before5:] if c[0] == "draw_text_ex" and len(c[1]) > 1]
    if not any("转向极限测试" in t for t in texts5):
        failures.append("转向极限测试状态条没画出来")
    car.steeringAngleDeg = -200.0
    hud.render(rect)
    car.steeringAngleDeg = 200.0
    hud.render(rect)
    report = state.params.data.get("EplSteerLimitReport", "")
    if "完成 1/1 轮" not in str(report):
        failures.append(f"转向极限测试报告未写入或内容不对: {report!r}")
    if state.params.data.get("EplSteerLimitTest") is not False:
        failures.append("转向极限测试完成后未把开关置回 False")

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
