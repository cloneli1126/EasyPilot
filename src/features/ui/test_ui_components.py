"""GlassPanel / SpeedRing 的纯逻辑测试。

这两个模块 import raylib_nb 与 epl_theme，但真正要验的是几何与插值，
所以这里注入最小 stub，把渲染函数变成空操作。

运行：python src/features/ui/test_ui_components.py
"""

import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))


class _Color:
  def __init__(self, r, g, b, a=255):
    self.r, self.g, self.b, self.a = int(r), int(g), int(b), int(a)

  def __eq__(self, other):
    return isinstance(other, _Color) and (self.r, self.g, self.b, self.a) == (other.r, other.g, other.b, other.a)

  def __repr__(self):
    return f"Color({self.r},{self.g},{self.b},{self.a})"


class _Rect:
  def __init__(self, x, y, w, h):
    self.x, self.y, self.width, self.height = x, y, w, h

  def __repr__(self):
    return f"Rect({self.x},{self.y},{self.width},{self.height})"


def _install_stubs():
  rl = types.ModuleType("raylib_nb")
  rl.Color = _Color
  rl.Rectangle = _Rect
  rl.Vector2 = lambda x, y: types.SimpleNamespace(x=x, y=y)
  for fn in ("draw_rectangle_rounded", "draw_rectangle_rounded_lines_ex", "draw_ring",
             "draw_circle_v", "draw_text_ex", "draw_rectangle"):
    setattr(rl, fn, lambda *a, **k: None)
  rl.measure_text_ex = lambda font, text, size, spacing: types.SimpleNamespace(x=len(text) * size * 0.5, y=size)
  sys.modules["raylib_nb"] = rl

  for pkg in ("openpilot", "openpilot.selfdrive", "openpilot.selfdrive.ui",
              "openpilot.system", "openpilot.system.ui", "openpilot.system.ui.lib"):
    sys.modules.setdefault(pkg, types.ModuleType(pkg))

  text_measure = types.ModuleType("openpilot.system.ui.lib.text_measure")
  text_measure.measure_text_cached = lambda font, text, size, spacing=0: types.SimpleNamespace(
    x=len(text) * size * 0.5, y=size)
  sys.modules["openpilot.system.ui.lib.text_measure"] = text_measure

  theme = types.ModuleType("openpilot.selfdrive.ui.epl_theme")
  theme.ACCENT_INFO = _Color(77, 163, 255, 255)
  theme.ACCENT_SUCCESS = _Color(61, 220, 151, 255)
  theme.TEXT_PRIMARY = _Color(242, 244, 247, 255)
  theme.TEXT_TERTIARY = _Color(242, 244, 247, 122)
  theme.GLASS_FILL = _Color(18, 20, 24, 140)
  theme.GLASS_FILL_STRONG = _Color(18, 20, 24, 184)
  theme.GLASS_SHEET = _Color(16, 18, 22, 245)
  theme.GLASS_STROKE = _Color(255, 255, 255, 31)
  theme.GLASS_HIGHLIGHT = _Color(255, 255, 255, 15)
  theme.RADIUS_LG = 24
  theme.SPACING_LG = 16
  theme.FONT_DISPLAY = 88
  theme.FONT_MICRO = 22
  sys.modules["openpilot.selfdrive.ui.epl_theme"] = theme


_install_stubs()


def load(name):
  spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + ".py"))
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


SR = load("speed_ring")
GP = load("glass_panel")


# ------------------------------------------------------------------ 速度 -> 弧占比

def test_progress_zero_speed():
  assert SR.speed_to_progress(0.0, 180.0) == 0.0


def test_progress_half():
  assert abs(SR.speed_to_progress(90.0, 180.0) - 0.5) < 1e-9


def test_progress_clamped_at_max():
  assert SR.speed_to_progress(220.0, 180.0) == 1.0


def test_progress_negative_is_zero():
  assert SR.speed_to_progress(-5.0, 180.0) == 0.0


def test_progress_zero_max_does_not_divide_by_zero():
  assert SR.speed_to_progress(60.0, 0.0) == 0.0


# ------------------------------------------------------------------ 平滑

def test_smooth_zero_dt_keeps_previous():
  assert SR.smooth_speed(10.0, 100.0, 0.0) == 10.0


def test_smooth_moves_toward_target():
  v = SR.smooth_speed(0.0, 100.0, 0.05)
  assert 0.0 < v < 100.0


def test_smooth_never_overshoots():
  v = 0.0
  for _ in range(200):
    v = SR.smooth_speed(v, 100.0, 1 / 60)
    assert v <= 100.0
  assert v > 99.0


def test_smooth_drops_toward_lower_target():
  v = 100.0
  for _ in range(100):
    v = SR.smooth_speed(v, 20.0, 1 / 60)
  assert 20.0 <= v < 100.0


# ------------------------------------------------------------------ 颜色插值

def test_lerp_color_endpoints():
  a = _Color(0, 0, 0, 255)
  b = _Color(100, 200, 50, 255)
  assert SR.lerp_color(a, b, 0.0) == a
  assert SR.lerp_color(a, b, 1.0) == b


def test_lerp_color_midpoint():
  a = _Color(0, 0, 0, 0)
  b = _Color(100, 100, 100, 100)
  mid = SR.lerp_color(a, b, 0.5)
  assert mid == _Color(50, 50, 50, 50)


def test_lerp_color_clamps_t():
  a = _Color(0, 0, 0, 0)
  b = _Color(10, 10, 10, 10)
  assert SR.lerp_color(a, b, 2.0) == b
  assert SR.lerp_color(a, b, -1.0) == a


# ------------------------------------------------------------------ 文本

def test_speed_text_rounds():
  assert SR.speed_text(64.4) == "64"
  assert SR.speed_text(64.6) == "65"


def test_speed_text_negative_is_zero():
  assert SR.speed_text(-3.0) == "0"


# ------------------------------------------------------------------ SpeedRing 状态

def test_ring_starts_at_zero():
  r = SR.SpeedRing()
  assert r.speed == 0.0
  assert r.progress == 0.0


def test_ring_update_moves_and_progress_follows():
  r = SR.SpeedRing(max_kmh=100.0)
  for _ in range(300):
    r.update(50.0, 1 / 60)
  assert abs(r.speed - 50.0) < 1.0
  assert abs(r.progress - 0.5) < 0.02


def test_ring_reset():
  r = SR.SpeedRing()
  r.reset(80.0)
  assert r.speed == 80.0


# ------------------------------------------------------------------ 圆角计算

def test_roundness_square():
  # 100x100、半径 24 -> 24/(50) = 0.48
  assert abs(GP.roundness_for(_Rect(0, 0, 100, 100), 24) - 0.48) < 1e-9


def test_roundness_uses_short_side():
  # 400x100 的扁卡片，半径 24 相对短边 -> 同样是 0.48
  assert abs(GP.roundness_for(_Rect(0, 0, 400, 100), 24) - 0.48) < 1e-9


def test_roundness_clamped_to_one():
  assert GP.roundness_for(_Rect(0, 0, 40, 40), 100) == 1.0


def test_roundness_zero_size_safe():
  assert GP.roundness_for(_Rect(0, 0, 0, 0), 24) == 0.0


# ------------------------------------------------------------------ 内容区

def test_content_rect_insets_padding():
  r = GP.content_rect(_Rect(10, 20, 200, 100), padding=16)
  assert (r.x, r.y, r.width, r.height) == (26, 36, 168, 68)


def test_content_rect_never_negative():
  r = GP.content_rect(_Rect(0, 0, 20, 20), padding=16)
  assert r.width == 0
  assert r.height == 0


# ------------------------------------------------------------------ 行车页布局

def test_hud_ring_stays_on_screen():
  rect = _Rect(0, 0, 2160, 1080)
  center, radius = SR.hud_ring_geometry(rect)
  assert center.x - radius >= 0
  assert center.y - radius >= 0
  assert center.x + radius <= rect.width
  assert center.y + radius <= rect.height


def test_hud_ring_is_anchored_bottom_right():
  rect = _Rect(0, 0, 2160, 1080)
  center, radius = SR.hud_ring_geometry(rect)
  margin = rect.height * 0.045
  assert abs((rect.width - (center.x + radius)) - margin) < 1e-6
  assert abs((rect.height - (center.y + radius)) - margin) < 1e-6


def test_hud_ring_scales_with_height():
  _, r540 = SR.hud_ring_geometry(_Rect(0, 0, 1080, 540))
  _, r1080 = SR.hud_ring_geometry(_Rect(0, 0, 2160, 1080))
  assert abs(r1080 - 2 * r540) < 1e-6


def main():
  tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
  failed = 0
  for name, fn in tests:
    try:
      fn()
      print(f"ok   {name}")
    except AssertionError as e:
      failed += 1
      print(f"FAIL {name}: {e}")
  print(f"\n{len(tests) - failed}/{len(tests)} passed")
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
