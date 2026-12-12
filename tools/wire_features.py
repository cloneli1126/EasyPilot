"""Wire EasyPilot feature modules into an openpilot/opendbc source tree.

Usage:
    python tools/wire_features.py <path-to-openpilot-tree> [--check]

What it does (idempotent -- safe to re-run):

1. copies ``src/features/auto_lane_change/auto_lane_change.py`` into
   ``<tree>/selfdrive/controls/lib/``
2. patches ``selfdrive/controls/lib/desire_helper.py`` so DesireHelper can
   start a lane change on blinker-only input (``auto_start``), leaving stock
   nudge behaviour intact when the feature is off
3. registers ``AutoLaneChangeEnabled`` / ``AutoLaneChangeDelayMs`` in
   ``common/params_keys.h``

``--check`` only reports whether the tree is already wired, exits 1 if not.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
FEATURE_DIR = os.path.join(REPO, "src", "features", "auto_lane_change")

MARK_IMPORT = "from openpilot.selfdrive.controls.lib.auto_lane_change import"
MARK_ID = "self.auto_lane_change = AutoLaneChange.make_from_params()"
MARK_TICK = "auto_start = self.auto_lane_change.update("
MARK_PARAM_A = '"AutoLaneChangeDelayMs"'
MARK_PARAM_B = '"AutoLaneChangeEnabled"'


def read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def patch_desire_helper(path: str, check_only: bool = False) -> str:
    src = read(path)
    if MARK_TICK in src and MARK_IMPORT in src and MARK_ID in src:
        return "already wired"

    out = src

    # 1) import next to the other openpilot imports
    anchor = "from openpilot.common.realtime import DT_MDL"
    if MARK_IMPORT not in out:
        if anchor not in out:
            raise SystemExit("desire_helper.py: import anchor not found (tree layout changed?)")
        out = out.replace(anchor, anchor + "\n" + MARK_IMPORT +
                          " DIR_LEFT, DIR_RIGHT, AutoLaneChange", 1)

    # 2) instantiate the controller
    if MARK_ID not in out:
        anchor = "    self.desire = log.Desire.none"
        if anchor not in out:
            raise SystemExit("desire_helper.py: __init__ anchor not found")
        out = out.replace(anchor, anchor + "\n" + "    " + MARK_ID, 1)

    # 3) feed it inside LaneChangeState.preLaneChange and let it start the change
    if MARK_TICK not in out:
        anchor = "        if not one_blinker or below_lane_change_speed:"
        if anchor not in out:
            raise SystemExit("desire_helper.py: preLaneChange anchor not found")
        tick = (
            "        _dir = DIR_LEFT if self.lane_change_direction == LaneChangeDirection.left else \\\n"
            "          (DIR_RIGHT if self.lane_change_direction == LaneChangeDirection.right else 0)\n"
            "        auto_start = self.auto_lane_change.update(\n"
            "          DT_MDL,\n"
            "          one_blinker=one_blinker,\n"
            "          direction=_dir,\n"
            "          blindspot=blindspot_detected,\n"
            "          steering_torque=carstate.steeringTorque,\n"
            "          v_ego=v_ego,\n"
            "          min_speed=LANE_CHANGE_SPEED_MIN,\n"
            "        )\n"
        )
        out = out.replace(anchor, tick + anchor, 1)

    old_gate = "        elif torque_applied and not blindspot_detected:"
    if old_gate in out:
        out = out.replace(old_gate,
                          "        elif (torque_applied or auto_start) and not blindspot_detected:", 1)
    elif "elif (torque_applied or auto_start) and not blindspot_detected:" not in out:
        raise SystemExit("desire_helper.py: start gate anchor not found")

    if not check_only:
        write(path, out)
    return "patched"


def patch_params_keys(path: str, check_only: bool = False) -> str:
    src = read(path)
    if MARK_PARAM_A in src and MARK_PARAM_B in src:
        return "already wired"
    anchor = '    {"BootCount", {PERSISTENT, INT}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: BootCount anchor not found")
    block = ('    {"AutoLaneChangeDelayMs", {PERSISTENT, INT}},\n'
             '    {"AutoLaneChangeEnabled", {PERSISTENT, BOOL}},\n')
    out = src.replace(anchor, block + anchor, 1)
    if not check_only:
        write(path, out)
    return "patched"


def copy_module(tree: str, check_only: bool = False) -> str:
    src = os.path.join(FEATURE_DIR, "auto_lane_change.py")
    dst = os.path.join(tree, "selfdrive", "controls", "lib", "auto_lane_change.py")
    if os.path.exists(dst) and read(dst) == read(src):
        return "up to date"
    if not check_only:
        shutil.copyfile(src, dst)
    return "copied"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tree", help="path to an openpilot source tree")
    ap.add_argument("--check", action="store_true", help="only verify, never write")
    args = ap.parse_args()

    tree = os.path.abspath(args.tree)
    targets = {
        "desire_helper.py": os.path.join(tree, "selfdrive", "controls", "lib", "desire_helper.py"),
        "params_keys.h": os.path.join(tree, "common", "params_keys.h"),
    }
    for name, p in targets.items():
        if not os.path.exists(p):
            raise SystemExit(f"missing {name}: {p}\nnot an openpilot tree?")

    print(f"tree: {tree}")
    results = [
        ("selfdrive/controls/lib/auto_lane_change.py", copy_module(tree, args.check)),
        ("selfdrive/controls/lib/desire_helper.py", patch_desire_helper(targets["desire_helper.py"], args.check)),
        ("common/params_keys.h", patch_params_keys(targets["params_keys.h"], args.check)),
    ]
    bad = 0
    for name, status in results:
        print(f"  {status:<12} {name}")
        if args.check and status not in ("already wired", "up to date"):
            bad += 1
    if args.check:
        print("wired" if bad == 0 else "NOT wired")
        return 0 if bad == 0 else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())