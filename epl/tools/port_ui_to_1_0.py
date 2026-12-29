"""把 EasyPilot 的 UI 源码从 0.10.3 迁到 openpilot 1.0 的规则上。

1.0 的两处差异：
1. raylib 绑定从 `pyray` 换成 `raylib_nb`（1.0 全树无 pyray 残留）
2. list_view 的 `simple_item` 改名为 `text_item`，且新增必填的 value 参数

用法：python tools/port_ui_to_1_0.py [--check]
"""
import os
import sys

UI_DIR = r"H:\Openpilot\EasyPilot\src\features\ui"


def patch_raylib(path: str, check_only: bool) -> str:
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if "import raylib_nb as rl" in src:
        return "already"
    if "import pyray as rl" not in src:
        return "no-op"
    out = src.replace("import pyray as rl", "import raylib_nb as rl")
    if not check_only:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(out)
    return "patched"


def patch_assist(path: str, check_only: bool) -> str:
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if "text_item" in src and "simple_item" not in src:
        return "already"
    if "simple_item" not in src:
        return "no-op"

    out = src.replace(
        "from openpilot.system.ui.widgets.list_view import button_item, multiple_button_item, simple_item, toggle_item",
        "from openpilot.system.ui.widgets.list_view import button_item, multiple_button_item, text_item, toggle_item",
    )
    # 0.10.3: simple_item(title) 只画一行文本
    # 1.0:    text_item(title, value) 左边标题、右边取值，语义正好对上
    out = out.replace(
        'self._status = simple_item(lambda: self._status_text or tr("暂无待上传日志"))',
        'self._status = text_item(tr("日志状态"), lambda: self._status_text or tr("暂无待上传日志"))',
    )
    if "simple_item" in out:
        return "PARTIAL"
    if not check_only:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(out)
    return "patched"


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    for name in ("epl_theme.py", "onroad_chip.py", "assist.py"):
        path = os.path.join(UI_DIR, name)
        status = patch_raylib(path, check_only)
        extra = ""
        if name == "assist.py":
            extra = " text_item=" + patch_assist(path, check_only)
        print(f"{name:<16} raylib={status}{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
