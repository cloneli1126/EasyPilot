#!/usr/bin/env python3
"""Generate the official-openpilot flavour of the BYD package.

Our working package in `src/byd-port` targets **sunnypilot/opendbc** (c7126f8), which adds
`CP_SP` plumbing this fork needs:

    CarState.__init__(self, CP, CP_SP)          -> update() returns (CS, CS_SP)
    CarController.__init__(self, dbc_names, CP, CP_SP) -> update(CC, CC_SP, CS, now_nanos)
    RadarInterface.__init__(self, CP, CP_SP)

Official openpilot v0.11.2 (6939d172) pins commaai/opendbc b3bd79a6, whose BYD brand carries
no CP_SP at all:

    CarState.__init__(self, CP)                 -> update() returns CS
    CarController.__init__(self, dbc_names, CP) -> update(CC, CS, now_nanos)
    safety header:  opendbc/safety/declarations.h   (not safety_declarations.h)

This script does that mechanical strip and nothing else, so the two flavours never drift:
edit `src/byd-port`, regenerate, and the diff stays one commit wide.

    python tools/port_to_official.py     # -> src/byd-official/
"""
from __future__ import annotations

import pathlib
import re
import shutil

REPO = pathlib.Path(__file__).resolve().parents[1]
SRC = REPO / "src/byd-port/files"
OUT = REPO / "src/byd-official/files"

# which upstream the safety header is generated for: "0.10" (default, our baseline) or "0.11"
FLAVOUR = "0.10"

PY_RULES = [
    # signatures: drop the CP_SP / CC_SP parameters
    (r"def __init__\(self, dbc_names, CP, CP_SP\):", "def __init__(self, dbc_names, CP):"),
    (r"super\(\).__init__\(dbc_names, CP, CP_SP\)", "super().__init__(dbc_names, CP)"),
    (r"def __init__\(self, CP, CP_SP\):", "def __init__(self, CP):"),
    (r"super\(\).__init__\(CP, CP_SP\)", "super().__init__(CP)"),
    (r"def update\(self, CC, CC_SP, CS, now_nanos\)", "def update(self, CC, CS, now_nanos)"),
    (r"def get_can_parsers\(CP, CP_SP\)", "def get_can_parsers(CP)"),
    # the second struct only exists to feed sunnypilot widgets
    (r"\n\s*ret_sp = structs\.CarStateSP\(\)", ""),
    (r"return ret, ret_sp", "return ret"),
]

H_RULES = [
    (r'#include "opendbc/safety/safety_declarations\.h"', '#include "opendbc/safety/declarations.h"'),
    # upstream spells the macro SAFETY_UNUSED (opendbc/safety/helpers.h)
    (r"\bUNUSED\(param\)", "SAFETY_UNUSED(param)"),
]

# opendbc 0.10.x only has GET_BIT; message fields are accessed directly.
# (GET_BUS/GET_ADDR/GET_BYTE arrived with 0.11's CANPacket helpers)
H_RULES_010 = [
    (r"GET_BUS\(([^)]+)\)", r"(\1)->bus"),
    (r"GET_ADDR\(([^)]+)\)", r"(\1)->addr"),
    (r"GET_BYTE\(([^,]+),\s*([^)]+)\)", r"(\1)->data[\2]"),
]

LEFTOVERS = re.compile(r"CP_SP|CC_SP|ret_sp|CarStateSP|CarParamsSP")


def convert_py(text: str) -> str:
    for pattern, repl in PY_RULES:
        text = re.sub(pattern, repl, text)
    return text


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)

    (OUT / "opendbc/car/byd").mkdir(parents=True)
    (OUT / "opendbc/dbc").mkdir(parents=True)
    (OUT / "opendbc/safety/modes").mkdir(parents=True)

    py_files = sorted((SRC / "opendbc/car/byd").glob("*.py"))
    # 8 个核心文件（interface/carstate/carcontroller/values/...）+ 纯逻辑小模块（如 speed_limit.py）
    if len(py_files) < 8:
        raise SystemExit(f"expected at least 8 byd python files, found {len(py_files)}")

    warnings = []
    for f in py_files:
        text = convert_py(f.read_text(encoding="utf-8"))
        (OUT / "opendbc/car/byd" / f.name).write_text(text, encoding="utf-8", newline="\n")
        for i, line in enumerate(text.splitlines(), 1):
            if LEFTOVERS.search(line):
                warnings.append(f"{f.name}:{i}: {line.strip()}")

    dbc_src = SRC / "opendbc/dbc"
    for dbc in dbc_src.glob("*.dbc"):
        shutil.copy2(dbc, OUT / "opendbc/dbc" / dbc.name)

    h_src = SRC / "opendbc/safety/modes/byd.h"
    h_text = h_src.read_text(encoding="utf-8")
    for pattern, repl in H_RULES:
        h_text = re.sub(pattern, repl, h_text)
    if FLAVOUR == "0.10":
        for pattern, repl in H_RULES_010:
            h_text = re.sub(pattern, repl, h_text)
    (OUT / "opendbc/safety/modes/byd.h").write_text(h_text, encoding="utf-8", newline="\n")

    print(f"wrote {len(py_files)} py + {len(list(dbc_src.glob('*.dbc')))} dbc + safety header -> {OUT.relative_to(REPO)}")
    if warnings:
        print("\n!! leftovers that must be reviewed by hand:")
        for w in warnings:
            print("  ", w)
    else:
        print("no CP_SP / ret_sp leftovers")


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        if sys.argv[1] not in ("0.10", "0.11"):
            raise SystemExit("usage: port_to_official.py [0.10|0.11]")
        FLAVOUR = sys.argv[1]
    main()