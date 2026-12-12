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
import re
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
    # universal newlines: patched trees are Windows checkouts (CRLF), but every
    # anchor below is written with plain \n, so normalise on the way in
    with io.open(path, "r", encoding="utf-8") as f:
        return f.read()


def _uses_crlf(path: str) -> bool:
    with io.open(path, "rb") as f:
        return b"\r\n" in f.read(8192)


def write(path: str, text: str) -> None:
    newline = "\r\n" if _uses_crlf(path) else "\n"
    with io.open(path, "w", encoding="utf-8", newline=newline) as f:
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


MARK_MADS_IMPORT = "from openpilot.selfdrive.controls.lib.mads_bridge import BridgeSignals, MadsBridge"
MARK_MADS_TICK = "_mads_update("
MARK_PARAM_C = '"Mads"'
MARK_PARAM_D = '"MadsSteeringModeOnBrake"'

MADS_SRC = os.path.join(REPO, "src", "features", "mads")


# first line of the stock latActive statement, used to undo an older wiring
PRISTINE_LAT_FIRST = ("    CC.latActive = self.sm['selfdriveState'].active and not CS.steerFaultTemporary "
                      "and not CS.steerFaultPermanent and \\")
MADS_LAT_LINE = "    mads_lat_active = self._mads_update(CS)\n"
OLD_LAT_MARKERS = ("or mads_lat_active) and", "else mads_lat_active) and")


def _normalize_mads(text: str) -> str:
    """Strip a previous wiring so the patch can be re-applied after it changes.

    Older EasyPilot builds used `active or mads_lat_active`, which forced latActive
    True for as long as ACC was engaged; the current wiring lets MADS be the
    authority. Rewiring an already-patched tree has to undo the old form first.
    """
    start = text.find("  def _mads_update(self, CS)")
    if start != -1:
        end = text.find("\n  def update(self):", start)
        if end == -1:
            raise SystemExit("controlsd.py: cannot find the end of _mads_update")
        text = text[:start] + text[end + 1:]

    text = text.replace(MADS_LAT_LINE, "")

    # the brake policy default changed from PAUSE(1) to REMAIN_ACTIVE(0) once the
    # option was chosen; rewrite the cached tuple so an older tree catches up
    text = re.sub(r"    self\._mads_params = \(False, [^)]*\)[^\n]*\n", "", text)
    text = text.replace("    self._mads_tick = 0",
                        "    self._mads_params = (False, 0, False)   # (Mads, 刹车策略, MadsLatOnly)\n"
                        "    self._mads_tick = 0")

    for marker in OLD_LAT_MARKERS:
        i = text.find(marker)
        if i != -1:
            line_start = text.rfind("\n", 0, i) + 1
            line_end = text.find("\n", i)
            text = text[:line_start] + PRISTINE_LAT_FIRST + text[line_end:]
            break
    return text


def copy_mads(tree: str, check_only: bool = False) -> list[str]:
    """Copy mads.py + bridge.py into selfdrive/controls/lib (bridge as mads_bridge.py)."""
    out = []
    for src_name, dst_name in (("mads.py", "mads.py"), ("bridge.py", "mads_bridge.py")):
        src = os.path.join(MADS_SRC, src_name)
        dst = os.path.join(tree, "selfdrive", "controls", "lib", dst_name)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   selfdrive/controls/lib/{dst_name}")
            continue
        if not check_only:
            shutil.copyfile(src, dst)
        out.append(f"copied       selfdrive/controls/lib/{dst_name}")
    return out


def patch_controlsd(path: str, check_only: bool = False) -> str:
    src = read(path)
    if ("else mads_lat_active) and" in src and MARK_MADS_TICK in src
            and MARK_MADS_IMPORT in src and "MadsLatOnly" in src):
        return "already wired"

    out = _normalize_mads(src)

    # 1) import next to the other control lib imports
    if MARK_MADS_IMPORT not in out:
        anchor = "from openpilot.selfdrive.controls.lib.longcontrol import LongControl"
        if anchor not in out:
            raise SystemExit("controlsd.py: import anchor not found")
        out = out.replace(anchor, anchor + "\n" + MARK_MADS_IMPORT, 1)

    # 2) instantiate in __init__ (right after CarParams are known)
    anchor = '    cloudlog.info("controlsd got CarParams")'
    if "self.mads = MadsBridge()" not in out:
        if anchor not in out:
            raise SystemExit("controlsd.py: __init__ anchor not found")
        out = out.replace(anchor, anchor + "\n"
                          "    self.mads = MadsBridge()\n"
                          "    self._mads_params = (False, 0, False)   # (Mads, 刹车策略, MadsLatOnly)\n"
                          "    self._mads_tick = 0", 1)

    # 3) make MADS the authority on latActive, but only while the param is on
    old = ("    CC.latActive = self.sm['selfdriveState'].active and not CS.steerFaultTemporary "
           "and not CS.steerFaultPermanent and \\\n"
           "                   (not standstill or self.CP.steerAtStandstill)")
    new = ("    mads_lat_active = self._mads_update(CS)\n"
           "    # Mads param off -> _mads_update returns None -> stock expression, byte for byte.\n"
           "    # Mads param on  -> MADS governs lateral, otherwise `active or ...` would force\n"
           "    # latActive True for as long as ACC is engaged and no MADS state could ever end it.\n"
           "    CC.latActive = (self.sm['selfdriveState'].active if mads_lat_active is None "
           "else mads_lat_active) and not CS.steerFaultTemporary and not CS.steerFaultPermanent and \\\n"
           "                   (not standstill or self.CP.steerAtStandstill)")
    if old in out:
        out = out.replace(old, new, 1)
    elif "mads_lat_active = self._mads_update(CS)" not in out:
        raise SystemExit("controlsd.py: latActive anchor not found")

    # 4) the bridge method, placed just before update()
    if "def _mads_update(self, CS)" not in out:
        anchor = "  def update(self):"
        if anchor not in out:
            raise SystemExit("controlsd.py: update() anchor not found")
        method = (
            "  def _mads_update(self, CS) -> bool | None:\n"
            '    """Feed one MADS tick.\n'
            "\n"
            "    Returns None when the `Mads` param is off, which means \"no opinion,\n"
            "    use the stock latActive expression\". Otherwise it returns whether MADS\n"
            "    wants lateral active right now.\n"
            '    """\n'
            "    self._mads_tick += 1\n"
            "    if self._mads_tick % 100 == 0:\n"
            '      self._mads_params = (self.params.get_bool("Mads"),\n'
            '                           self.params.get_int("MadsSteeringModeOnBrake"),\n'
            '                           self.params.get_bool("MadsLatOnly"))\n'
            "    param_on, brake_mode, lat_only = self._mads_params\n"
            "    if not param_on:\n"
            "      return None\n"
            "    self.mads.brake_mode = brake_mode\n"
            "    # MadsLatOnly 让安全层放开'ACC 关也能横向'（byd.h 的 param bit 0x20）。\n"
            "    # 该位只在 card 启动时下发，所以中途改这个参数要等下一次上电/新行程。\n"
            "    self.mads.require_long = not lat_only\n"
            "\n"
            "    # Stock longitudinal: on this car openpilot does not control the pedals, so\n"
            "    # `selfdriveState.active` *is* \"ACC is engaged\".  Using\n"
            "    # CP.openpilotLongitudinalControl here would make this permanently false and\n"
            "    # silently turn every MADS pause into a hard disable.\n"
            "    long_active = self.sm['selfdriveState'].active\n"
            "    cancel_pressed = any(be.type == car.CarState.ButtonEvent.Type.cancel\n"
            "                         for be in CS.buttonEvents)\n"
            "    signals = BridgeSignals(param_on=param_on,\n"
            "                            active=self.sm['selfdriveState'].active,\n"
            "                            long_active=long_active,\n"
            "                            brake_pressed=CS.brakePressed,\n"
            "                            steering_pressed=CS.steeringPressed,\n"
            "                            cancel_pressed=cancel_pressed,\n"
            "                            steer_ratio_ok=self.sm['liveParameters'].steerRatio > 0,\n"
            "                            steer_fault_temp=CS.steerFaultTemporary,\n"
            "                            steer_fault_perm=CS.steerFaultPermanent)\n"
            "    return self.mads.update(DT_CTRL, signals).lat_active\n"
            "\n"
        )
        out = out.replace(anchor, method + anchor, 1)

    if not check_only:
        write(path, out)
    return "patched"


def patch_params_keys_mads(path: str, check_only: bool = False) -> str:
    src = read(path)
    if "MadsLatOnly" in src:
        return "already wired"
    anchor = '    {"NetworkMetered", {PERSISTENT, BOOL}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: NetworkMetered anchor not found")
    block = ('    {"Mads", {PERSISTENT, BOOL}},\n'
             '    {"MadsSteeringModeOnBrake", {PERSISTENT, INT}},\n'
             '    {"MadsLatOnly", {PERSISTENT, BOOL}},\n')
    out = src.replace(anchor, block + anchor, 1)
    # 早期版本已经插入过前两个键，这里补第三个
    if out.count('{"Mads", {PERSISTENT, BOOL}}') > 1:
        out = out.replace('    {"Mads", {PERSISTENT, BOOL}},\n    {"MadsSteeringModeOnBrake"'
                          ', {PERSISTENT, INT}},\n' + block, block, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_card(path: str, check_only: bool = False) -> str:
    """Let MADS ask the panda for lateral-without-ACC, via the safety param.

    panda only gets its safety config once, from CP.safetyConfigs, so this is the
    one honest channel between openpilot and the firmware.  Bit 0x20 is
    BydSafetyFlags.MADS_LAT_ONLY / BYD_PARAM_MADS_LAT_ONLY in byd.h.
    """
    src = read(path)
    if "MADS_LAT_ONLY" in src:
        return "already wired"
    anchor = "    if self.CP.secOcRequired and not is_release:"
    if anchor not in src:
        raise SystemExit("card.py: secOcRequired anchor not found")
    block = (
        "    # EasyPilot: MADS 的\"ACC 关也能横向\"必须由安全层放行（byd.h 的 param 位 0x20）。\n"
        "    # panda 的安全配置只在启动时下发一次，所以改 MadsLatOnly 后要等下一次上电/新行程。\n"
        "    if (not self.CP.passive) and self.CP.brand == \"byd\" and self.params.get_bool(\"MadsLatOnly\"):\n"
        "      self.CP.safetyConfigs[0].safetyParam |= 0x20  # BydSafetyFlags.MADS_LAT_ONLY\n"
        "\n"
    )
    out = src.replace(anchor, block + anchor, 1)
    if not check_only:
        write(path, out)
    return "patched"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tree", help="path to an openpilot source tree")
    ap.add_argument("--check", action="store_true", help="only verify, never write")
    args = ap.parse_args()

    tree = os.path.abspath(args.tree)
    targets = {
        "desire_helper.py": os.path.join(tree, "selfdrive", "controls", "lib", "desire_helper.py"),
        "controlsd.py": os.path.join(tree, "selfdrive", "controls", "controlsd.py"),
        "params_keys.h": os.path.join(tree, "common", "params_keys.h"),
        "card.py": os.path.join(tree, "selfdrive", "car", "card.py"),
    }
    for name, p in targets.items():
        if not os.path.exists(p):
            raise SystemExit(f"missing {name}: {p}\nnot an openpilot tree?")

    print(f"tree: {tree}")
    results = [
        ("selfdrive/controls/lib/auto_lane_change.py", copy_module(tree, args.check)),
        ("selfdrive/controls/lib/desire_helper.py", patch_desire_helper(targets["desire_helper.py"], args.check)),
        ("common/params_keys.h", patch_params_keys(targets["params_keys.h"], args.check)),
        ("common/params_keys.h (mads)", patch_params_keys_mads(targets["params_keys.h"], args.check)),
        ("selfdrive/controls/controlsd.py", patch_controlsd(targets["controlsd.py"], args.check)),
        ("selfdrive/car/card.py", patch_card(targets["card.py"], args.check)),
    ]
    for line in copy_mads(tree, args.check):
        status, _, name = line.partition("   ")
        results.append((name.strip(), status.strip()))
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