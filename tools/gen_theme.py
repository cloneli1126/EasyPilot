"""从 design/tokens/design_tokens.json 生成 src/features/ui/epl_theme.py。

为什么生成而不是手抄：颜色/圆角/字号在三个地方都要用（raylib 组件、HTML 预览、
文档），手抄必然漂移。预览页那边已经是 gen_preview.py 从同一份 json 生成 tokens.css，
这里补上 Python 侧，两边从此同一个真相。

坐标尺度说明：tokens 里的字号是 CSS 口径（按 1080 逻辑宽设计），实机是 2160 宽
（`GuiApplication._default_width()` 在 BIG_UI 下返回 2160），所以字号要 ×2。
圆角是绝对像素（raylib 的 roundness 是相对半径，两边都要用，这里只导出数值备用）。

用法：
  python tools/gen_theme.py               # 生成/覆盖 epl_theme.py
  python tools/gen_theme.py --check       # 只检查是否最新，不一致则退出码 1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKENS = os.path.join(REPO, "design", "tokens", "design_tokens.json")
OUT = os.path.join(REPO, "src", "features", "ui", "epl_theme.py")

UI_SCALE = 2  # tokens 是 1080 逻辑宽口径，实机 2160

RE_RGB = re.compile(r"#([0-9a-fA-F]{6})")
RE_RGBA = re.compile(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)")


def parse_color(s: str) -> tuple[int, int, int, int]:
    s = s.strip()
    m = RE_RGB.fullmatch(s)
    if m:
        v = m.group(1)
        return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16), 255
    m = RE_RGBA.fullmatch(s)
    if m:
        r, g, b = (int(round(float(m.group(i)))) for i in (1, 2, 3))
        a = float(m.group(4)) if m.group(4) is not None else 1.0
        return r, g, b, int(round(a * 255))
    raise SystemExit(f"无法解析颜色: {s!r}")


def camel(name: str) -> str:
    return re.sub(r"([A-Z])", r"_\1", name).upper()


def flatten(d: dict, prefix: str = "") -> list[tuple[str, str]]:
    out = []
    for k, v in d.items():
        if k.startswith("_") or k == "version":
            continue
        key = f"{prefix}_{camel(k)}" if prefix else camel(k)
        if isinstance(v, dict):
            out += flatten(v, key)
        elif isinstance(v, str) and (v.startswith("#") or v.startswith("rgb")):
            out.append((key, v))
    return out


def render(tokens: dict) -> str:
    lines: list[str] = [
        '"""EasyPilot 主题常量。**自动生成，别手改。**',
        "",
        f"来源：design/tokens/design_tokens.json (v{tokens.get('version', '?')}, {tokens.get('theme', '?')})",
        "重新生成：python tools/gen_theme.py",
        "",
        f"字号已按实机宽度放大 {UI_SCALE}×（tokens 按 1080 逻辑宽设计，实机 2160）。",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "try:",
        "  import raylib_nb as rl",
        "except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray",
        "  import pyray as rl",
        "",
        "",
    ]

    for key, val in flatten(tokens["color"]):
        r, g, b, a = parse_color(val)
        lines.append(f"{key} = rl.Color({r}, {g}, {b}, {a})")

    lines.append("")
    for key in ("radius", "spacing"):
        for k, v in tokens.get(key, {}).items():
            if isinstance(v, (int, float)):
                lines.append(f"{key.upper()}_{k.upper()} = {v}")

    lines.append("")
    lines.append(f"UI_SCALE = {UI_SCALE}")
    for k, v in tokens.get("typography", {}).get("size", {}).items():
        lines.append(f"FONT_{k.upper()} = {int(v) * UI_SCALE}")

    lines.append("")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="由设计 tokens 生成 raylib 主题常量")
    ap.add_argument("--check", action="store_true", help="只检查，不写文件")
    args = ap.parse_args()

    with open(TOKENS, encoding="utf-8") as f:
        tokens = json.load(f)

    text = render(tokens)

    if args.check:
        if not os.path.exists(OUT):
            print("missing epl_theme.py")
            return 1
        with open(OUT, encoding="utf-8") as f:
            if f.read() != text:
                print("out of date: run python tools/gen_theme.py")
                return 1
        print("theme up to date")
        return 0

    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    n = sum(1 for line in text.splitlines() if " = " in line and not line.startswith(" "))
    print(f"wrote {os.path.relpath(OUT, REPO)} ({n} constants)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
