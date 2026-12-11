"""design/tokens/design_tokens.json  →  design/preview/tokens.css

用法：python tools/gen_preview.py
之后直接用浏览器打开 design/preview/index.html。
"""
from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOKENS = ROOT / "design" / "tokens" / "design_tokens.json"
OUT = ROOT / "design" / "preview" / "tokens.css"

# 分组 -> (CSS 变量前缀, 单位)
MAP = {
  ("color",): ("c", ""),
  ("typography", "family"): ("font", ""),
  ("typography", "size"): ("fs", "px"),
  ("typography", "weight"): ("fw", ""),
  ("typography", "lineHeight"): ("lh", ""),
  ("motion", "duration"): ("dur", "ms"),
  ("motion", "easing"): ("ease", ""),
  ("blur", "radius"): ("blur", "px"),
  ("radius",): ("radius", "px"),
  ("spacing",): ("space", "px"),
  ("elevation",): ("shadow", ""),
}

SKIP_ROOTS = {"_note", "version", "theme", "budget"}


def kebab(s: str) -> str:
  out = []
  for ch in s:
    if ch.isupper():
      out.append("-" + ch.lower())
    else:
      out.append(ch)
  return "".join(out).strip("-")


def walk(node, path: tuple[str, ...], lines: list[str]) -> None:
  for key, val in node.items():
    if key.startswith("_"):
      continue
    p = path + (key,)
    if isinstance(val, dict):
      # 精确匹配分组，或继续下钻
      if p in MAP:
        emit(val, *MAP[p], lines)
      elif path == () and key in SKIP_ROOTS:
        continue
      else:
        walk(val, p, lines)
    else:
      continue


def emit(node: dict, prefix: str, unit: str, lines: list[str]) -> None:
  for key, val in node.items():
    if key.startswith("_") or isinstance(val, dict):
      continue
    name = f"--{prefix}-{kebab(key)}" if prefix else f"--{kebab(key)}"
    lines.append(f"  {name}: {val}{unit};")


def main() -> None:
  data = json.loads(TOKENS.read_text(encoding="utf-8"))
  lines: list[str] = [
    "/* 由 tools/gen_preview.py 自动生成，不要手改。真源：design/tokens/design_tokens.json */",
    ":root {",
  ]
  # 颜色需要单独处理（三层嵌套）
  for group, pal in data["color"].items():
    for key, val in pal.items():
      lines.append(f"  --c-{kebab(group)}-{kebab(key)}: {val};")
  for root in ("typography", "motion", "blur", "radius", "spacing", "elevation"):
    walk({root: data[root]}, (), lines)
  lines.append("}")
  OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
  print(f"wrote {OUT.relative_to(ROOT)} ({len(lines) - 2} vars)")


if __name__ == "__main__":
  main()