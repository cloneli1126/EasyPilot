#!/usr/bin/env python3
"""Wire the BYD brand into a stock openpilot/opendbc checkout.

Verified against **openpilot v0.10.3** (opendbc 39773a98), which has no BYD at all:

  opendbc/car/values.py        brand imports + `Platform = BODY | ... | VOLKSWAGEN`
  opendbc/car/car.capnp        enum SafetyModel, highest id 34 (volkswagenMeb) -> byd @35 free
  opendbc/safety/declarations.h   #define SAFETY_XXX  NU
  opendbc/safety/safety.h      #include "opendbc/safety/modes/*.h" + safety_hook_registry[]

The script is idempotent: every step checks for its marker first, so re-running is a no-op.

    python tools/wire_opendbc.py H:\\Openpilot\\official\\opendbc-0.10.3
"""
from __future__ import annotations

import pathlib
import re
import shutil
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
BYD_SRC = REPO / "src/byd-official/files"
SAFETY_ID = 35

OVERRIDE_ROWS = """\
"BYD_HAN_DM_20" = [2.00, 2.00, 0.10]
"BYD_HAN_EV_20" = [2.00, 2.00, 0.10]
"BYD_TANG_DM" = [2.50, 2.50, 0.10]
"BYD_TANG_DMI_21" = [2.50, 2.50, 0.10]
"BYD_SONG_PLUS_DMI_21" = [2.00, 2.00, 0.10]
"BYD_SONG_PLUS_DMI_22" = [2.00, 2.00, 0.10]
"BYD_SONG_PLUS_DMI_23" = [2.00, 2.00, 0.10]
"BYD_SONG_PRO_DMI_22" = [2.00, 2.00, 0.10]
"BYD_QIN_PLUS_DMI_23" = [2.00, 2.00, 0.10]
"BYD_YUAN_PLUS_DMI_22" = [2.00, 2.00, 0.10]
"""


def read(p: pathlib.Path) -> str:
    return p.read_text(encoding="utf-8")


def write(p: pathlib.Path, text: str) -> None:
    p.write_text(text, encoding="utf-8", newline="\n")


def insert_after_last(text: str, pattern: str, new_line: str, label: str) -> tuple[str, bool]:
    matches = list(re.finditer(pattern, text, re.MULTILINE))
    if not matches:
        raise SystemExit(f"!! could not find anchor for {label} ({pattern})")
    if new_line.strip() in text:
        print(f"  = {label}: already present")
        return text, False
    end = matches[-1].end()
    print(f"  + {label}")
    return text[:end] + "\n" + new_line + text[end:], True


def wire(root: pathlib.Path) -> None:
    opendbc = root / "opendbc" if (root / "opendbc").is_dir() else root
    print(f"target: {opendbc}")

    # 1. the brand package itself
    dst_byd = opendbc / "car/byd"
    dst_byd.mkdir(parents=True, exist_ok=True)
    for src in sorted((BYD_SRC / "opendbc/car/byd").glob("*.py")):
        shutil.copy2(src, dst_byd / src.name)
    print(f"  + car/byd/*.py ({len(list(dst_byd.glob('*.py')))} files)")

    (opendbc / "dbc").mkdir(exist_ok=True)
    for dbc in (BYD_SRC / "opendbc/dbc").glob("*.dbc"):
        shutil.copy2(dbc, opendbc / "dbc" / dbc.name)
        print(f"  + dbc/{dbc.name}")

    shutil.copy2(BYD_SRC / "opendbc/safety/modes/byd.h", opendbc / "safety/modes/byd.h")
    print("  + safety/modes/byd.h")

    # 2. mode id
    decl = opendbc / "safety/declarations.h"
    text = read(decl)
    text, changed = insert_after_last(
        text, r"^#define SAFETY_[A-Z0-9_]+ \d+U$", f"#define SAFETY_BYD {SAFETY_ID}U  // BYD (Torque)", "declarations.h")
    if changed:
        write(decl, text)

    # 3. safety.h include + registry
    safety_h = opendbc / "safety/safety.h"
    text = read(safety_h)
    text, changed = insert_after_last(
        text, r'^#include "opendbc/safety/modes/[a-z_0-9]+\.h"$',
        '#include "opendbc/safety/modes/byd.h"', "safety.h include")
    if changed:
        write(safety_h, text)

    text = read(safety_h)
    if "{SAFETY_BYD, &byd_hooks}" in text:
        print("  = safety.h registry: already present")
    else:
        anchor = text.index("const safety_hook_config safety_hook_registry[] = {")
        close = text.index("\n  };", anchor)
        text = text[:close] + f"\n    {{SAFETY_BYD, &byd_hooks}}," + text[close:]
        print("  + safety.h registry")
        write(safety_h, text)

    # 4. brand registration
    values = opendbc / "car/values.py"
    text = read(values)
    if "import CAR as BYD" not in text:
        text = text.replace(
            "from opendbc.car.body.values import CAR as BODY",
            "from opendbc.car.body.values import CAR as BODY\nfrom opendbc.car.byd.values import CAR as BYD", 1)
        text = re.sub(r"^Platform = BODY", "Platform = BODY | BYD", text, count=1, flags=re.MULTILINE)
        print("  + car/values.py import + Platform union")
        write(values, text)
    else:
        print("  = car/values.py: already present")

    # 5. capnp enum member
    capnp = opendbc / "car/car.capnp"
    text = read(capnp)
    if re.search(r"^\s*byd @", text, re.MULTILINE):
        print("  = car.capnp: already present")
    else:
        anchor = text.index("enum SafetyModel {")
        close = text.index("\n  }", anchor)
        text = text[:close] + f"\n    byd @{SAFETY_ID};" + text[close:]
        print("  + car.capnp SafetyModel.byd")
        write(capnp, text)

    # 6. torque overrides
    override = opendbc / "car/torque_data/override.toml"
    if override.exists():
        text = read(override)
        if '"BYD_TANG_DMI_21" =' in text:
            print("  = override.toml BYD rows: already present")
        else:
            write(override, text.rstrip("\n") + "\n\n" + OVERRIDE_ROWS)
            print("  + override.toml BYD rows")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    root = pathlib.Path(sys.argv[1]).resolve()
    if not (root / "opendbc").is_dir() and not (root / "car").is_dir():
        raise SystemExit(f"{root} does not look like an opendbc checkout")
    wire(root)
    print("done")


if __name__ == "__main__":
    main()