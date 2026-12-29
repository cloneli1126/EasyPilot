"""用桩把「辅助」面板构造 + 渲染一帧走一遍。

本机没有 raylib、没有屏幕，真跑 UI 不可能；但参数名写错、Action 方法不存在这类
问题只在运行期暴露，静态看代码看不出来。所以这里把 ListItem/Scroller 的真实实现
留下，只把 pyray、Params、gui_app、gettext 换成桩，用来抓构造和交互回调的 TypeError。

用法：
  python tools/ui_smoke.py [--tree TREE路径]

不做的事：不验证像素、不验证布局尺寸、不碰真 Params。
"""
import argparse
import importlib.util
import os
import sys
import types

TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class Vec:
  def __init__(self, x=0, y=0):
    self.x, self.y = float(x), float(y)


class Rect:
  def __init__(self, x=0, y=0, w=0, h=0):
    self.x, self.y, self.width, self.height = float(x), float(y), float(w), float(h)


class Color:
  def __init__(self, r=255, g=255, b=255, a=255):
    self.r, self.g, self.b, self.a = r, g, b, a


class Texture:
  width = height = 100
  id = 1


VECTOR_FUNCS = {"get_mouse_position", "measure_text_ex", "get_window_scale_dpi", "get_mouse_wheel_move_v"}
RECT_FUNCS = {"get_collision_rec", "get_render_texture_source"}


def _call(name):
  if name in ("get_screen_width", "get_render_width"):
    return lambda *a, **k: 2160
  if name in ("get_screen_height", "get_render_height"):
    return lambda *a, **k: 1080
  if name == "get_time":
    return lambda *a, **k: 0.0
  if name == "load_texture":
    return lambda *a, **k: Texture()
  if name in ("gen_texture", "rres_texture_id"):
    return lambda *a, **k: 1
  if name == "measure_text":
    return lambda *a, **k: 12
  if name in VECTOR_FUNCS:
    return lambda *a, **k: Vec()
  if name in RECT_FUNCS:
    return lambda *a, **k: Rect()
  if name == "check_collision_point_rec":
    return lambda *a, **k: False
  if name == "check_collision_recs":
    return lambda *a, **k: False
  return lambda *a, **k: 0


class _Namespace:
  """raylib 里的类型/枚举：属性随便取，给个整数，且可调用。"""

  def __call__(self, *a, **k):
    return 0

  def __getattr__(self, name):
    if name.startswith("__"):
      raise AttributeError(name)
    return 0


class PyrayStub(types.ModuleType):
  def __getattr__(self, name):
    if name.startswith("__"):
      raise AttributeError(name)
    if name.isupper():
      return Color()
    # 首字母大写的都是类型/枚举（Rectangle、GuiTextAlignment…），小写的是函数
    if name[0].isupper():
      return _Namespace()
    return _call(name)


def install_stubs(tree):
  # 树里的 openpilot/{common,selfdrive,system} 是 Windows 软链接文件，WSL 下解不开。
  # 直接把 openpilot 当成以树根为 __path__ 的包，导入路径就通顺了。
  pkg = types.ModuleType("openpilot")
  pkg.__path__ = [tree]
  sys.modules["openpilot"] = pkg

  pr = PyrayStub("pyray")
  pr.Rectangle, pr.Vector2, pr.Color = Rect, Vec, Color
  for c in ("WHITE", "BLACK", "GRAY", "RED", "GREEN", "YELLOW", "TRANSPARENT", "BLANK"):
    setattr(pr, c, Color())
  class _MB:
    MOUSE_BUTTON_LEFT = 0
    MOUSE_BUTTON_RIGHT = 1
    MOUSE_BUTTON_MIDDLE = 2
    MOUSE_BUTTON_BACK = 3
  pr.MouseButton = _MB
  class _Keyboard:
    pass
  pr.KeyboardKey = _Keyboard
  sys.modules["pyray"] = pr

  # multilang：只保留 tr 的"原样返回"语义
  ml = types.ModuleType("openpilot.system.ui.lib.multilang")
  ml.tr = lambda s: s
  ml.tr_noop = lambda s: s
  sys.modules["openpilot.system.ui.lib.multilang"] = ml

  # gui_app：只提供 font()/texture()/set_modal_overlay()
  import openpilot.system.ui.lib  # noqa: F401  确保包可导入
  app = types.ModuleType("openpilot.system.ui.lib.application")

  class _GuiApp:
    def __init__(self):
      self.mouse_events = []

    def font(self, weight=None):
      return object()

    def texture(self, path, w=None, h=None):
      return Texture()

    def set_modal_overlay(self, dlg, callback=None):
      pass

    def is_onroad(self):
      return False

  app.gui_app = _GuiApp()
  app.FontWeight = types.SimpleNamespace(THIN=0, LIGHT=1, NORMAL=2, MEDIUM=3, BOLD=4)
  app.MousePos = Vec
  app.MouseEvent = Vec
  app.MAX_TOUCH_SLOTS = 10
  app.FONT_SCALE = 1.0
  app.DEFAULT_TEXT_SIZE = 40
  app.DEFAULT_TEXT_COLOR = Color()
  app.SCALE = 1.0
  app.BIG_UI = False
  sys.modules["openpilot.system.ui.lib.application"] = app

  # text_measure
  tm = types.ModuleType("openpilot.system.ui.lib.text_measure")
  tm.measure_text_cached = lambda font, text, size: Vec(10, 10)
  sys.modules["openpilot.system.ui.lib.text_measure"] = tm

  # emoji：真实实现要 PIL + 字体文件，与面板逻辑无关
  em = types.ModuleType("openpilot.system.ui.lib.emoji")
  em.find_emoji = lambda s: []
  em.emoji_tex = lambda *a, **k: Texture()
  sys.modules["openpilot.system.ui.lib.emoji"] = em

  # scroll_panel：手势/惯性，桩掉不影响控件构造
  sp = types.ModuleType("openpilot.system.ui.lib.scroll_panel")

  class _GuiScrollPanel:
    def __init__(self, *a, **k):
      self.scroll_offset = 0
      self.scroll_panel = self

    def update(self, *a, **k):
      return 0

    def render(self, *a, **k):
      return 0

    def set_offset(self, v):
      pass

    def is_touch_valid(self):
      return False

  sp.GuiScrollPanel = _GuiScrollPanel
  sys.modules["openpilot.system.ui.lib.scroll_panel"] = sp

  # wrap_text / utils / filter：纯工具
  wt = types.ModuleType("openpilot.system.ui.lib.wrap_text")
  wt.wrap_text = lambda font, text, size, width: [text]
  sys.modules["openpilot.system.ui.lib.wrap_text"] = wt

  ut = types.ModuleType("openpilot.system.ui.lib.utils")

  class _GuiStyleContext:
    def __init__(self, *a, **k):
      pass

    def __enter__(self):
      return self

    def __exit__(self, *a):
      return False

  ut.GuiStyleContext = _GuiStyleContext
  sys.modules["openpilot.system.ui.lib.utils"] = ut

  fs = types.ModuleType("openpilot.common.filter_simple")

  class _F:
    def __init__(self, *a, **k):
      self.x = 0.0

    def update(self, v):
      self.x = v
      return v

    def reset(self, *a):
      pass

  fs.FirstOrderFilter = fs.BounceFilter = _F
  sys.modules["openpilot.common.filter_simple"] = fs

  # Params：内存字典版本
  pm = types.ModuleType("openpilot.common.params")

  class UnknownKeyName(Exception):
    pass

  class Params:
    _store = {}

    def __init__(self, *_a, **_k):
      pass

    def get(self, key, return_default=False):
      v = Params._store.get(key)
      if v is None:
        return b"0"
      return v.encode() if isinstance(v, str) else v

    def get_bool(self, key):
      return bool(int(Params._store.get(key, "0") or 0))

    def put(self, key, val):
      Params._store[key] = str(val)

    def put_bool(self, key, val):
      Params._store[key] = "1" if val else "0"

    def remove(self, key):
      Params._store.pop(key, None)

  pm.Params, pm.UnknownKeyName = Params, UnknownKeyName
  sys.modules["openpilot.common.params"] = pm

  # ui_state
  us = types.ModuleType("openpilot.selfdrive.ui.ui_state")

  class _UiState:
    CP = None
    engaged = False
    started = False
    sm = {}
    personality = 0
    has_longitudinal_control = False

    def update_params(self):
      pass

    def add_engaged_transition_callback(self, cb):
      pass

  us.ui_state = _UiState()
  sys.modules["openpilot.selfdrive.ui.ui_state"] = us


def load_assist(tree):
  path = f"{tree}/selfdrive/ui/layouts/settings/assist.py"
  spec = importlib.util.spec_from_file_location("assist_under_test", path)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def load_chip(tree):
  path = f"{tree}/selfdrive/ui/onroad/epl_chip.py"
  spec = importlib.util.spec_from_file_location("chip_under_test", path)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def check_chips(tree):
  """角标渲染器：给两种真状态各渲染一帧，确认读字段的路径没写错。"""
  from types import SimpleNamespace as NS
  st = sys.modules["openpilot.selfdrive.ui.ui_state"].ui_state
  chip_mod = load_chip(tree)

  st.sm = {
    "selfdriveState": NS(active=False),
    "carControl": NS(latActive=True),
    "modelV2": NS(meta=NS(laneChangeState="laneChangeStarting", laneChangeDirection="left")),
    "carState": NS(leftBlinker=True, rightBlinker=False, leftBlindspot=False, rightBlindspot=False),
  }
  chip = chip_mod.EplChipRenderer()
  chip.render(Rect(0, 0, 2160, 1080))
  busy = [c["key"] for c in chip._chips]
  assert busy == ["lat_only", "changing"], busy

  # 什么都没发生：不能画，也不能抛
  st.sm = {
    "selfdriveState": NS(active=False),
    "carControl": NS(latActive=False),
    "modelV2": NS(meta=NS(laneChangeState="off", laneChangeDirection="none")),
    "carState": NS(leftBlinker=False, rightBlinker=False, leftBlindspot=False, rightBlindspot=False),
  }
  chip.render(Rect(0, 0, 2160, 1080))
  assert chip._chips == [], chip._chips

  # 消息缺失（未启动）：KeyError 要被吃掉
  st.sm = {}
  chip.render(Rect(0, 0, 2160, 1080))
  assert chip._chips == []

  print("chips:", busy, "| empty + missing-message paths ok")


def main():
  ap = argparse.ArgumentParser(description="桩环境下构造并渲染 EasyPilot 辅助设置页")
  ap.add_argument("--tree", default=TREE)
  args = ap.parse_args()

  sys.path.insert(0, args.tree)
  install_stubs(args.tree)

  mod = load_assist(args.tree)
  layout = mod.AssistLayout()

  # 一帧：覆盖 Scroller/ListItem/Action 的全部 render 路径
  layout.render(Rect(0, 0, 1660, 1080))
  layout.show_event()

  # 交互回调：模拟用户逐项切换
  layout._on_mads(True)
  layout._on_mads_main(True)
  layout._on_mads_uem(True)
  layout._on_mads_lat_only(True)
  layout._on_brake_mode(2)
  layout._on_alc(True)
  layout._on_alc_delay(4)
  layout._on_alc_edge(True)
  layout._on_alc_bs_wait(2)
  layout._on_alc(False)
  layout._on_pause_lat(True)
  layout._on_pause_lat(False)
  layout._on_log(True)
  layout._on_upload()
  layout._update_state()
  layout.render(Rect(0, 0, 1660, 1080))

  from openpilot.common.params import Params
  print("params:", {k: v for k, v in sorted(Params._store.items())})
  print("status:", layout._status_text)

  check_chips(args.tree)
  print("SMOKE-OK")


if __name__ == "__main__":
  main()
