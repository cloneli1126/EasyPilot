"""Scroller 分组布局（layout_rows）的纯逻辑测试。

从 1.0 树加载 scroller_tici.py，stub 掉 raylib 与相邻模块，只验排布与分组边界。
不构造 Scroller（它依赖 GuiScrollPanel 的 C 绑定），只调 layout_rows。

用法：
  python tools/scroller_group_test.py --tree /mnt/h/Openpilot/official/openpilot-1.0
"""

import argparse
import importlib.util
import os
import sys
import types

DEFAULT_TREE = os.environ.get("EP_TREE", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def install_stubs():
    rl = types.ModuleType("raylib_nb")

    class Color:
        def __init__(self, r, g, b, a=255):
            self.r, self.g, self.b, self.a = r, g, b, a

    rl.Color = Color
    rl.Rectangle = lambda x, y, w, h: types.SimpleNamespace(x=x, y=y, width=w, height=h)
    rl.GRAY = Color(128, 128, 128)
    rl.draw_line = lambda *a, **k: None
    rl.begin_scissor_mode = lambda *a, **k: None
    rl.end_scissor_mode = lambda *a, **k: None
    sys.modules["raylib_nb"] = rl
    sys.modules["pyray"] = rl  # 0.10.x 树导入 pyray

    for pkg in ("openpilot", "openpilot.selfdrive", "openpilot.selfdrive.ui",
                "openpilot.selfdrive.ui.layouts", "openpilot.system",
                "openpilot.system.ui", "openpilot.system.ui.lib",
                "openpilot.system.ui.widgets"):
        sys.modules.setdefault(pkg, types.ModuleType(pkg))

    sp = types.ModuleType("openpilot.system.ui.lib.scroll_panel")

    class GuiScrollPanel:
        def update(self, *a, **k):
            return 0

        def set_offset(self, offset):
            pass

        def is_touch_valid(self):
            return True

    sp.GuiScrollPanel = GuiScrollPanel
    sys.modules["openpilot.system.ui.lib.scroll_panel"] = sp

    widgets = types.ModuleType("openpilot.system.ui.widgets")

    class Widget:
        def __init__(self):
            self.is_visible = True
            self._rect = types.SimpleNamespace(x=0, y=0, width=0, height=0)

        @property
        def rect(self):
            return self._rect

    widgets.Widget = Widget
    sys.modules["openpilot.system.ui.widgets"] = widgets

    gp = types.ModuleType("openpilot.selfdrive.ui.glass_panel")
    gp.draw_glass_panel = lambda *a, **k: None
    sys.modules["openpilot.selfdrive.ui.glass_panel"] = gp


def load_scroller(tree: str):
    path = os.path.join(tree, "openpilot", "system", "ui", "widgets", "scroller_tici.py")
    if not os.path.isfile(path):
        path = os.path.join(tree, "system", "ui", "widgets", "scroller_tici.py")  # 0.10.x
    spec = importlib.util.spec_from_file_location("scroller_tici", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scroller_tici"] = mod
    spec.loader.exec_module(mod)
    return mod


def row(height=100, visible=True):
    return types.SimpleNamespace(is_visible=visible, rect=types.SimpleNamespace(height=height))


def approx(a, b):
    return abs(a - b) < 1e-6


def run(tree: str) -> int:
    install_stubs()
    S = load_scroller(tree)
    failures = []

    # 1. 无分组：纯线性排布
    items = [row(100), row(100)]
    pos, groups = S.layout_rows(items, 100, 10, 0, set(), 40)
    if not (approx(pos[0], 100) and approx(pos[1], 210) and groups == []):
        failures.append(f"线性排布错误: {pos} groups={groups}")

    # 2. 滚动偏移整体平移
    pos, _ = S.layout_rows(items, 100, 10, -30, set(), 40)
    if not (approx(pos[0], 70) and approx(pos[1], 180)):
        failures.append(f"滚动偏移错误: {pos}")

    # 3. 分组：break 结束一组，之后多留 group_gap
    items = [row(100), row(100), row(100)]
    pos, groups = S.layout_rows(items, 0, 0, 0, {id(items[0])}, 40)
    # 第二行起多了 40 间距 → y=140；组边界 (0, 100)
    if not (approx(pos[1], 140) and approx(pos[2], 240)):
        failures.append(f"分组间距错误: {pos}")
    if groups != [(0, 100)]:
        failures.append(f"分组边界错误: {groups}")

    # 4. 两个 break → 两组
    items = [row(100), row(100), row(100)]
    pos, groups = S.layout_rows(items, 0, 0, 0, {id(items[0]), id(items[2])}, 40)
    if len(groups) != 2 or not (approx(groups[0][1], 100) and approx(groups[1][0], 140)
                                and approx(groups[1][1], 340)):
        failures.append(f"双组错误: {groups} pos={pos}")

    # 5. 分隔线不参与分组，但占高度
    sep = S.LineSeparator(1)
    sep.is_visible = True
    items = [row(100), sep, row(100)]
    pos, groups = S.layout_rows(items, 0, 0, 0, {id(items[2])}, 40)
    if not (approx(pos[2], 101) and groups == [(0, 201)]):
        failures.append(f"分隔线处理错误: pos={pos} groups={groups}")

    # 6. 不可见项占位但不参与排布与分组
    hidden = row(100, visible=False)
    items = [row(100), hidden, row(100)]
    pos, groups = S.layout_rows(items, 0, 0, 0, {id(items[2])}, 40)
    if not (approx(pos[0], 0) and approx(pos[1], 0) and approx(pos[2], 100) and groups == [(0, 200)]):
        failures.append(f"不可见项处理错误: pos={pos} groups={groups}")

    # 7. break 指向不可见项 → 该组不结束，延续到下一个 break
    hidden_break = row(100, visible=False)
    items = [row(100), hidden_break, row(100)]
    pos, groups = S.layout_rows(items, 0, 0, 0, {id(hidden_break)}, 40)
    if groups != []:
        failures.append(f"不可见 break 不应结束分组: {groups}")

    if failures:
        print("FAIL")
        for f in failures:
            print("  -", f)
        return 1
    print("PASS  7 项分组布局用例全部通过")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tree", default=DEFAULT_TREE)
    return run(parser.parse_args().tree)


if __name__ == "__main__":
    sys.exit(main())
