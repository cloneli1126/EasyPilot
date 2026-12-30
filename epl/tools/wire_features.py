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

# openpilot 1.0 把源码收进 <tree>/openpilot/ 子包，0.10.x 是平铺在 <tree>/ 下的。
# 目标布局在 main() 里探测后写进 SUB，所有拷贝/补丁路径都经 tpath() 拼接。
SUB = ""


def detect_sub(tree: str) -> str:
    return "openpilot" if os.path.isdir(os.path.join(tree, "openpilot", "selfdrive")) else ""


def tpath(tree: str, *parts: str) -> str:
    return os.path.join(tree, SUB, *parts)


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
    if (MARK_TICK in src and MARK_IMPORT in src and MARK_ID in src
            and "road_edges=road_edges," in src
            and "lateral_active, lane_change_prob, road_edges=None" in src):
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
            "          road_edges=road_edges,\n"
            "          min_speed=LANE_CHANGE_SPEED_MIN,\n"
            "        )\n"
        )
        out = out.replace(anchor, tick + anchor, 1)

    # 3b) 升级旧版补丁：把 modelV2 的道路边缘数据传进自动变道调用
    if "road_edges=road_edges," not in out:
        old_tail = ("          v_ego=v_ego,\n"
                    "          min_speed=LANE_CHANGE_SPEED_MIN,\n"
                    "        )")
        new_tail = ("          v_ego=v_ego,\n"
                    "          road_edges=road_edges,\n"
                    "          min_speed=LANE_CHANGE_SPEED_MIN,\n"
                    "        )")
        if old_tail not in out:
            raise SystemExit("desire_helper.py: auto_lane_change call anchor not found")
        out = out.replace(old_tail, new_tail, 1)

    # 3c) DesireHelper.update 增加可选 road_edges 参数（兼容旧调用）
    old_sig = "  def update(self, carstate, lateral_active, lane_change_prob):"
    new_sig = "  def update(self, carstate, lateral_active, lane_change_prob, road_edges=None):"
    if old_sig in out:
        out = out.replace(old_sig, new_sig, 1)
    elif new_sig not in out:
        raise SystemExit("desire_helper.py: update signature anchor not found")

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
    entries = [
        ("AutoLaneChangeDelayMs", "    {\"AutoLaneChangeDelayMs\", {PERSISTENT, INT}},\n"),
        ("AutoLaneChangeEnabled", "    {\"AutoLaneChangeEnabled\", {PERSISTENT, BOOL}},\n"),
        ("AutoLaneChangeRoadEdgeCheck", "    {\"AutoLaneChangeRoadEdgeCheck\", {PERSISTENT, BOOL}},\n"),
        ("AutoLaneChangeBlindspotWaitMs", "    {\"AutoLaneChangeBlindspotWaitMs\", {PERSISTENT, INT}},\n"),
        ("EplPauseLatOnBlinker", "    {\"EplPauseLatOnBlinker\", {PERSISTENT, BOOL}},\n"),
    ]
    missing = [line for key, line in entries if f'"{key}"' not in src]
    if not missing:
        return "already wired"
    anchor = '    {"BootCount", {PERSISTENT, INT}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: BootCount anchor not found")
    out = src.replace(anchor, "".join(missing) + anchor, 1)
    if not check_only:
        write(path, out)
    return "patched"


def copy_module(tree: str, check_only: bool = False) -> str:
    src = os.path.join(FEATURE_DIR, "auto_lane_change.py")
    dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", "auto_lane_change.py")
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
TELEMETRY_SRC = os.path.join(REPO, "src", "features", "telemetry")
COLLECTOR_SRC = os.path.join(REPO, "src", "features", "collector")


# first line of the stock latActive statement, used to undo an older wiring
PRISTINE_LAT_FIRST = ("    CC.latActive = self.sm['selfdriveState'].active and not CS.steerFaultTemporary "
                      "and not CS.steerFaultPermanent and \\")
MADS_LAT_LINE = "    mads_lat_active = self._mads_update(CS)\n"
MADS_LAT_COMMENT = (
    "    # Mads param off -> _mads_update returns None -> stock expression, byte for byte.\n"
    "    # Mads param on  -> MADS governs lateral, otherwise `active or ...` would force\n"
    "    # latActive True for as long as ACC is engaged and no MADS state could ever end it.\n"
)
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
    # 早期版本每跑一次就在原地再插一遍这段注释，挖出过三份副本；这里统一删干净
    while MADS_LAT_COMMENT in text:
        text = text.replace(MADS_LAT_COMMENT, "", 1)

    # the brake policy default changed from PAUSE(1) to REMAIN_ACTIVE(0) once the
    # option was chosen; rewrite the cached tuple so an older tree catches up
    text = re.sub(r"    self\._mads_params = \(False, [^)]*\)[^\n]*\n", "", text)
    for line in ("    self._mads_out = None\n", "    self._mads_state_prev = None\n",
                 "    self._mads_param_prev = None\n"):
        text = text.replace(line, "")
    text = text.replace("    self._mads_tick = 0",
                        "    self._mads_params = (False, 0, False, False, False)   # (Mads, 刹车策略, MadsLatOnly, MainCruise, UEM)\n"
                        "    self._mads_out = None\n"
                        "    self._mads_state_prev = None\n"
                        "    self._mads_param_prev = None\n"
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
        dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", dst_name)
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
            and MARK_MADS_IMPORT in src and "MadsLatOnly" in src and "self._mads_out = out" in src
            and "MadsMainCruiseAllowed" in src and "MadsUnifiedEngagementMode" in src
            and "cruise_available=CS.cruiseState.available" in src):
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
                          "    self._mads_params = (False, 0, False, False, False)   # (Mads, 刹车策略, MadsLatOnly, MainCruise, UEM)\n"
                          "    self._mads_out = None\n"
                          "    self._mads_state_prev = None\n"
                          "    self._mads_param_prev = None\n"
                          "    self._mads_tick = 0", 1)

    # 3) make MADS the authority on latActive, but only while the param is on
    old = ("    CC.latActive = self.sm['selfdriveState'].active and not CS.steerFaultTemporary "
           "and not CS.steerFaultPermanent and \\\n"
           "                   (not standstill or self.CP.steerAtStandstill)")
    new = ("    mads_lat_active = self._mads_update(CS)\n"
           + MADS_LAT_COMMENT +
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
            '                           self.params.get_bool("MadsLatOnly"),\n'
            '                           self.params.get_bool("MadsMainCruiseAllowed"),\n'
            '                           self.params.get_bool("MadsUnifiedEngagementMode"))\n'
            "    param_on, brake_mode, lat_only, main_cruise, uem = self._mads_params\n"
            "    if not param_on:\n"
            "      self._mads_out = None\n"
            "      return None\n"
            "    if (param_on, brake_mode, lat_only, main_cruise, uem) != self._mads_param_prev:\n"
            "      self.epl.event('param', mads=int(param_on), brake=brake_mode, lat_only=int(lat_only),\n"
            "                     main=int(main_cruise), uem=int(uem))\n"
            "      self._mads_param_prev = (param_on, brake_mode, lat_only, main_cruise, uem)\n"
            "    self.mads.brake_mode = brake_mode\n"
            "    self.mads.main_cruise_allowed = main_cruise\n"
            "    self.mads.unified = uem\n"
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
            "                            steer_fault_perm=CS.steerFaultPermanent,\n"
            "                            cruise_available=CS.cruiseState.available)\n"
            "    out = self.mads.update(DT_CTRL, signals)\n"
            "    self._mads_out = out\n"
            "    if out.state != self._mads_state_prev:\n"
            "      # 状态跃迁是分析时最值钱的一条：谁把横向关掉的、当时 ACC/刹车什么状态\n"
            "      self.epl.event('mads', frm=self._mads_state_prev.name if self._mads_state_prev else None,\n"
            "                     to=out.state.name, alert=out.alert, acc=int(bool(signals.active)),\n"
            "                     brake=int(bool(signals.brake_pressed)), steer=int(bool(signals.steering_pressed)))\n"
            "      self._mads_state_prev = out.state\n"
            "    return out.lat_active\n"
            "\n"
        )
        out = out.replace(anchor, method + anchor, 1)

    if not check_only:
        write(path, out)
    return "patched"


def patch_controlsd_alc(path: str, check_only: bool = False) -> str:
    """打灯暂停横向（EplPauseLatOnBlinker）+ should_pause_lat 接线。"""
    src = read(path)
    markers = ("should_pause_lat", "def _epl_pause_lat(self, CS)",
               "self._epl_pause_params", "if self._epl_pause_lat(CS):")
    if all(m in src for m in markers):
        return "already wired"
    out = src

    imp = "from openpilot.selfdrive.controls.lib.auto_lane_change import should_pause_lat"
    if imp not in out:
        for anchor in ("from openpilot.selfdrive.controls.lib.mads_bridge import BridgeSignals, MadsBridge",
                       "from openpilot.selfdrive.controls.lib.longcontrol import LongControl"):
            if anchor in out:
                out = out.replace(anchor, anchor + "\n" + imp, 1)
                break
        else:
            raise SystemExit("controlsd.py: alc import anchor not found")

    if "self._epl_pause_params" not in out:
        anchor = "    self._mads_tick = 0"
        if anchor not in out:
            raise SystemExit("controlsd.py: mads init anchor not found")
        out = out.replace(anchor, anchor + "\n"
                          "    self._epl_pause_params = (False, False)   # (EplPauseLatOnBlinker, AutoLaneChangeEnabled)\n"
                          "    self._epl_pause_tick = 99", 1)

    if "def _epl_pause_lat(self, CS)" not in out:
        anchor = "  def update(self):"
        if anchor not in out:
            raise SystemExit("controlsd.py: update() anchor not found")
        method = (
            "  def _epl_pause_lat(self, CS) -> bool:\n"
            "    \"\"\"打灯暂停横向：开启打灯自动变道时互斥不生效。\"\"\"\n"
            "    self._epl_pause_tick += 1\n"
            "    if self._epl_pause_tick % 100 == 0:\n"
            "      self._epl_pause_params = (self.params.get_bool(\"EplPauseLatOnBlinker\"),\n"
            "                                self.params.get_bool(\"AutoLaneChangeEnabled\"))\n"
            "    pause, alc = self._epl_pause_params\n"
            "    return should_pause_lat(pause, alc, CS.leftBlinker, CS.rightBlinker)\n"
            "\n"
        )
        out = out.replace(anchor, method + anchor, 1)

    if "if self._epl_pause_lat(CS):" not in out:
        anchor = ("    CC.latActive = (self.sm['selfdriveState'].active if mads_lat_active is None else mads_lat_active) "
                  "and not CS.steerFaultTemporary and not CS.steerFaultPermanent and \\\n"
                  "                   (not standstill or self.CP.steerAtStandstill)")
        if anchor not in out:
            raise SystemExit("controlsd.py: latActive anchor not found (alc pause)")
        out = out.replace(anchor, anchor + "\n"
                          "    if self._epl_pause_lat(CS):\n"
                          "      CC.latActive = False", 1)

    if not check_only:
        write(path, out)
    return "patched"


def patch_modeld_alc_edges(tree: str, check_only: bool = False) -> list[str]:
    """把 modelV2.roadEdges 传给 DesireHelper.update（自动变道道路边缘检测）。"""
    path = tpath(tree, "selfdrive", "modeld", "modeld.py")
    src = read(path)
    old = "      DH.update(sm['carState'], sm['carControl'].latActive, lane_change_prob)"
    new = ("      _epl_edges = [(e.x, e.y) for e in modelv2_send.modelV2.roadEdges]\n"
           + old[:-1] + ", _epl_edges)")
    if old in src:
        if not check_only:
            write(path, src.replace(old, new, 1))
        return [("selfdrive/modeld/modeld.py (alc edges)", "patched")]
    if ("DH.update(sm['carState'], sm['carControl'].latActive, lane_change_prob, _epl_edges)"
            in src and "_epl_edges = [(e.x, e.y)" in src):
        return [("selfdrive/modeld/modeld.py (alc edges)", "already wired")]
    raise SystemExit("modeld.py: DH.update anchor not found")


def patch_params_keys_mads(path: str, check_only: bool = False) -> str:
    src = read(path)
    if all(k in src for k in ("MadsLatOnly", "MadsMainCruiseAllowed", "MadsUnifiedEngagementMode")):
        return "already wired"
    anchor = '    {"NetworkMetered", {PERSISTENT, BOOL}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: NetworkMetered anchor not found")
    # 去掉旧版已注册的那几行，整块重插，避免重复键
    for line in ('    {"Mads", {PERSISTENT, BOOL}},\n',
                 '    {"MadsSteeringModeOnBrake", {PERSISTENT, INT}},\n',
                 '    {"MadsLatOnly", {PERSISTENT, BOOL}},\n'):
        src = src.replace(line, "")
    block = ('    {"Mads", {PERSISTENT, BOOL}},\n'
             '    {"MadsSteeringModeOnBrake", {PERSISTENT, INT}},\n'
             '    {"MadsLatOnly", {PERSISTENT, BOOL}},\n'
             '    {"MadsMainCruiseAllowed", {PERSISTENT, BOOL}},\n'
             '    {"MadsUnifiedEngagementMode", {PERSISTENT, BOOL}},\n')
    out = src.replace(anchor, block + anchor, 1)
    if not check_only:
        write(path, out)
    return "patched"


def copy_telemetry(tree: str, check_only: bool = False) -> list[str]:
    """把功能日志三件套拷进 selfdrive/controls/lib。"""
    out = []
    for name in ("epl_log.py", "epl_upload.py", "epl_telemetry.py"):
        src = os.path.join(TELEMETRY_SRC, name)
        dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", name)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   selfdrive/controls/lib/{name}")
            continue
        if not check_only:
            shutil.copyfile(src, dst)
        out.append(f"copied       selfdrive/controls/lib/{name}")
    return out


def patch_params_keys_telemetry(path: str, check_only: bool = False) -> str:
    src = read(path)
    if "EplLogUploadCa" in src:
        return "already wired"

    out = src
    if "EplLogUploadUrl" in src:
        # 老版本已经写过整块，只补新键
        anchor = '    {"EplLogUploadToken", {PERSISTENT, STRING}},'
        if anchor not in out:
            raise SystemExit("params_keys.h: EplLogUploadToken anchor not found")
        out = out.replace(anchor, anchor + '\n    {"EplLogUploadCa", {PERSISTENT, STRING}},', 1)
    else:
        anchor = '    {"NetworkMetered", {PERSISTENT, BOOL}},'
        if anchor not in out:
            raise SystemExit("params_keys.h: NetworkMetered anchor not found")
        block = ('    {"EplLogEnabled", {PERSISTENT, BOOL}},\n'
                 '    {"EplLogUploadUrl", {PERSISTENT, STRING}},\n'
                 '    {"EplLogUploadToken", {PERSISTENT, STRING}},\n'
                 '    {"EplLogUploadCa", {PERSISTENT, STRING}},\n'
                 '    {"EplLogUploadNow", {CLEAR_ON_MANAGER_START, BOOL}},\n')
        out = out.replace(anchor, block + anchor, 1)

    if not check_only:
        write(path, out)
    return "patched"


MARK_EPL_IMPORT = "from openpilot.selfdrive.controls.lib.epl_telemetry import EplTelemetry"


def patch_controlsd_telemetry(path: str, check_only: bool = False) -> str:
    """接上功能日志：一行 import、一行构造、一个 _epl_tick 方法、一次调用。

    订阅 `pandaStates` 是特意的：`controlsAllowed` 是"panda 到底放没放行"的唯一直接证据，
    没有它就无法区分"MADS 没输出"和"MADS 输出了但固件拦了"。
    """
    src = read(path)
    if MARK_EPL_IMPORT in src and "self._epl_tick(CS" in src:
        return "already wired"

    out = src

    if MARK_EPL_IMPORT not in out:
        # 优先挂在 MADS 的 import 后面；--check 模式不落盘，那次MADS import 还没写进去，
        # 于是退回 longcontrol 这一行（实际写入时两种顺序都不影响 import 语义）。
        anchor = MARK_MADS_IMPORT
        if anchor not in out:
            anchor = "from openpilot.selfdrive.controls.lib.longcontrol import LongControl"
        if anchor not in out:
            raise SystemExit("controlsd.py: mads import anchor not found")
        out = out.replace(anchor, anchor + "\n" + MARK_EPL_IMPORT, 1)

    if "'pandaStates'" not in out:
        anchor = "'driverAssistance'], poll='selfdriveState')"
        if anchor not in out:
            raise SystemExit("controlsd.py: SubMaster anchor not found")
        out = out.replace(anchor, "'driverAssistance', 'pandaStates'],\n"
                                  "                                   poll='selfdriveState')", 1)

    if "self.epl = EplTelemetry(" not in out:
        # MADS 补丁会插 self._mads_tick；--check 不落盘时那一行还不存在，退回 CarParams 那句
        anchor = "    self._mads_tick = 0"
        if anchor not in out:
            anchor = '    cloudlog.info("controlsd got CarParams")'
        if anchor not in out:
            raise SystemExit("controlsd.py: __init__ anchor not found")
        out = out.replace(anchor, anchor + "\n    self.epl = EplTelemetry(self.params, self.CP)", 1)

    if "self._epl_tick(CS" not in out:
        anchor = "    self.pm.send('carControl', cc_send)"
        if anchor not in out:
            raise SystemExit("controlsd.py: carControl send anchor not found")
        out = out.replace(anchor, anchor + "\n    self._epl_tick(CS, CC)", 1)

    if "def _epl_tick(self, CS" not in out:
        anchor = "  def update(self):"
        if anchor not in out:
            raise SystemExit("controlsd.py: update() anchor not found")
        method = (
            "  def _epl_tick(self, CS, CC) -> None:\n"
            '    """Record one line of context per loop. Field names are short on purpose.\n'
            "\n"
            "    Nothing here is allowed to raise: a broken logger must never break control.\n"
            '    """\n'
            "    try:\n"
            "      panda = self.sm['pandaStates'][0] if self.sm.valid['pandaStates'] and self.sm['pandaStates'] else None\n"
            "      allowed = int(bool(panda.controlsAllowed)) if panda is not None else 1\n"
            "      out = self._mads_out\n"
            "      lc = int(self.sm['modelV2'].meta.laneChangeState)\n"
            "      if lc != self._epl_lc_prev:\n"
            "        self.epl.event('lc', frm=self._epl_lc_prev, to=lc)\n"
            "        self._epl_lc_prev = lc\n"
            "      self.epl.tick({\n"
            "        'v': round(CS.vEgo, 1),\n"
            "        'acc': int(bool(self.sm['selfdriveState'].active)),\n"
            "        'sd': int(bool(CC.enabled)),\n"
            "        'lat': int(bool(CC.latActive)),\n"
            "        'mads': out.state.name if out is not None else None,\n"
            "        'alt': out.alert if out is not None else None,\n"
            "        'tq': round(CC.actuators.torque, 2),\n"
            "        'out': round(self.sm['carOutput'].actuatorsOutput.torque, 2),\n"
            "        'lim': int(bool(self.steer_limited_by_safety)),\n"
            "        'allowed': allowed,\n"
            "        'lc': lc,\n"
            "        'bsd': int(bool(CS.leftBlindspot)) * 2 + int(bool(CS.rightBlindspot)),\n"
            "        'ev': [e.alertType for e in self.sm['onroadEvents']][:4],\n"
            "      })\n"
            "    except Exception:\n"
            "      pass\n"
            "\n"
        )
        out = out.replace(anchor, method + anchor, 1)
        out = out.replace("    self.epl = EplTelemetry(self.params, self.CP)",
                          "    self.epl = EplTelemetry(self.params, self.CP)\n"
                          "    self._epl_lc_prev = 0", 1)

    if not check_only:
        write(path, out)
    return "patched"


def copy_collector(tree: str, check_only: bool = False) -> list[str]:
    """把数据采集器三件套（内核 / HTTP 导出 / 守护进程）拷进 selfdrive/controls/lib。"""
    out = []
    for name in ("epl_collector.py", "epl_fileserver.py", "epl_collectord.py"):
        src = os.path.join(COLLECTOR_SRC, name)
        dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", name)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   selfdrive/controls/lib/{name}")
            continue
        if not check_only:
            shutil.copyfile(src, dst)
        out.append(f"copied       selfdrive/controls/lib/{name}")
    return out


def patch_params_keys_collector(path: str, check_only: bool = False) -> str:
    src = read(path)
    # 早期版本带过访问码参数；局域网直连后不再需要，顺手清掉
    out = "".join(line for line in src.splitlines(keepends=True) if "EplCollectorToken" not in line)
    if "EplCollectorEnabled" not in out:
        anchor = '    {"NetworkMetered", {PERSISTENT, BOOL}},'
        if anchor not in out:
            raise SystemExit("params_keys.h: NetworkMetered anchor not found")
        block = ('    {"EplCollectorEnabled", {PERSISTENT, BOOL}},\n'
                 '    {"EplCollectorPort", {PERSISTENT, INT}},\n')
        out = out.replace(anchor, block + anchor, 1)
    if out == src:
        return "already wired"
    if not check_only:
        write(path, out)
    return "patched"


def patch_process_config(path: str, check_only: bool = False) -> str:
    """在 manager 进程表里挂上 epl_collectord（always_run）。

    always_run：开关在进程内部读 `EplCollectorEnabled`，所以进程常驻、开关随时生效。
    """
    src = read(path)
    if '"epl_collectord"' in src:
        return "already wired"
    m = re.search(r'^(\s*)PythonProcess\("deleter",[^\n]*\n', src, re.M)
    if m is None:
        raise SystemExit("process_config.py: deleter Process anchor not found")
    module = (SUB + "." if SUB else "") + "selfdrive.controls.lib.epl_collectord"
    line = f'{m.group(1)}PythonProcess("epl_collectord", "{module}", always_run),\n'
    out = src[:m.end()] + line + src[m.end():]
    if not check_only:
        write(path, out)
    return "patched"


MODELS_SRC = os.path.join(REPO, "src", "features", "models")
NNLC_SRC = os.path.join(REPO, "src", "features", "nnlc")
NNLC_BUILTIN_JSON = "BYD_TANG_DMI_21.json"
MODELS_SKIP = "skipped"
UPDATE_SRC = os.path.join(REPO, "src", "features", "update")


CALIB_SRC = os.path.join(REPO, "src", "features", "calibration")
TRIP_SRC = os.path.join(REPO, "src", "features", "trip")


def copy_trip(tree: str, check_only: bool = False) -> list[str]:
    """把行程统计核心与守护进程拷进 selfdrive/controls/lib。"""
    out = []
    for name in ("epl_trip.py", "epl_tripd.py"):
        src = os.path.join(TRIP_SRC, name)
        dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", name)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   selfdrive/controls/lib/{name}")
            continue
        if not check_only:
            shutil.copyfile(src, dst)
        out.append(f"copied       selfdrive/controls/lib/{name}")
    return out


def patch_process_config_trip(path: str, check_only: bool = False) -> str:
    """挂上 epl_tripd（always_run）：重启机器后自动恢复心跳，并持续统计本机行程。"""
    src = read(path)
    if '"epl_tripd"' in src:
        return "already wired"
    m = re.search(r'^(\s*)PythonProcess\("epl_calibd",[^\n]*\n', src, re.M)
    if m is None:
        m = re.search(r'^(\s*)PythonProcess\("epl_collectord",[^\n]*\n', src, re.M)
    if m is None:
        raise SystemExit("process_config.py: epl_calibd/epl_collectord Process anchor not found (trip)")
    module = (SUB + "." if SUB else "") + "selfdrive.controls.lib.epl_tripd"
    line = f'{m.group(1)}PythonProcess("epl_tripd", "{module}", always_run),\n'
    out = src[:m.end()] + line + src[m.end():]
    if not check_only:
        write(path, out)
    return "patched"


def copy_calib(tree: str, check_only: bool = False) -> list[str]:
    """把原地标定三件套（状态机 / 手机提示页 / 守护进程）拷进 selfdrive/controls/lib。"""
    out = []
    for name in ("epl_calib.py", "epl_calib_page.py", "epl_calibd.py"):
        src = os.path.join(CALIB_SRC, name)
        dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", name)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   selfdrive/controls/lib/{name}")
            continue
        if not check_only:
            shutil.copyfile(src, dst)
        out.append(f"copied       selfdrive/controls/lib/{name}")
    return out


def patch_params_keys_calib(path: str, check_only: bool = False) -> str:
    src = read(path)
    if "EplCalibCmd" in src:
        return "already wired"
    anchor = '    {"EplCollectorPort", {PERSISTENT, INT}},\n'
    if anchor not in src:
        raise SystemExit("params_keys.h: EplCollectorPort anchor not found")
    block = ('    {"EplCalibCmd", {PERSISTENT, STRING}},\n'
             '    {"EplCalibRequest", {PERSISTENT, INT}},\n'
             '    {"EplCalibState", {CLEAR_ON_MANAGER_START, STRING}},\n'
             '    {"EplCalibStep", {CLEAR_ON_MANAGER_START, INT}},\n'
             '    {"EplCalibTotal", {CLEAR_ON_MANAGER_START, INT}},\n'
             '    {"EplCalibPrompt", {CLEAR_ON_MANAGER_START, STRING}},\n'
             '    {"EplCalibHint", {CLEAR_ON_MANAGER_START, STRING}},\n'
             '    {"EplCalibError", {CLEAR_ON_MANAGER_START, STRING}},\n'
             '    {"EplCalibSummary", {CLEAR_ON_MANAGER_START, STRING}},\n')
    out = src.replace(anchor, anchor + block, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_process_config_calib(path: str, check_only: bool = False) -> str:
    """在 manager 进程表里挂上 epl_calibd（always_run）：空闲时只轮询命令，不订阅 carState。"""
    src = read(path)
    if '"epl_calibd"' in src:
        return "already wired"
    m = re.search(r'^(\s*)PythonProcess\("epl_collectord",[^\n]*\n', src, re.M)
    if m is None:
        raise SystemExit("process_config.py: epl_collectord Process anchor not found")
    module = (SUB + "." if SUB else "") + "selfdrive.controls.lib.epl_calibd"
    line = f'{m.group(1)}PythonProcess("epl_calibd", "{module}", always_run),\n'
    out = src[:m.end()] + line + src[m.end():]
    if not check_only:
        write(path, out)
    return "patched"


def patch_controlsd_nnlc(path: str, check_only: bool = False) -> str:
    """在 controlsd 调用 LaC.update 前塞入 modelV2 / calibratedPose（NNLC 用）。"""
    src = read(path)
    if "set_epl_nnlc_context" in src:
        return "already wired"
    anchor = "    actuators.curvature = self.desired_curvature\n"
    if anchor not in src:
        raise SystemExit("controlsd.py: actuators.curvature anchor not found (nnlc)")
    block = (
        '    if hasattr(self.LaC, "set_epl_nnlc_context"):\n'
        "      self.LaC.set_epl_nnlc_context(model_v2, self.calibrated_pose)\n"
    )
    out = src.replace(anchor, block + anchor, 1)
    if not check_only:
        write(path, out)
    return "patched"


def copy_models(tree: str, check_only: bool = False) -> list[str]:
    """把模型选择器三件套 + nv12_info + 侧栏图标 + NNLC 模块/内置唐权重拷进 0.10.3 树。"""
    out = []
    for name in ("epl_models.py", "epl_model_manager.py", "epl_model_managerd.py",
                 "epl_nnlc.py", "epl_nnlc_model.py", "epl_nnlc_control.py",
                 "epl_nnlc_marketd.py"):
        src_dir = MODELS_SRC if name.startswith("epl_model") and not name.startswith("epl_nnlc") else NNLC_SRC
        src = os.path.join(src_dir, name)
        dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", name)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   selfdrive/controls/lib/{name}")
            continue
        if not check_only:
            shutil.copyfile(src, dst)
        out.append(f"copied       selfdrive/controls/lib/{name}")
    nnlc_json_src = os.path.join(os.path.dirname(REPO), "opendbc_repo", "opendbc", "car", "byd",
                                 "nnlc_weights", NNLC_BUILTIN_JSON)
    nnlc_json_dst = os.path.join(tree, SUB, "opendbc_repo", "opendbc", "car", "byd",
                                 "nnlc_weights", NNLC_BUILTIN_JSON)
    if os.path.exists(nnlc_json_dst) and read(nnlc_json_dst) == read(nnlc_json_src):
        out.append(f"up to date   opendbc_repo/opendbc/car/byd/nnlc_weights/{NNLC_BUILTIN_JSON}")
    else:
        if not check_only:
            os.makedirs(os.path.dirname(nnlc_json_dst), exist_ok=True)
            shutil.copyfile(nnlc_json_src, nnlc_json_dst)
        out.append(f"copied       opendbc_repo/opendbc/car/byd/nnlc_weights/{NNLC_BUILTIN_JSON}")
    nv_src = os.path.join(MODELS_SRC, "nv12_info.py")
    nv_dst = os.path.join(tree, SUB, "system", "camerad", "cameras", "nv12_info.py")
    if os.path.exists(nv_dst) and read(nv_dst) == read(nv_src):
        out.append("up to date   system/camerad/cameras/nv12_info.py")
    else:
        if not check_only:
            shutil.copyfile(nv_src, nv_dst)
        out.append("copied       system/camerad/cameras/nv12_info.py")
    icon_src = os.path.join(REPO, "design", "icons", "epl_nav_models.png")
    icon_dst = os.path.join(tree, SUB, "selfdrive", "assets", "icons", "epl_nav_models.png")
    if os.path.exists(icon_dst):
        with io.open(icon_src, "rb") as fa, io.open(icon_dst, "rb") as fb:
            same = fa.read() == fb.read()
        if same:
            out.append("up to date   selfdrive/assets/icons/epl_nav_models.png")
            return out
    if not check_only:
        os.makedirs(os.path.dirname(icon_dst), exist_ok=True)
        shutil.copyfile(icon_src, icon_dst)
    out.append("copied       selfdrive/assets/icons/epl_nav_models.png")
    return out


def patch_params_keys_models(path: str, check_only: bool = False) -> str:
    src = read(path)
    keys = (
        '{"EplModelActive", {PERSISTENT, STRING}},',
        '{"EplModelCatalogUrl", {PERSISTENT, STRING}},',
        '{"EplModelDownloading", {PERSISTENT, STRING}},',
        '{"EplModelError", {PERSISTENT, STRING}},',
        '{"EplModelProgress", {PERSISTENT, INT}},',
        '{"EplModelRefresh", {PERSISTENT, INT}},',
        '{"EplModelRequest", {PERSISTENT, INT}},',
        '{"EplModelWant", {PERSISTENT, STRING}},',
        '{"EplModelClearCache", {PERSISTENT, INT}},',
        '{"EplNnlcEnabled", {PERSISTENT, BOOL}},',
        '{"EplNnlcActive", {PERSISTENT, STRING}},',
        '{"EplNnlcWant", {PERSISTENT, STRING}},',
        '{"EplNnlcRequest", {PERSISTENT, INT}},',
        '{"EplNnlcRefresh", {PERSISTENT, INT}},',
        '{"EplNnlcLikeRequest", {PERSISTENT, INT}},',
        '{"EplNnlcLikeId", {PERSISTENT, STRING}},',
        '{"EplNnlcLikeWant", {PERSISTENT, STRING}},',
        '{"EplNnlcUpload", {PERSISTENT, INT}},',
        '{"EplNnlcError", {PERSISTENT, STRING}},',
        '{"EplNnlcNotice", {PERSISTENT, STRING}},',
        '{"EplNnlcDownloading", {PERSISTENT, STRING}},',
        '{"EplNnlcProgress", {PERSISTENT, INT}},',
        '{"EplNnlcToken", {PERSISTENT, STRING}},',
    )
    missing = [key for key in keys if key not in src]
    if not missing:
        return "already wired"
    # 已装过旧版模型选择器的树可能已有前 8 个键、只缺后来补的 EplModelClearCache；
    # 插到 EplModelWant 之后保持整块连续；全新树则插到 collector/BootCount 锚点后。
    want = '    {"EplModelWant", {PERSISTENT, STRING}},'
    if want in src:
        block = "\n".join("    " + key for key in missing)
        out = src.replace(want, want + "\n" + block, 1)
    else:
        anchor = '    {"EplCollectorPort", {PERSISTENT, INT}},'
        if anchor not in src:
            anchor = '    {"BootCount", {PERSISTENT, INT}},'
        if anchor not in src:
            raise SystemExit("params_keys.h: BootCount anchor not found")
        block = "\n" + "\n".join("    " + key for key in keys)
        out = src.replace(anchor, anchor + block, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_params_keys_speed_limit(path: str, check_only: bool = False) -> str:
    """限速圆标的 Params 键（byd carstate 写、1.0 HUD 读）。

    类型 INT，单位 km/h，0 = 未知/关闭。CLEAR_ON_MANAGER_START：manager 重启就清掉，
    不会拿上一次行车的限速来显示。
    """
    src = read(path)
    if '"EplSpeedLimit"' in src:
        return "already wired"
    anchor = '    {"EplCollectorPort", {PERSISTENT, INT}},'
    if anchor not in src:
        anchor = '    {"BootCount", {PERSISTENT, INT}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: BootCount anchor not found")
    block = '\n    {"EplSpeedLimit", {CLEAR_ON_MANAGER_START, INT}},'
    out = src.replace(anchor, anchor + block, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_process_config_models(path: str, check_only: bool = False) -> str:
    """挂上 epl_model_managerd，并按 EplModelActive 在 stock modeld 与 modeld_v2 间二选一。

    stock modeld 继续加载官方内置模型；公共 v25 chunked pkl 由 selfdrive/modeld_v2
    加载。路由在 offroad 时锁存，行车中不切换进程。
    """
    src = read(path)
    out = src
    changed = False
    if '"epl_model_managerd"' not in out:
        m = re.search(r'^(\s*)PythonProcess\("epl_collectord",[^\n]*\n', out, re.M)
        if m is None:
            m = re.search(r'^(\s*)PythonProcess\("deleter",[^\n]*\n', out, re.M)
        if m is None:
            raise SystemExit("process_config.py: deleter/epl_collectord Process anchor not found")
        module = (SUB + "." if SUB else "") + "selfdrive.controls.lib.epl_model_managerd"
        line = f'{m.group(1)}PythonProcess("epl_model_managerd", "{module}", always_run),\n'
        out = out[:m.end()] + line + out[m.end():]
        changed = True

    if "_EPL_MODELD_V2_ROUTE" not in out:
        anchor = "def or_(*fns):"
        if anchor not in out:
            raise SystemExit("process_config.py: or_ anchor not found")
        helper = (
            "# EPL: modeld 二选一（官方内置 vs 公共 v25 modeld_v2）。在离线时锁存，行车中\n"
            "# 即使 EplModelActive 被外部改写也不会切换模型进程；manager 重启时首次读取当前值。\n"
            "_EPL_MODELD_V2_ROUTE = None\n"
            "\n"
            "def _epl_modeld_v2_route(started: bool, params: Params) -> bool:\n"
            "  global _EPL_MODELD_V2_ROUTE\n"
            "  if not started or _EPL_MODELD_V2_ROUTE is None:\n"
            "    try:\n"
            "      from openpilot.selfdrive.controls.lib.epl_models import active_is_chunked\n"
            "      _EPL_MODELD_V2_ROUTE = bool(active_is_chunked(params.get(\"EplModelActive\")))\n"
            "    except Exception:\n"
            "      _EPL_MODELD_V2_ROUTE = False\n"
            "  return bool(_EPL_MODELD_V2_ROUTE)\n"
            "\n"
            "def epl_modeld_v2(started: bool, params: Params, CP: car.CarParams) -> bool:\n"
            "  return _epl_modeld_v2_route(started, params)\n"
            "\n"
            "def epl_stock_modeld(started: bool, params: Params, CP: car.CarParams) -> bool:\n"
            "  return not _epl_modeld_v2_route(started, params)\n"
            "\n"
        )
        out = out.replace(anchor, helper + anchor, 1)
        changed = True

    old_modeld = '  PythonProcess("modeld", "selfdrive.modeld.modeld", only_onroad),\n'
    new_modeld = (
        '  PythonProcess("modeld", "selfdrive.modeld.modeld", and_(only_onroad, epl_stock_modeld)),\n'
        '  NativeProcess("modeld_tinygrad", "selfdrive/modeld_v2", ["./modeld"], and_(only_onroad, epl_modeld_v2)),\n'
    )
    if old_modeld in out:
        out = out.replace(old_modeld, new_modeld, 1)
        changed = True
    elif 'NativeProcess("modeld_tinygrad"' not in out:
        raise SystemExit("process_config.py: stock modeld Process anchor not found")

    if '"epl_nnlc_marketd"' not in out:
        m = re.search(r'^(\s*)PythonProcess\("epl_model_managerd",[^\n]*\n', out, re.M)
        if m is None:
            raise SystemExit("process_config.py: epl_model_managerd anchor not found (nnlc)")
        module = (SUB + "." if SUB else "") + "selfdrive.controls.lib.epl_nnlc_marketd"
        line = f'{m.group(1)}PythonProcess("epl_nnlc_marketd", "{module}", always_run),\n'
        out = out[:m.end()] + line + out[m.end():]
        changed = True

    if changed and not check_only:
        write(path, out)
    return "patched" if changed else "already wired"


def copy_update(tree: str, check_only: bool = False) -> list[str]:
    """把在线补丁更新核心 / 守护进程 / 自签 CA 拷进 0.10.3 树。"""
    out = []
    for name in ("epl_updater.py", "epl_updaterd.py"):
        src = os.path.join(UPDATE_SRC, name)
        dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", name)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   selfdrive/controls/lib/{name}")
            continue
        if not check_only:
            shutil.copyfile(src, dst)
        out.append(f"copied       selfdrive/controls/lib/{name}")
    ca_src = os.path.join(REPO, "src", "features", "telemetry", "ca", "root.crt")
    if os.path.isfile(ca_src):
        ca_dst = os.path.join(tree, SUB, "selfdrive", "controls", "lib", "ca", "root.crt")
        if os.path.exists(ca_dst):
            with io.open(ca_src, "rb") as fa, io.open(ca_dst, "rb") as fb:
                same = fa.read() == fb.read()
            if same:
                out.append("up to date   selfdrive/controls/lib/ca/root.crt")
                return out
        if not check_only:
            os.makedirs(os.path.dirname(ca_dst), exist_ok=True)
            shutil.copyfile(ca_src, ca_dst)
        out.append("copied       selfdrive/controls/lib/ca/root.crt")
    return out


def patch_params_keys_update(path: str, check_only: bool = False) -> str:
    """在线补丁更新的 Params 键（EplUpdate*）。"""
    src = read(path)
    keys = (
        '{"EplUpdateUrl", {PERSISTENT, STRING}},',
        '{"EplUpdateRefresh", {PERSISTENT, INT}},',
        '{"EplUpdateRequest", {PERSISTENT, INT}},',
        '{"EplUpdateRollback", {PERSISTENT, INT}},',
        '{"EplUpdateStatus", {PERSISTENT, STRING}},',
    )
    missing = [key for key in keys if key not in src]
    if not missing:
        return "already wired"
    anchor = '    {"EplModelClearCache", {PERSISTENT, INT}},'
    if anchor not in src:
        anchor = '    {"EplCollectorPort", {PERSISTENT, INT}},'
    if anchor not in src:
        anchor = '    {"BootCount", {PERSISTENT, INT}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: EplUpdate / BootCount anchor not found")
    block = "\n".join("    " + key for key in missing)
    out = src.replace(anchor, anchor + "\n" + block, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_process_config_update(path: str, check_only: bool = False) -> str:
    """关闭 stock git updater，挂上 epl_updaterd（在线补丁更新）。"""
    src = read(path)
    if '"epl_updaterd"' in src:
        return "already wired"
    out = src
    stock = re.search(r'^(\s*)PythonProcess\("updated", "system\.updated\.updated",[^\n]*\n', out, re.M)
    if stock is not None:
        indent = stock.group(1)
        out = (out[:stock.start()]
               + f"{indent}# EPL: stock updater disabled (online patch updates via epl_updaterd)\n"
               + f"{indent}# {stock.group(0).strip()}\n"
               + out[stock.end():])
    m = re.search(r'^(\s*)PythonProcess\("epl_model_managerd",[^\n]*\n', out, re.M)
    if m is None:
        m = re.search(r'^(\s*)PythonProcess\("epl_collectord",[^\n]*\n', out, re.M)
    if m is None:
        m = re.search(r'^(\s*)PythonProcess\("deleter",[^\n]*\n', out, re.M)
    if m is None:
        raise SystemExit("process_config.py: epl_model_managerd/epl_collectord/deleter anchor not found")
    module = (SUB + "." if SUB else "") + "selfdrive.controls.lib.epl_updaterd"
    line = f'{m.group(1)}PythonProcess("epl_updaterd", "{module}", always_run),\n'
    out = out[:m.end()] + line + out[m.end():]
    if not check_only:
        write(path, out)
    return "patched"


def check_modeld_v2(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """确认 modeld_v2 移植目录完整（不修改文件；release_deploy 会整目录同步）。"""
    base = tpath(tree, "selfdrive", "modeld_v2")
    required = ("modeld", "modeld.py", "model_bundle.py", "model_adapters.py",
                "helpers.py", "meta_helper.py", "fill_model_msg.py", "control_helpers.py",
                "tg/tinygrad/tensor.py")
    missing = [rel for rel in required if not os.path.exists(os.path.join(base, *rel.split("/")))]
    if missing:
        raise SystemExit("selfdrive/modeld_v2 incomplete: missing " + ", ".join(missing))
    return [("selfdrive/modeld_v2", "up to date")]


def patch_settings_models_panel(path: str, check_only: bool = False) -> str:
    """在设置页侧栏加一个「Models」面板（仅 1.0）。"""
    src = read(path)
    if "ModelsLayout" in src:
        return "already wired"

    out = src
    anchor = "from openpilot.selfdrive.ui.layouts.settings.assist import AssistLayout"
    if anchor not in out:
        raise SystemExit("settings.py: AssistLayout import anchor not found")
    out = out.replace(anchor, anchor + "\nfrom openpilot.selfdrive.ui.layouts.settings.models import ModelsLayout", 1)

    anchor = "  ASSIST = 6"
    if anchor not in out:
        raise SystemExit("settings.py: ASSIST PanelType anchor not found")
    out = out.replace(anchor, anchor + "\n  MODELS = 7", 1)

    anchor = '  PanelType.ASSIST: "icons/epl_nav_assist.png",'
    if anchor not in out:
        raise SystemExit("settings.py: ASSIST nav icon anchor not found")
    out = out.replace(anchor, anchor + '\n  PanelType.MODELS: "icons/epl_nav_models.png",', 1)

    anchor = '      PanelType.ASSIST: PanelInfo(tr_noop("Assist"), AssistLayout()),'
    if anchor not in out:
        raise SystemExit("settings.py: ASSIST panel anchor not found")
    out = out.replace(anchor, anchor + '\n      PanelType.MODELS: PanelInfo(tr_noop("Models"), ModelsLayout()),', 1)

    # 多一个侧栏按钮：行高 88 → 76，8 项才放得下（368 + 8*76 = 976 < 侧栏底部 991）
    out = re.sub(r'^NAV_BTN_HEIGHT = \d+$', 'NAV_BTN_HEIGHT = 76', out, count=1, flags=re.M)

    if not check_only:
        write(path, out)
    return "patched"


def patch_params_keys_visuals(path: str, check_only: bool = False) -> str:
    """视觉设置的 Params 键（设置页写、HUD/模型渲染/selfdrived/loggerd 读）。"""
    src = read(path)
    if '"EplShowTurnSignals"' in src:
        return "already wired"
    anchor = '    {"EplSpeedLimit", {CLEAR_ON_MANAGER_START, INT}},'
    if anchor not in src:
        anchor = '    {"BootCount", {PERSISTENT, INT}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: visual settings anchor not found")
    keys = [
        '    {"EplShowTurnSignals", {PERSISTENT, BOOL}},',
        '    {"EplHideSpeed", {PERSISTENT, BOOL}},',
        '    {"EplShowTrueSpeed", {PERSISTENT, BOOL}},',
        '    {"EplLeadDataMode", {PERSISTENT, INT}},',
        '    {"EplDevUiPos", {PERSISTENT, INT}},',
        '    {"EplBlindspotWarning", {PERSISTENT, BOOL}},',
        '    {"EplRainbowMode", {PERSISTENT, BOOL}},',
        '    {"EplStandstillTimer", {PERSISTENT, BOOL}},',
        '    {"EplLeadStartAlert", {PERSISTENT, BOOL}},',
        '    {"EplDisableNoGpsAlert", {PERSISTENT, BOOL}},',
        '    {"EplHighQualityVideo", {PERSISTENT, BOOL}},',
    ]
    out = src.replace(anchor, anchor + "\n" + "\n".join(keys), 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_ui_state_visuals(path: str, check_only: bool = False) -> str:
    """ui_state 每 0.2 s 刷新一次视觉设置，HUD/模型渲染直接读 ui_state.epl_visual。"""
    src = read(path)
    if "read_visual_settings" in src:
        return "already wired"
    out = src
    anchor = "from openpilot.selfdrive.ui.lib.prime_state import PrimeState\n"
    if anchor not in out:
        raise SystemExit("ui_state.py: prime_state import anchor not found")
    out = out.replace(
        anchor,
        anchor + "from openpilot.selfdrive.ui.epl_visual_settings import (\n"
                 "  DEFAULT_VISUAL_SETTINGS, read_visual_settings,\n)\n",
        1,
    )
    anchor = "    self.light_sensor: float = -1.0\n"
    if anchor not in out:
        raise SystemExit("ui_state.py: light_sensor anchor not found")
    out = out.replace(anchor, anchor + "    self.epl_visual = DEFAULT_VISUAL_SETTINGS\n", 1)
    anchor = (
        "    if time.monotonic() - self._param_update_time > 5.0:\n"
        "      self.update_params()\n"
    )
    if anchor not in out:
        raise SystemExit("ui_state.py: update param anchor not found")
    out = out.replace(
        anchor,
        "    now = time.monotonic()\n"
        "    if now - self._param_update_time > 5.0:\n"
        "      self.update_params()\n"
        "    if now - getattr(self, '_epl_visual_time', 0.0) > 0.2:\n"
        "      self.epl_visual = read_visual_settings(self.params)\n"
        "      self._epl_visual_time = now\n",
        1,
    )
    anchor = "    self._param_update_time = time.monotonic()\n"
    if anchor not in out:
        raise SystemExit("ui_state.py: update_params timestamp anchor not found")
    out = out.replace(anchor, anchor + "    self.epl_visual = read_visual_settings(self.params)\n", 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_list_view_segmented(path: str, check_only: bool = False) -> str:
    """把 0.10.x 的 MultipleButtonAction 渲染改成胶囊分段控件（均分命中）。"""
    src = read(path)
    if "draw_segmented" in src:
        return "already wired"
    out = src
    if "import math\n" not in out:
        out = out.replace("import os\n", "import math\nimport os\n", 1)
    anchor = "from openpilot.system.ui.widgets.html_render import"
    idx = out.find(anchor)
    if idx < 0:
        raise SystemExit("list_view.py: html_render import anchor not found")
    line_end = out.find("\n", idx)
    out = out[:line_end + 1] + "from openpilot.selfdrive.ui.segmented import draw_segmented, hit_index\n" + out[line_end + 1:]

    anchor = "    self._font = gui_app.font(FontWeight.MEDIUM)\n"
    cls_idx = out.index("class MultipleButtonAction")
    init_idx = out.index(anchor, cls_idx)
    out = out[:init_idx] + anchor + "    self._highlight = float(selected_index)\n" + out[init_idx + len(anchor):]

    start = out.index("  def _render(self, rect: rl.Rectangle):", out.index("class MultipleButtonAction"))
    end = out.index("\n\nclass ListItem(Widget):", start)
    block = '''  def _render(self, rect: rl.Rectangle):
    # EPL: 原来是一排独立绿按钮，改成统一的胶囊分段控件（见 openpilot/selfdrive/ui/segmented.py）
    dt = rl.get_frame_time()
    if dt > 0:
      self._highlight += (self.selected_button - self._highlight) * (1.0 - math.exp(-dt / 0.06))
    else:
      self._highlight = float(self.selected_button)

    seg_rect = rl.Rectangle(rect.x, rect.y + (rect.height - BUTTON_HEIGHT) / 2, rect.width, BUTTON_HEIGHT)
    labels = [_resolve_value(text, "") for text in self.buttons]
    draw_segmented(seg_rect, labels, self.selected_button, self._font, highlight=self._highlight)

    if not self.enabled:
      rl.draw_rectangle_rounded(seg_rect, 1.0, 24, rl.Color(0, 0, 0, 140))

  def _handle_mouse_release(self, mouse_pos: MousePos):
    # EPL: 命中区域必须与绘制一致 —— 现在是均分的胶囊分段，不是独立的定宽按钮
    seg_rect = rl.Rectangle(self._rect.x, self._rect.y + (self._rect.height - BUTTON_HEIGHT) / 2,
                            self._rect.width, BUTTON_HEIGHT)
    if not rl.check_collision_point_rec(mouse_pos, seg_rect):
      return
    index = hit_index(mouse_pos.x - seg_rect.x, seg_rect.width, len(self.buttons))
    self.selected_button = index
    if self.callback:
      self.callback(index)'''
    out = out[:start] + block + out[end:]
    if not check_only:
        write(path, out)
    return "patched"


def patch_toggles_groups(path: str, check_only: bool = False) -> str:
    """设置页 Toggles 按「驾驶 / 安全录制 / 显示」分组（玻璃卡片）。"""
    src = read(path)
    if "group_breaks" in src:
        return "already wired"
    old = "    self._scroller = Scroller(list(self._toggles.values()), line_separator=True, spacing=0)"
    if old not in src:
        raise SystemExit("toggles.py: Scroller anchor not found")
    new = (
        "    self._scroller = Scroller(\n"
        "      list(self._toggles.values()), line_separator=True, spacing=0,\n"
        "      group_breaks=[self._toggles[k] for k in ('LongitudinalPersonality', 'RecordAudio')\n"
        "                    if k in self._toggles],\n"
        "    )"
    )
    out = src.replace(old, new, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_model_renderer_visuals(path: str, check_only: bool = False) -> str:
    """模型渲染：追踪车辆数据胶囊 + 彩虹车道线。"""
    src = read(path)
    if "rainbow_lane_color" in src:
        return "already wired"
    out = src
    anchor = "from openpilot.selfdrive.ui.ui_state import ui_state\n"
    if anchor not in out:
        raise SystemExit("model_renderer.py: ui_state import anchor not found")
    out = out.replace(
        anchor,
        anchor + "from openpilot.selfdrive.ui.epl_visual_settings import (\n"
                 "  DEFAULT_VISUAL_SETTINGS, lead_data_text, rainbow_lane_color,\n)\n",
        1,
    )
    anchor = "from openpilot.system.ui.lib.application import gui_app\n"
    if anchor not in out:
        raise SystemExit("model_renderer.py: gui_app import anchor not found")
    out = out.replace(anchor, "from openpilot.system.ui.lib.application import gui_app, FontWeight\n", 1)
    anchor = "from openpilot.system.ui.lib.shader_polygon import draw_polygon, Gradient\n"
    if anchor not in out:
        raise SystemExit("model_renderer.py: shader_polygon import anchor not found")
    out = out.replace(anchor, anchor + "from openpilot.system.ui.lib.text_measure import measure_text_cached\n", 1)

    anchor = "  fill_alpha: int = 0\n"
    if anchor not in out:
        raise SystemExit("model_renderer.py: LeadVehicle anchor not found")
    out = out.replace(
        anchor,
        anchor + "  d_rel: float = 0.0\n"
                 "  v_rel: float = 0.0\n"
                 "  data_anchor: tuple[float, float] | None = None\n",
        1,
    )

    anchor = "    self._exp_gradient = Gradient(\n"
    if anchor not in out:
        raise SystemExit("model_renderer.py: init anchor not found")
    inner_end = out.index("    )\n", out.index(anchor))
    out = out[:inner_end + 6] + "    self._font_medium = gui_app.font(FontWeight.MEDIUM)\n" + out[inner_end + 6:]

    old_ret = "    return LeadVehicle(glow=glow, chevron=chevron, fill_alpha=int(fill_alpha))"
    if old_ret not in out:
        raise SystemExit("model_renderer.py: lead vehicle return anchor not found")
    out = out.replace(
        old_ret,
        "    return LeadVehicle(glow=glow, chevron=chevron, fill_alpha=int(fill_alpha),\n"
        "                       d_rel=float(d_rel), v_rel=float(v_rel),\n"
        "                       data_anchor=(float(x), float(y + sz * 1.18)))",
        1,
    )

    start = out.index("  def _draw_lane_lines(self):")
    end = out.index("  def _draw_path(self, sm):", start)
    lane_block = '''  def _draw_lane_lines(self):
    """Draw lane lines and road edges"""
    visual = getattr(ui_state, "epl_visual", DEFAULT_VISUAL_SETTINGS)
    rainbow_t = rl.get_time() if visual.rainbow_mode else 0.0
    for i, lane_line in enumerate(self._lane_lines):
      if lane_line.projected_points.size == 0:
        continue

      alpha = float(np.clip(self._lane_line_probs[i], 0.0, 0.7))
      if visual.rainbow_mode:
        r, g, b, a = rainbow_lane_color(rainbow_t, i, alpha)
        color = rl.Color(r, g, b, a)
      else:
        color = rl.Color(255, 255, 255, int(alpha * 255))
      draw_polygon(self._rect, lane_line.projected_points, color)

    for i, road_edge in enumerate(self._road_edges):
      if road_edge.projected_points.size == 0:
        continue

      alpha = np.clip(1.0 - self._road_edge_stds[i], 0.0, 1.0)
      color = rl.Color(255, 0, 0, int(alpha * 255))
      draw_polygon(self._rect, road_edge.projected_points, color)

'''
    out = out[:start] + lane_block + out[end:]

    start = out.index("  def _draw_lead_indicator(self):")
    end = out.index("  @staticmethod\n  def _get_path_length_idx", start)
    lead_block = '''  def _draw_lead_indicator(self):
    # Draw lead vehicles if available
    visual = getattr(ui_state, "epl_visual", DEFAULT_VISUAL_SETTINGS)
    mode = getattr(visual, "lead_data_mode", 0)
    metric = bool(getattr(ui_state, "is_metric", True))
    v_ego = 0.0
    if mode:
      try:
        v_ego = float(ui_state.sm["carState"].vEgo)
      except Exception:
        v_ego = 0.0
    for lead in self._lead_vehicles:
      if not lead.glow or not lead.chevron:
        continue

      rl.draw_triangle_fan(lead.glow, len(lead.glow), rl.Color(218, 202, 37, 255))
      rl.draw_triangle_fan(lead.chevron, len(lead.chevron), rl.Color(201, 34, 49, lead.fill_alpha))
      if mode and lead.data_anchor:
        text = lead_data_text(mode, lead.d_rel, lead.v_rel, v_ego, metric)
        if text:
          self._draw_lead_data_text(text, lead.data_anchor)

  def _draw_lead_data_text(self, text: str, anchor: tuple[float, float]) -> None:
    """追踪车辆下方的数据小胶囊（居中对齐在 anchor 处，限制在屏幕内）。"""
    font_size, pad_x, pad_y = 26, 12, 6
    size = measure_text_cached(self._font_medium, text, font_size)
    w, h = size.x + pad_x * 2, size.y + pad_y * 2
    x = min(max(anchor[0] - w / 2, self._rect.x + 12), self._rect.x + self._rect.width - w - 12)
    y = min(max(anchor[1], self._rect.y + 12), self._rect.y + self._rect.height - h - 12)
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 0.6, 8, rl.Color(18, 20, 24, 180))
    rl.draw_text_ex(self._font_medium, text, rl.Vector2(x + pad_x, y + pad_y),
                    font_size, 0, rl.Color(242, 244, 247, 255))

'''
    out = out[:start] + lead_block + out[end:]
    if not check_only:
        write(path, out)
    return "patched"


def patch_selfdrived_gps_alert(path: str, check_only: bool = False) -> str:
    """视觉设置关闭 GPS 丢失警报（selfdrived 判 noGps 的入口加开关）。"""
    src = read(path)
    if "EplDisableNoGpsAlert" in src:
        return "already wired"
    old = ("    if not gps_ok and self.sm['livePose'].inputsOK and (self.distance_traveled > 1500):\n"
           "      self.events.add(EventName.noGps)\n")
    if old not in src:
        raise SystemExit("selfdrived.py: noGps anchor not found")
    new = (
        "    if not gps_ok and self.sm['livePose'].inputsOK and (self.distance_traveled > 1500):\n"
        "      try:\n"
        "        disable_gps_alert = self.params.get_bool('EplDisableNoGpsAlert')\n"
        "      except Exception:\n"
        "        disable_gps_alert = False\n"
        "      if not disable_gps_alert:\n"
        "        self.events.add(EventName.noGps)\n"
    )
    out = src.replace(old, new, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_loggerd_hq(path: str, check_only: bool = False) -> str:
    """主路高清录像：EplHighQualityVideo 开启时码率提升（1080p 6M / 1440p 12M）。"""
    src = read(path)
    if "EplHighQualityVideo" in src:
        return "already wired"
    old = (
        "  static EncoderSettings MainEncoderSettings(int in_width) {\n"
        "    if (in_width <= 1344) {\n"
        "      return EncoderSettings{.encode_type = MAIN_ENCODE_TYPE, .bitrate = 5'000'000, .gop_size = 20};\n"
        "    } else {\n"
        "      return EncoderSettings{.encode_type = MAIN_ENCODE_TYPE, .bitrate = 10'000'000, .gop_size = 30};\n"
        "    }\n"
        "  }\n"
    )
    new = (
        "  static EncoderSettings MainEncoderSettings(int in_width) {\n"
        "    int bitrate_scale = 1;\n"
        "    try {\n"
        "      if (Params().getBool(\"EplHighQualityVideo\")) {\n"
        "        bitrate_scale = 2;\n"
        "      }\n"
        "    } catch (...) {}\n"
        "    if (in_width <= 1344) {\n"
        "      return EncoderSettings{.encode_type = MAIN_ENCODE_TYPE, .bitrate = 5'000'000 * bitrate_scale, .gop_size = 20};\n"
        "    } else {\n"
        "      return EncoderSettings{.encode_type = MAIN_ENCODE_TYPE, .bitrate = 10'000'000 * bitrate_scale, .gop_size = 30};\n"
        "    }\n"
        "  }\n"
    )
    if old not in src:
        raise SystemExit("loggerd.h: MainEncoderSettings anchor not found")
    out = src.replace(old, new, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_external_storage_backend(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """P2-8 外部存储后端：把 sunnypilot 的外部日志根目录/旧分段搬移/athena 读取接进 0.10.3。

    只有 /mnt/external_realdata 真的是挂载点时 deleter 才会搬移旧分段；没有插 U 盘时
    行为与官方完全一致。
    """
    results: list[tuple[str, str]] = []

    # 1) system/hardware/hw.py: Paths.log_root_external()
    p = tpath(tree, "system", "hardware", "hw.py")
    src = read(p)
    if "def log_root_external" not in src:
        old = (
            "    else:\n"
            "      return '/data/media/0/realdata/'\n"
            "\n"
            "  @staticmethod\n"
            "  def swaglog_root() -> str:\n"
        )
        new = (
            "    else:\n"
            "      return '/data/media/0/realdata/'\n"
            "\n"
            "  @staticmethod\n"
            "  def log_root_external() -> str:\n"
            "    return '/mnt/external_realdata/'\n"
            "\n"
            "  @staticmethod\n"
            "  def swaglog_root() -> str:\n"
        )
        if old not in src:
            raise SystemExit("hw.py: Paths.log_root anchor not found")
        src = src.replace(old, new, 1)
        if not check_only:
            write(p, src)
        results.append(("system/hardware/hw.py (external storage)", "patched"))
    else:
        results.append(("system/hardware/hw.py (external storage)", "already wired"))

    # 2) system/loggerd/config.py: PATH_DICT + path_type
    p = tpath(tree, "system", "loggerd", "config.py")
    src = read(p)
    if "PATH_DICT" not in src:
        old = (
            "def get_available_percent(default: float) -> float:\n"
            "  try:\n"
            "    statvfs = os.statvfs(Paths.log_root())\n"
            "    available_percent = 100.0 * statvfs.f_bavail / statvfs.f_blocks\n"
            "  except OSError:\n"
            "    available_percent = default\n"
            "\n"
            "  return available_percent\n"
            "\n"
            "\n"
            "def get_available_bytes(default: int) -> int:\n"
            "  try:\n"
            "    statvfs = os.statvfs(Paths.log_root())\n"
            "    available_bytes = statvfs.f_bavail * statvfs.f_frsize\n"
            "  except OSError:\n"
            "    available_bytes = default\n"
            "\n"
            "  return available_bytes\n"
        )
        new = (
            "PATH_DICT = {\n"
            "  \"internal\": Paths.log_root(),\n"
            "  \"external\": Paths.log_root_external()\n"
            "}\n"
            "\n"
            "def get_available_percent(default: float, path_type=\"internal\") -> float:\n"
            "  try:\n"
            "    statvfs = os.statvfs(PATH_DICT[path_type])\n"
            "    available_percent = 100.0 * statvfs.f_bavail / statvfs.f_blocks\n"
            "  except (OSError, KeyError):\n"
            "    available_percent = default\n"
            "\n"
            "  return available_percent\n"
            "\n"
            "\n"
            "def get_available_bytes(default: int, path_type=\"internal\") -> int:\n"
            "  try:\n"
            "    statvfs = os.statvfs(PATH_DICT[path_type])\n"
            "    available_bytes = statvfs.f_bavail * statvfs.f_frsize\n"
            "  except (OSError, KeyError):\n"
            "    available_bytes = default\n"
            "\n"
            "  return available_bytes\n"
        )
        if old not in src:
            raise SystemExit("loggerd/config.py: get_available anchor not found")
        src = src.replace(old, new, 1)
        if not check_only:
            write(p, src)
        results.append(("system/loggerd/config.py (external storage)", "patched"))
    else:
        results.append(("system/loggerd/config.py (external storage)", "already wired"))

    # 3) system/loggerd/deleter.py: 空间不足时把旧分段搬到外部挂载点
    p = tpath(tree, "system", "loggerd", "deleter.py")
    src = read(p)
    if "log_root_external" not in src:
        old_imports = "import os\nimport shutil\nimport threading\n"
        new_imports = "import os\nimport time\nimport shutil\nimport threading\nfrom pathlib import Path\n"
        if old_imports not in src:
            raise SystemExit("loggerd/deleter.py: imports anchor not found")
        src = src.replace(old_imports, new_imports, 1)
        old = (
            "      # remove the earliest directory we can\n"
            "      for delete_dir in sorted(dirs, key=lambda d: (d in DELETE_LAST, d in preserved_dirs)):\n"
            "        delete_path = os.path.join(Paths.log_root(), delete_dir)\n"
            "\n"
            "        if any(name.endswith(\".lock\") for name in os.listdir(delete_path)):\n"
            "          continue\n"
            "\n"
            "        try:\n"
            "          cloudlog.info(f\"deleting {delete_path}\")\n"
            "          shutil.rmtree(delete_path)\n"
            "          break\n"
            "        except OSError:\n"
            "          cloudlog.exception(f\"issue deleting {delete_path}\")\n"
            "      exit_event.wait(.1)\n"
        )
        new = (
            "      # remove the earliest directory we can\n"
            "      for delete_dir in sorted(dirs, key=lambda d: (d in DELETE_LAST, d in preserved_dirs)):\n"
            "        delete_path = os.path.join(Paths.log_root(), delete_dir)\n"
            "\n"
            "        if any(name.endswith(\".lock\") for name in os.listdir(delete_path)):\n"
            "          continue\n"
            "\n"
            "        if Path(Paths.log_root_external()).is_mount():\n"
            "          out_of_bytes_external = get_available_bytes(default=MIN_BYTES + 1, path_type=\"external\") < MIN_BYTES\n"
            "          out_of_percent_external = get_available_percent(default=MIN_PERCENT + 1, path_type=\"external\") < MIN_PERCENT\n"
            "\n"
            "          if out_of_percent_external or out_of_bytes_external:\n"
            "            dirs_external = listdir_by_creation(Paths.log_root_external())\n"
            "\n"
            "            # remove the earliest external directory we can\n"
            "            for delete_dir_external in sorted(dirs_external):\n"
            "              delete_path_external = os.path.join(Paths.log_root_external(), delete_dir_external)\n"
            "              try:\n"
            "                cloudlog.warning(f\"deleting {delete_path_external}\")\n"
            "                shutil.rmtree(delete_path_external)\n"
            "                break\n"
            "              except OSError:\n"
            "                cloudlog.exception(f\"issue deleting {delete_path_external}\")\n"
            "\n"
            "          # move directory from internal to external\n"
            "          path_external = os.path.join(Paths.log_root_external(), delete_dir)\n"
            "          try:\n"
            "            cloudlog.warning(f\"moving {delete_path} to {path_external}\")\n"
            "            start = time.monotonic()\n"
            "            shutil.move(delete_path, path_external)\n"
            "            cloudlog.warning(f\"moved {delete_path} to {path_external} in {time.monotonic() - start:.2f}s\")\n"
            "            break\n"
            "          except Exception:\n"
            "            cloudlog.error(f\"issue moving {delete_path} to {path_external}\")\n"
            "            try:\n"
            "              cloudlog.warning(f\"deleting {delete_path}\")\n"
            "              shutil.rmtree(delete_path)\n"
            "              break\n"
            "            except OSError:\n"
            "              cloudlog.exception(f\"issue deleting {delete_path}\")\n"
            "          continue\n"
            "\n"
            "        try:\n"
            "          cloudlog.info(f\"deleting {delete_path}\")\n"
            "          shutil.rmtree(delete_path)\n"
            "          break\n"
            "        except OSError:\n"
            "          cloudlog.exception(f\"issue deleting {delete_path}\")\n"
            "      exit_event.wait(.1)\n"
        )
        if old not in src:
            raise SystemExit("loggerd/deleter.py: deleter loop anchor not found")
        src = src.replace(old, new, 1)
        if not check_only:
            write(p, src)
        results.append(("system/loggerd/deleter.py (external storage)", "patched"))
    else:
        results.append(("system/loggerd/deleter.py (external storage)", "already wired"))

    # 4) system/athena/athenad.py: 列表/下载同时查外部挂载点
    p = tpath(tree, "system", "athena", "athenad.py")
    src = read(p)
    if "log_root_external" not in src:
        old_scan = (
            "def scan_dir(path: str, prefix: str) -> list[str]:\n"
            "  files = []\n"
            "  # only walk directories that match the prefix\n"
            "  # (glob and friends traverse entire dir tree)\n"
            "  with os.scandir(path) as i:\n"
            "    for e in i:\n"
            "      rel_path = os.path.relpath(e.path, Paths.log_root())\n"
            "      if e.is_dir(follow_symlinks=False):\n"
            "        # add trailing slash\n"
            "        rel_path = os.path.join(rel_path, '')\n"
            "        # if prefix is a partial dir name, current dir will start with prefix\n"
            "        # if prefix is a partial file name, prefix with start with dir name\n"
            "        if rel_path.startswith(prefix) or prefix.startswith(rel_path):\n"
            "          files.extend(scan_dir(e.path, prefix))\n"
            "      else:\n"
            "        if rel_path.startswith(prefix):\n"
            "          files.append(rel_path)\n"
            "  return files\n"
            "\n"
            "@dispatcher.add_method\n"
            "def listDataDirectory(prefix='') -> list[str]:\n"
            "  return scan_dir(Paths.log_root(), prefix)\n"
        )
        new_scan = (
            "def scan_dir(path: str, prefix: str, base: str) -> list[str]:\n"
            "  files = []\n"
            "  # only walk directories that match the prefix\n"
            "  # (glob and friends traverse entire dir tree)\n"
            "  with os.scandir(path) as i:\n"
            "    for e in i:\n"
            "      rel_path = os.path.relpath(e.path, base)\n"
            "      if e.is_dir(follow_symlinks=False):\n"
            "        # add trailing slash\n"
            "        rel_path = os.path.join(rel_path, '')\n"
            "        # if prefix is a partial dir name, current dir will start with prefix\n"
            "        # if prefix is a partial file name, prefix with start with dir name\n"
            "        if rel_path.startswith(prefix) or prefix.startswith(rel_path):\n"
            "          files.extend(scan_dir(e.path, prefix, base))\n"
            "      else:\n"
            "        if rel_path.startswith(prefix):\n"
            "          files.append(rel_path)\n"
            "  return files\n"
            "\n"
            "@dispatcher.add_method\n"
            "def listDataDirectory(prefix='') -> list[str]:\n"
            "  internal_files = scan_dir(Paths.log_root(), prefix, Paths.log_root())\n"
            "  try:\n"
            "    external_files = scan_dir(Paths.log_root_external(), prefix, Paths.log_root_external())\n"
            "  except FileNotFoundError:\n"
            "    external_files = []\n"
            "  return sorted(set(internal_files + external_files))\n"
        )
        if old_scan not in src:
            raise SystemExit("athenad.py: scan_dir/listDataDirectory anchor not found")
        src = src.replace(old_scan, new_scan, 1)
        old_upload = (
            "    path = os.path.join(Paths.log_root(), file.fn)\n"
            "    if not os.path.exists(path) and not os.path.exists(strip_zst_extension(path)):\n"
            "      failed.append(file.fn)\n"
            "      continue\n"
        )
        new_upload = (
            "    path_internal = os.path.join(Paths.log_root(), file.fn)\n"
            "    path_external = os.path.join(Paths.log_root_external(), file.fn)\n"
            "    if os.path.exists(path_internal) or os.path.exists(strip_zst_extension(path_internal)):\n"
            "      path = path_internal\n"
            "    elif os.path.exists(path_external) or os.path.exists(strip_zst_extension(path_external)):\n"
            "      path = path_external\n"
            "    else:\n"
            "      failed.append(file.fn)\n"
            "      continue\n"
        )
        if old_upload not in src:
            raise SystemExit("athenad.py: uploadFilesToUrls path anchor not found")
        src = src.replace(old_upload, new_upload, 1)
        if not check_only:
            write(p, src)
        results.append(("system/athena/athenad.py (external storage)", "patched"))
    else:
        results.append(("system/athena/athenad.py (external storage)", "already wired"))

    return results


def patch_force_offroad_backend(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """强制下线/上线（Always Offroad / OffroadMode）后端接线。

    - params_keys.h 增加 CLEAR_ON_MANAGER_START 的 OffroadMode，manager 重启自动退出，避免卡在离线。
    - hardwared 把 OffroadMode 并入上下线条件：开启后无论点火与否都保持 offroad。
    - pandad 直接读取 OffroadMode，不等 hardwared 写 IsOnroad，立即切回 offroad 安全模式。
    """
    results: list[tuple[str, str]] = []

    # 1) common/params_keys.h
    p = tpath(tree, "common", "params_keys.h")
    src = read(p)
    if '"OffroadMode"' not in src:
        old = '    {"IsOnroad", {PERSISTENT, BOOL}},\n'
        new = old + '    {"OffroadMode", {CLEAR_ON_MANAGER_START, BOOL}},\n'
        if old not in src:
            raise SystemExit("params_keys.h: IsOnroad anchor not found")
        src = src.replace(old, new, 1)
        if not check_only:
            write(p, src)
        results.append(("common/params_keys.h (force offroad)", "patched"))
    else:
        results.append(("common/params_keys.h (force offroad)", "already wired"))

    # 2) system/hardware/hardwared.py
    p = tpath(tree, "system", "hardware", "hardwared.py")
    src = read(p)
    if "not_always_offroad" not in src:
        old_init = (
            "  onroad_conditions: dict[str, bool] = {\n"
            "    \"ignition\": False,\n"
            "    \"not_onroad_cycle\": True,\n"
            "    \"device_temp_good\": True,\n"
            "  }\n"
        )
        new_init = (
            "  onroad_conditions: dict[str, bool] = {\n"
            "    \"ignition\": False,\n"
            "    \"not_onroad_cycle\": True,\n"
            "    \"device_temp_good\": True,\n"
            "    \"not_always_offroad\": True,\n"
            "  }\n"
        )
        old_loop = (
            "  while not end_event.is_set():\n"
            "    sm.update(PANDA_STATES_TIMEOUT)\n"
            "\n"
            "    pandaStates = sm['pandaStates']\n"
        )
        new_loop = (
            "  while not end_event.is_set():\n"
            "    sm.update(PANDA_STATES_TIMEOUT)\n"
            "\n"
            "    offroad_mode = params.get_bool(\"OffroadMode\")\n"
            "    onroad_conditions[\"not_always_offroad\"] = not offroad_mode\n"
            "\n"
            "    pandaStates = sm['pandaStates']\n"
        )
        old_startup = '    startup_conditions["not_uninstalling"] = not params.get_bool("DoUninstall")\n'
        new_startup = old_startup + '    startup_conditions["not_always_offroad"] = not offroad_mode\n'
        for anchor, old in (("onroad_conditions init", old_init), ("loop anchor", old_loop),
                            ("startup_conditions", old_startup)):
            if old not in src:
                raise SystemExit(f"hardwared.py: {anchor} not found")
        src = src.replace(old_init, new_init, 1)
        src = src.replace(old_loop, new_loop, 1)
        src = src.replace(old_startup, new_startup, 1)
        if not check_only:
            write(p, src)
        results.append(("system/hardware/hardwared.py (force offroad)", "patched"))
    else:
        results.append(("system/hardware/hardwared.py (force offroad)", "already wired"))

    # 3) selfdrive/pandad/pandad.cc
    p = tpath(tree, "selfdrive", "pandad", "pandad.cc")
    src = read(p)
    if '!params.getBool("OffroadMode")' not in src:
        old = '      is_onroad = params.getBool("IsOnroad");\n'
        new = '      is_onroad = params.getBool("IsOnroad") && !params.getBool("OffroadMode");\n'
        if old not in src:
            raise SystemExit("pandad.cc: is_onroad anchor not found")
        src = src.replace(old, new, 1)
        if not check_only:
            write(p, src)
        results.append(("selfdrive/pandad/pandad.cc (force offroad)", "patched"))
    else:
        results.append(("selfdrive/pandad/pandad.cc (force offroad)", "already wired"))

    return results


UI_SRC = os.path.join(REPO, "src", "features", "ui")
ASSETS_SRC = os.path.join(REPO, "design")


def copy_ui(tree: str, check_only: bool = False) -> list[str]:
    """拷设置页/行车界面组件、0.10.x 适配模板与资产。"""
    pairs = [
        ("assist.py", os.path.join("selfdrive", "ui", "layouts", "settings", "assist.py")),
        ("visuals.py", os.path.join("selfdrive", "ui", "layouts", "settings", "visuals.py")),
        ("onroad_chip.py", os.path.join("selfdrive", "ui", "onroad", "epl_chip.py")),
        ("chip_logic.py", os.path.join("selfdrive", "ui", "onroad", "chip_logic.py")),
        ("epl_theme.py", os.path.join("selfdrive", "ui", "epl_theme.py")),
        ("glass_panel.py", os.path.join("selfdrive", "ui", "glass_panel.py")),
        ("speed_ring.py", os.path.join("selfdrive", "ui", "speed_ring.py")),
        ("segmented.py", os.path.join("selfdrive", "ui", "segmented.py")),
        ("epl_visual_settings.py", os.path.join("selfdrive", "ui", "epl_visual_settings.py")),
    ]
    if SUB:
        # 1.0 树已暂停开发：模型面板不再往 1.0 树同步，避免把 0.10.x 分体模型逻辑带过去。
        pass
    else:
        pairs += [
            ("trip.py", os.path.join("selfdrive", "ui", "layouts", "settings", "trip.py")),
            ("dongle_restore.py", os.path.join("selfdrive", "ui", "layouts", "settings", "dongle_restore.py")),
            ("models.py", os.path.join("selfdrive", "ui", "layouts", "settings", "models.py")),
            ("software.py", os.path.join("selfdrive", "ui", "layouts", "settings", "software.py")),
            ("developer.py", os.path.join("selfdrive", "ui", "layouts", "settings", "developer.py")),
            ("device.py", os.path.join("selfdrive", "ui", "layouts", "settings", "device.py")),
            ("external_storage.py", os.path.join("selfdrive", "ui", "external_storage.py")),
            ("vehicle.py", os.path.join("selfdrive", "ui", "layouts", "settings", "vehicle.py")),
            ("torque_tuning.py", os.path.join("selfdrive", "ui", "layouts", "settings", "torque_tuning.py")),
            ("tuning_curve.py", os.path.join("selfdrive", "ui", "tuning_curve.py")),
            ("steer_limit_test.py", os.path.join("selfdrive", "ui", "steer_limit_test.py")),
            ("crash_logs.py", os.path.join("selfdrive", "ui", "crash_logs.py")),
            ("hud_renderer_010.py", os.path.join("selfdrive", "ui", "onroad", "hud_renderer.py")),
            ("settings_010.py", os.path.join("selfdrive", "ui", "layouts", "settings", "settings.py")),
            ("scroller_tici_010.py", os.path.join("system", "ui", "widgets", "scroller_tici.py")),
        ]
    lines = []
    for name, rel in pairs:
        src = os.path.join(UI_SRC, name)
        dst = os.path.join(tree, SUB, rel)
        rel_posix = rel.replace(os.sep, "/")
        if os.path.exists(dst) and read(dst) == read(src):
            lines.append(f"up to date   {rel_posix}")
            continue
        if not check_only:
            shutil.copyfile(src, dst)
        lines.append(f"copied       {rel_posix}")

    asset_pairs = [("logo/mark-512.png", "images/epl_mark.png")]
    for icon in sorted(os.listdir(os.path.join(ASSETS_SRC, "icons"))):
        if icon.startswith("epl_nav_") and icon.endswith(".png"):
            asset_pairs.append((os.path.join("icons", icon), os.path.join("icons", icon)))
    for src_rel, dst_rel in asset_pairs:
        src = os.path.join(ASSETS_SRC, src_rel)
        dst = os.path.join(tree, SUB, "selfdrive", "assets", dst_rel)
        rel_posix = os.path.join("selfdrive", "assets", dst_rel).replace(os.sep, "/")
        if not os.path.exists(src):
            continue
        if os.path.exists(dst) and open(dst, "rb").read() == open(src, "rb").read():
            lines.append(f"up to date   {rel_posix}")
            continue
        if not check_only:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
        lines.append(f"copied       {rel_posix}")
    return lines


def patch_hud(path: str, check_only: bool = False) -> str:
    """在 HUD 里挂上角标渲染器。

    角标挂在 HUD 而不是 onroad 布局上：HUD 的 rect 就是整屏，坐标换算最少，
    而且它已经在每帧更新车速/限速，多挂一个 Widget 没有额外代价。
    """
    src = read(path)
    if "EplChipRenderer" in src:
        return "already wired"

    out = src
    # 0.10.3 有 exp_button；1.0 去掉了那个按钮，退回 Widget 的 import 行
    anchor = "from openpilot.selfdrive.ui.onroad.exp_button import ExpButton"
    if anchor not in out:
        anchor = "from openpilot.system.ui.widgets import Widget"
    if anchor not in out:
        raise SystemExit("hud_renderer.py: import anchor not found")
    out = out.replace(anchor, anchor + "\nfrom openpilot.selfdrive.ui.onroad.epl_chip import EplChipRenderer", 1)

    anchor = "    self._exp_button: ExpButton = ExpButton(UI_CONFIG.button_size, UI_CONFIG.wheel_icon_size)"
    if anchor not in out:
        anchor = "    self._font_medium: rl.Font = gui_app.font(FontWeight.MEDIUM)"
    if anchor not in out:
        raise SystemExit("hud_renderer.py: init anchor not found")
    out = out.replace(anchor, anchor + "\n    self._epl_chip: EplChipRenderer = EplChipRenderer()", 1)

    anchor = ("    self._exp_button.render(rl.Rectangle(button_x, button_y, "
              "UI_CONFIG.button_size, UI_CONFIG.button_size))")
    if anchor not in out:
        anchor = "    self._draw_current_speed(rect)"
    if anchor not in out:
        raise SystemExit("hud_renderer.py: render anchor not found")
    out = out.replace(anchor, anchor + "\n\n    self._epl_chip.render(rect)", 1)

    if not check_only:
        write(path, out)
    return "patched"


def patch_settings_panel(path: str, check_only: bool = False) -> str:
    """在设置页侧栏加一个 Assist 面板。

    侧栏是按 `self._panels` 的顺序自动画的，所以只要往 dict 里插一项，按钮自己就出现了。
    """
    src = read(path)
    if "AssistLayout" in src:
        return "already wired"

    out = src
    anchor = "from openpilot.selfdrive.ui.layouts.settings.developer import DeveloperLayout"
    if anchor not in out:
        raise SystemExit("settings.py: DeveloperLayout import anchor not found")
    out = out.replace(anchor, anchor + "\nfrom openpilot.selfdrive.ui.layouts.settings.assist import AssistLayout", 1)

    anchor = "  DEVELOPER = 5"
    if anchor not in out:
        raise SystemExit("settings.py: PanelType anchor not found")
    out = out.replace(anchor, anchor + "\n  ASSIST = 6", 1)

    anchor = '      PanelType.TOGGLES: PanelInfo(tr_noop("Toggles"), TogglesLayout()),'
    if anchor not in out:
        raise SystemExit("settings.py: Toggles panel anchor not found")
    out = out.replace(anchor, anchor + '\n      PanelType.ASSIST: PanelInfo(tr_noop("Assist"), AssistLayout()),', 1)

    if not check_only:
        write(path, out)
    return "patched"


def patch_settings_theme(path: str, check_only: bool = False) -> str:
    """把设置页的底色/文字色换成设计 tokens。

    只动 5 个模块级颜色常量，不碰布局和交互：官方的侧栏是一整块纯黑，和我们的
    玻璃体系放在一起会像两个程序。颜色值在接线时从 design_tokens.json 读出并写成
    字面量，避免运行时再去依赖 tokens 文件。
    """
    src = read(path)
    if "# EPL theme" in src:
        return "already wired"

    import json
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from gen_theme import parse_color  # noqa: E402

    with open(os.path.join(REPO, "design", "tokens", "design_tokens.json"), encoding="utf-8") as f:
        tokens = json.load(f)

    def color(path_keys: list[str]) -> str:
        node = tokens
        for k in path_keys:
            node = node[k]
        r, g, b, a = parse_color(node)
        return f"rl.Color({r}, {g}, {b}, {a})  # EPL theme"

    replacements = [
        ("SIDEBAR_COLOR = rl.BLACK", f"SIDEBAR_COLOR = {color(['color', 'bg', 'base'])}"),
        ("PANEL_COLOR = rl.Color(41, 41, 41, 255)", f"PANEL_COLOR = {color(['color', 'glass', 'fill'])}"),
        ("CLOSE_BTN_COLOR = rl.Color(41, 41, 41, 255)", f"CLOSE_BTN_COLOR = {color(['color', 'glass', 'fillStrong'])}"),
        ("TEXT_NORMAL = rl.Color(128, 128, 128, 255)", f"TEXT_NORMAL = {color(['color', 'text', 'tertiary'])}"),
        ("TEXT_SELECTED = rl.WHITE", f"TEXT_SELECTED = {color(['color', 'text', 'primary'])}"),
    ]

    out = src
    for old, new in replacements:
        if old not in out:
            raise SystemExit(f"settings.py: color anchor not found: {old}")
        out = out.replace(old, new, 1)

    if not check_only:
        write(path, out)
    return "themed"


def patch_sidebar_glass(path: str, check_only: bool = False) -> str:
    """侧栏从"贴边纯黑"改成"留边的圆角玻璃"，选中项加底色。

    对应预览页的 `.rail`：left/top/bottom 各 16（CSS，实机 32）、radius-lg 24（实机 48）。
    raylib 的 roundness 是相对半径，radius = roundness * min(w, h) / 2，所以这里写 0.22。
    只改绘制，不动任何命中矩形 —— 按钮位置和之前完全一致。
    """
    src = read(path)
    if "EPL glass rail" in src:
        return "already glass"

    out = src

    anchor = "    rl.draw_rectangle_rec(rect, SIDEBAR_COLOR)"
    if anchor not in out:
        raise SystemExit("settings.py: sidebar background anchor not found")
    out = out.replace(anchor,
                      "    # EPL glass rail\n"
                      "    rail = rl.Rectangle(rect.x + 32, rect.y + 32, rect.width - 64, rect.height - 64)\n"
                      "    rl.draw_rectangle_rounded(rail, 0.22, 24, SIDEBAR_COLOR)", 1)

    anchor = "      is_selected = panel_type == self._current_panel"
    if anchor not in out:
        raise SystemExit("settings.py: nav selected anchor not found")
    out = out.replace(anchor, anchor + "\n"
                      "      if is_selected:\n"
                      "        hl = rl.Rectangle(button_rect.x - 14, button_rect.y + 8, button_rect.width + 28, button_rect.height - 16)\n"
                      "        rl.draw_rectangle_rounded(hl, 0.45, 18, rl.Color(255, 255, 255, 15))  # EPL glass rail", 1)

    if not check_only:
        write(path, out)
    return "glassed"


def patch_hud_theme(path: str, check_only: bool = False) -> str:
    """把 HUD 的 Colors 类换成设计 tokens 的取值。

    只换颜色，不改任何尺寸和绘制逻辑；类名和属性名保持不变，所以其余代码不用动。
    `_BG` 系列是把同一个强调色压成半透明底（alpha 204），保持官方的"色块 + 白字"结构。
    """
    src = read(path)
    if "# EPL theme" in src:
        return "already themed"

    import json
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from gen_theme import parse_color  # noqa: E402

    with open(os.path.join(REPO, "design", "tokens", "design_tokens.json"), encoding="utf-8") as f:
        tokens = json.load(f)

    def tok(path_keys: list[str], alpha: int | None = None) -> str:
        node = tokens
        for k in path_keys:
            node = node[k]
        r, g, b, a = parse_color(node)
        if alpha is not None:
            a = alpha
        return f"rl.Color({r}, {g}, {b}, {a})"

    body = [
        ("WHITE", tok(["color", "text", "primary"])),
        ("DISENGAGED", tok(["color", "text", "tertiary"])),
        ("OVERRIDE", tok(["color", "text", "secondary"])),
        ("ENGAGED", tok(["color", "accent", "success"])),
        ("DISENGAGED_BG", tok(["color", "bg", "scrim"])),
        ("OVERRIDE_BG", tok(["color", "glass", "fillStrong"])),
        ("ENGAGED_BG", tok(["color", "accent", "success"], 204)),
        ("GREY", tok(["color", "text", "tertiary"])),
        ("DARK_GREY", tok(["color", "state", "disabled"])),
        ("BLACK_TRANSLUCENT", tok(["color", "glass", "fillStrong"])),
        ("WHITE_TRANSLUCENT", tok(["color", "text", "primary"], 200)),
        ("BORDER_TRANSLUCENT", tok(["color", "glass", "stroke"])),
        ("HEADER_GRADIENT_START", tok(["color", "bg", "scrim"])),
        ("HEADER_GRADIENT_END", "rl.BLANK"),
    ]

    start = src.index("class Colors:")
    end = src.index("UI_CONFIG = UIConfig()")
    new_class = "class Colors:  # EPL theme: 取值见 design/tokens/design_tokens.json\n"
    for name, value in body:
        new_class += f"  {name} = {value}\n"
    new_class += "\n\n"

    out = src[:start] + new_class + src[end:]

    if not check_only:
        write(path, out)
    return "themed"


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
        # 1.0 去掉了 `and not is_release` 这一半条件
        anchor = "    if self.CP.secOcRequired:"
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


def copy_p1(tree: str, check_only: bool = False) -> list[str]:
    """拷 P1 小功能纯逻辑模块：ACC 步进 / 车道偏移。"""
    out = []
    pairs = (
        (("src", "features", "cruise", "acc_speed_step.py"), ("selfdrive", "car", "epl_acc_step.py")),
        (("src", "features", "lane_offset", "lane_offset.py"),
         ("selfdrive", "controls", "lib", "epl_lane_offset.py")),
    )
    for src_parts, dst_parts in pairs:
        src = os.path.join(REPO, *src_parts)
        dst = os.path.join(tree, SUB, *dst_parts)
        rel = "/".join(dst_parts)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   {rel}")
            continue
        if not check_only:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
        out.append(f"copied       {rel}")
    return out


def patch_params_keys_p1(path: str, check_only: bool = False) -> str:
    """注册 P1 小功能的参数键（自定义 ACC 步进 / 车道偏移 / 限速偏移 / 模型收藏筛选）。"""
    src = read(path)
    keys = (
        '{"EplAccSpeedStepEnabled", {PERSISTENT, BOOL}},',
        '{"EplAccShortStep", {PERSISTENT, INT}},',
        '{"EplAccLongStep", {PERSISTENT, INT}},',
        '{"EplLaneOffsetCm", {PERSISTENT, INT}},',
        '{"EplSpeedLimitOffset", {PERSISTENT, INT}},',
        '{"EplSpeedLimitAlert", {PERSISTENT, BOOL}},',
        '{"EplModelFavorites", {PERSISTENT, STRING}},',
        '{"EplModelFilter", {PERSISTENT, INT}},',
    )
    missing = [key for key in keys if key not in src]
    if not missing:
        return "already wired"
    anchor = '    {"EplModelClearCache", {PERSISTENT, INT}},'
    if anchor in src:
        block = "\n".join("    " + key for key in missing)
        out = src.replace(anchor, anchor + "\n" + block, 1)
    else:
        anchor = '    {"EplModelWant", {PERSISTENT, STRING}},'
        if anchor in src:
            block = "\n".join("    " + key for key in missing)
            out = src.replace(anchor, anchor + "\n" + block, 1)
        else:
            anchor = '    {"BootCount", {PERSISTENT, INT}},'
            if anchor not in src:
                raise SystemExit("params_keys.h: EplModel / BootCount anchor not found")
            block = "\n".join("    " + key for key in missing)
            out = src.replace(anchor, block + "\n" + anchor, 1)
    if not check_only:
        write(path, out)
    return "patched"


def patch_params_keys_p2(path: str, check_only: bool = False) -> str:
    """注册 P2 限速巡航参数键（EplSpeedLimitCruise）。"""
    src = read(path)
    original = src
    anchor = '    {"EplSpeedLimitAlert", {PERSISTENT, BOOL}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: EplSpeedLimitAlert anchor not found")
    for key, typ in (
        ("EplSpeedLimitCruise", "BOOL"),
        ("EplStartAccelMode", "INT"),
        ("EplStopAccelMode", "INT"),
        ("EplCurveCenteringMode", "INT"),
        ("EplCurveSpeedFactor", "INT"),
    ):
        if f'{{"{key}"' in src:
            continue
        line = f'    {{"{key}", {{PERSISTENT, {typ}}}}},'
        src = src.replace(anchor, anchor + "\n" + line, 1)
    if src == original:
        return "already wired"
    if not check_only:
        write(path, src)
    return "patched"


def patch_params_keys_p2_debug(path: str, check_only: bool = False) -> str:
    """注册 P2-7 调试增强参数键（高级控制显示 / 调参曲线 / 转向极限测试）。"""
    src = read(path)
    original = src
    anchor = '    {"EplCurveSpeedFactor", {PERSISTENT, INT}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: EplCurveSpeedFactor anchor not found")
    for key, spec in (
        ("EplShowAdvancedControls", "PERSISTENT, BOOL"),
        ("EplTuningCurveMode", "PERSISTENT, INT"),
        ("EplSteerLimitTest", "PERSISTENT, BOOL"),
        ("EplSteerLimitRounds", "PERSISTENT, INT"),
        ("EplSteerLimitReport", "PERSISTENT, STRING"),
    ):
        if f'{{"{key}"' in src:
            continue
        line = f'    {{"{key}", {{{spec}}}}},'
        src = src.replace(anchor, anchor + "\n" + line, 1)
    if src == original:
        return "already wired"
    if not check_only:
        write(path, src)
    return "patched"


def patch_params_keys_p2_dec(path: str, check_only: bool = False) -> str:
    """注册 P2-9 DEC 参数键（EplDynamicExperimentalControl）。"""
    src = read(path)
    if '{"EplDynamicExperimentalControl"' in src:
        return "already wired"
    anchor = '    {"EplSteerLimitReport", {PERSISTENT, STRING}},'
    if anchor not in src:
        anchor = '    {"EplCurveSpeedFactor", {PERSISTENT, INT}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: DEC anchor not found")
    line = '    {"EplDynamicExperimentalControl", {PERSISTENT, BOOL}},'
    src = src.replace(anchor, anchor + "\n" + line, 1)
    if not check_only:
        write(path, src)
    return "patched"


def patch_params_keys_p2_byd(path: str, check_only: bool = False) -> str:
    """注册 P2-6 BYD 车辆设定参数键（4 项，默认关闭/0 度）。"""
    src = read(path)
    original = src
    anchor = '    {"EplDynamicExperimentalControl", {PERSISTENT, BOOL}},'
    if anchor not in src:
        anchor = '    {"EplCurveSpeedFactor", {PERSISTENT, INT}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: BYD vehicle anchor not found")
    for key, spec in (
        ("EplBydForceTorqueCorrection", "PERSISTENT, BOOL"),
        ("EplBydLowTorque", "PERSISTENT, BOOL"),
        ("EplBydAngleOffsetDeg", "PERSISTENT, INT"),
        ("EplBydRadarDistance", "PERSISTENT, BOOL"),
    ):
        if f'{{"{key}"' in src:
            continue
        line = f'    {{"{key}", {{{spec}}}}},'
        src = src.replace(anchor, anchor + "\n" + line, 1)
    if src == original:
        return "already wired"
    if not check_only:
        write(path, src)
    return "patched"


def patch_params_keys_p2_torque(path: str, check_only: bool = False) -> str:
    """注册 P2-5 强制扭矩横向控制参数键（EnforceTorqueControl，默认关闭）。"""
    src = read(path)
    if '{"EnforceTorqueControl"' in src:
        return "already wired"
    anchor = '    {"EplBydRadarDistance", {PERSISTENT, BOOL}},'
    if anchor not in src:
        anchor = '    {"EplDynamicExperimentalControl", {PERSISTENT, BOOL}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: EnforceTorqueControl anchor not found")
    line = '    {"EnforceTorqueControl", {PERSISTENT, BOOL}},'
    src = src.replace(anchor, anchor + "\n" + line, 1)
    if not check_only:
        write(path, src)
    return "patched"


def patch_params_keys_p2_custom(path: str, check_only: bool = False) -> str:
    """注册 P2-8 C3-R10 扭矩自定义参数键（与 sunnypilot 同名同默认值）。"""
    src = read(path)
    anchor = '    {"EnforceTorqueControl", {PERSISTENT, BOOL}},'
    if anchor not in src:
        raise SystemExit("params_keys.h: torque custom params anchor not found")
    added = False
    for key, spec in (
        ("CustomTorqueParams", "PERSISTENT, BOOL"),
        ("LiveTorqueParamsToggle", "PERSISTENT, BOOL"),
        ("LiveTorqueParamsRelaxedToggle", "PERSISTENT, BOOL"),
        ("TorqueParamsOverrideEnabled", 'PERSISTENT, BOOL, "0"'),
        ("TorqueParamsOverrideFriction", 'PERSISTENT, FLOAT, "0.1"'),
        ("TorqueParamsOverrideLatAccelFactor", 'PERSISTENT, FLOAT, "2.5"'),
    ):
        if f'{{"{key}"' in src:
            continue
        line = f'    {{"{key}", {{{spec}}}}},'
        src = src.replace(anchor, anchor + "\n" + line, 1)
        anchor = line
        added = True
    if not added:
        return "already wired"
    if not check_only:
        write(path, src)
    return "patched"


def patch_byd_vehicle_port(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """P2-6：给 0.10.x 的 BYD 端口接上车辆设定项（默认关闭时行为不变）。"""
    name = "opendbc/car/byd (P2-6 vehicle settings)"
    if SUB:
        return [(name, MODELS_SKIP)]
    byd_dir = os.path.join(tree, "opendbc_repo", "opendbc", "car", "byd")
    if not os.path.isdir(byd_dir):
        byd_dir = os.path.join(tree, "opendbc", "car", "byd")
    if not os.path.isdir(byd_dir):
        raise SystemExit(f"BYD opendbc dir not found under {tree}")
    changed = False

    # interface.py：补 PT_RADAR_CAR 导入 + 雷达测距开关
    p = os.path.join(byd_dir, "interface.py")
    src = read(p)
    if "EPL P2-6" not in src:
        old_import = ("from opendbc.car.byd.values import CAR, CanBus, BydSafetyFlags, MPC_ACC_CAR, "
                      "TORQUE_LAT_CAR, EXP_LONG_CAR, OWN_CAR, \\")
        if old_import in src and "PT_RADAR_CAR" not in src.split("from opendbc.car.byd.carcontroller")[0]:
            src = src.replace(old_import, old_import + "\n                PT_RADAR_CAR, \\", 1)
        old = ("    # disable simple pt radar due to mpc solver issue in official OP. It works with carrot/sunny/forg.\n"
               "    ret.radarUnavailable = candidate not in PT_RADAR_CAR\n")
        new = ("    # disable simple pt radar due to mpc solver issue in official OP. It works with carrot/sunny/forg.\n"
               "    # EPL P2-6：打开「雷达测距」时允许唐 DM-i 启用前向 RadarInterface（重启 card 生效）。\n"
               "    radar_distance = False\n"
               "    try:\n"
               "      from opendbc.car.byd.byd_vehicle_settings import read_byd_radar_distance_enabled\n"
               "      radar_distance = read_byd_radar_distance_enabled()\n"
               "    except Exception:\n"
               "      radar_distance = False\n"
               "    radar_capable = candidate in PT_RADAR_CAR or (candidate == CAR.BYD_TANG_DMI_21 and radar_distance)\n"
               "    ret.radarUnavailable = not radar_capable\n")
        if old not in src:
            raise SystemExit(f"interface.py: radar anchor not found in {p}")
        src = src.replace(old, new, 1)
        changed = True
        if not check_only:
            write(p, src)

    # carcontroller.py：强制扭矩修正 / 强制低扭限幅
    p = os.path.join(byd_dir, "carcontroller.py")
    src = read(p)
    if "byd_vehicle_settings" not in src:
        src = src.replace(
            "from opendbc.car.byd.values import CarControllerParams",
            "from opendbc.car.byd.values import CarControllerParams\n"
            "from opendbc.car.byd.byd_vehicle_settings import BydVehicleParamReader, apply_low_torque_limit, force_torque_trim",
            1,
        )
    if "self.epl_byd_vehicle" not in src:
        src = src.replace(
            "    self.last_steer_frame = 0\n",
            "    self.last_steer_frame = 0\n"
            "    self.epl_byd_vehicle = BydVehicleParamReader()\n"
            "    self.epl_byd_trim_frame = 0\n",
            1,
        )
    if "epl_settings = self.epl_byd_vehicle.get()" not in src:
        src = src.replace(
            "      apply_torque = 0\n",
            "      apply_torque = 0\n"
            "      epl_settings = self.epl_byd_vehicle.get()\n",
            1,
        )
    if "epl_settings.low_torque" not in src:
        old = "          new_steer = int(round(new_steer_pu * CarControllerParams.STEER_MAX))\n"
        new = (old +
               "          if epl_settings.low_torque:\n"
               "            new_steer = apply_low_torque_limit(new_steer, CarControllerParams.STEER_MAX)\n")
        if old not in src:
            raise SystemExit(f"carcontroller.py: low torque anchor not found in {p}")
        src = src.replace(old, new, 1)
    if "epl_settings.force_torque_correction" not in src:
        old = ("          apply_torque = apply_driver_steer_torque_limits(new_steer, self.apply_torque_last,\n"
               "                                                          CS.out.steeringTorque, CarControllerParams)\n")
        new = (old +
               "          if epl_settings.force_torque_correction:\n"
               "            self.epl_byd_trim_frame += 1\n"
               "            apply_torque = int(apply_torque) + force_torque_trim(self.epl_byd_trim_frame)\n"
               "          else:\n"
               "            self.epl_byd_trim_frame = 0\n"
               "          if epl_settings.low_torque:\n"
               "            apply_torque = apply_low_torque_limit(apply_torque, CarControllerParams.STEER_MAX)\n")
        if old not in src:
            raise SystemExit(f"carcontroller.py: torque correction anchor not found in {p}")
        src = src.replace(old, new, 1)
    if "epl_byd_vehicle" in src and "epl_settings.force_torque_correction" in src and changed is False:
        # 判断是否真正需要写：用标记组合判断
        pass
    if "epl_settings.force_torque_correction" in src and "epl_settings.low_torque" in src and "epl_byd_vehicle" in src:
        if not check_only and src != read(p):
            write(p, src)
            changed = True
        elif src != read(p):
            changed = True

    # latcontrol_angle.py：角度控制器偏移（仅 BYD 角度控制车型）
    p_lat = tpath(tree, "selfdrive", "controls", "lib", "latcontrol_angle.py")
    src = read(p_lat)
    if "epl_byd_vehicle" not in src:
        anchor1 = "    self.use_steer_limited_by_safety = CP.brand == \"tesla\"\n"
        add1 = (anchor1 +
                "    # EPL P2-6：BYD 角度控制器偏移（仅角度控制车型生效；扭矩车型不会走这里）\n"
                "    self.epl_byd_vehicle = None\n"
                "    if CP.brand == \"byd\":\n"
                "      try:\n"
                "        from opendbc.car.byd.byd_vehicle_settings import BydVehicleParamReader\n"
                "        self.epl_byd_vehicle = BydVehicleParamReader()\n"
                "      except Exception:\n"
                "        self.epl_byd_vehicle = None\n")
        if anchor1 not in src:
            raise SystemExit("latcontrol_angle.py: init anchor not found")
        src = src.replace(anchor1, add1, 1)
        anchor2 = "      angle_steers_des += params.angleOffsetDeg\n"
        add2 = (anchor2 +
                "      if self.epl_byd_vehicle is not None:\n"
                "        angle_steers_des += self.epl_byd_vehicle.get().angle_offset_deg\n")
        if anchor2 not in src:
            raise SystemExit("latcontrol_angle.py: update anchor not found")
        src = src.replace(anchor2, add2, 1)
        changed = True
        if not check_only:
            write(p_lat, src)

    return [(name, "patched" if changed else "already wired")]


def copy_p2(tree: str, check_only: bool = False) -> list[str]:
    """拷 P2 纯逻辑模块：智能巡航-限速、起步/停车档位、BYD 车辆设定。"""
    out = []
    pairs = [
        (("src", "features", "cruise", "speed_limit_cruise.py"),
         ("selfdrive", "car", "epl_speed_limit_cruise.py")),
        (("src", "features", "cruise", "accel_profile.py"),
         ("selfdrive", "controls", "lib", "epl_accel_profile.py")),
        (("src", "features", "cruise", "curve_control.py"),
         ("selfdrive", "controls", "lib", "epl_curve_control.py")),
        (("src", "features", "cruise", "dynamic_experimental_control.py"),
         ("selfdrive", "controls", "lib", "epl_dec.py")),
        (("src", "features", "torque_tuning", "epl_torque_tuning.py"),
         ("selfdrive", "controls", "lib", "epl_torque_tuning.py")),
    ]
    if not SUB:
        pairs.append((
            ("src", "byd-port", "files", "opendbc", "car", "byd", "byd_vehicle_settings.py"),
            ("opendbc_repo", "opendbc", "car", "byd", "byd_vehicle_settings.py"),
        ))
        pairs.append((
            ("src", "byd-port", "files", "opendbc", "car", "byd", "byd_lateral_control.py"),
            ("opendbc_repo", "opendbc", "car", "byd", "byd_lateral_control.py"),
        ))
    for src_rel, dst_rel in pairs:
        src = os.path.join(REPO, *src_rel)
        dst = os.path.join(tree, SUB, *dst_rel)
        rel = "/".join(dst_rel)
        if os.path.exists(dst) and read(dst) == read(src):
            out.append(f"up to date   {rel}")
        else:
            if not check_only:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(src, dst)
            out.append(f"copied       {rel}")
    return out


def patch_latcontrol_curve_centering(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """latcontrol_torque.py：弯道居中增强（默认关闭 = 增益 1.0，逐位不变）。"""
    name = "selfdrive/controls/lib/latcontrol_torque.py (curve centering)"
    if SUB:
        return [(name, MODELS_SKIP)]
    path = tpath(tree, "selfdrive", "controls", "lib", "latcontrol_torque.py")
    src = read(path)
    if "epl_curve_centering_gain" in src:
        return [(name, "already wired")]
    import_anchor = "from openpilot.common.pid import PIDController"
    if import_anchor not in src:
        raise SystemExit("latcontrol_torque.py: PIDController import anchor not found")
    src = src.replace(
        import_anchor,
        import_anchor + "\nfrom openpilot.selfdrive.controls.lib.epl_curve_control import "
                       "epl_curve_centering_gain, boost_feedback as epl_boost_feedback  "
                       "# EPL curve control",
        1,
    )
    anchor = (
        "      output_lataccel = self.pid.update(pid_log.error, speed=CS.vEgo, feedforward=ff, freeze_integrator=freeze_integrator)\n"
        "      output_torque = self.torque_from_lateral_accel(output_lataccel, self.torque_params)"
    )
    if anchor not in src:
        raise SystemExit("latcontrol_torque.py: pid.update anchor not found")
    replacement = (
        "      output_lataccel = self.pid.update(pid_log.error, speed=CS.vEgo, feedforward=ff, freeze_integrator=freeze_integrator)\n"
        "      # EPL curve centering: 弯道里放大反馈项（默认关闭时增益 1.0，不改变输出）\n"
        "      epl_gain = epl_curve_centering_gain(self, desired_curvature)\n"
        "      if epl_gain != 1.0:\n"
        "        output_lataccel = epl_boost_feedback(output_lataccel, self.pid.f, epl_gain,\n"
        "                                             self.pid.pos_limit, self.pid.neg_limit)\n"
        "      output_torque = self.torque_from_lateral_accel(output_lataccel, self.torque_params)"
    )
    src = src.replace(anchor, replacement, 1)
    if not check_only:
        write(path, src)
    return [(name, "patched")]


def patch_torque_tuning_backend(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """P2-8 C3-R10：把 sunnypilot Self-Tune / Custom Tuning 接到 0.10.x 后端。

    默认全部关闭时保持官方路径：
      - torqued.py：use_params 由 LiveTorqueParamsToggle 与 override 决定；
        Enforce+Relaxed 放宽边界，Enforce+Custom 替换离线基准；缓存与输出做安全校验；
      - latcontrol_torque.py：实时覆盖 LAF/friction（每 300 帧重读），
        LiveTorqueGuard 管理学习值的采用与回退；
      - controlsd.py：扭矩横向改为调用 consume_live_torque_params。
    """
    name = "selfdrive/locationd/torqued.py + latcontrol_torque.py + controlsd.py (torque tuning)"
    if SUB:
        return [(name, MODELS_SKIP)]

    results: list[tuple[str, str]] = []

    def replace_once(src: str, old: str, new: str, label: str) -> str:
        if old not in src:
            raise SystemExit(f"{label} anchor not found")
        return src.replace(old, new, 1)

    # 1) torqued.py
    path = tpath(tree, "selfdrive", "locationd", "torqued.py")
    src = read(path)
    if "_epl_update_use_params" in src:
        results.append(("selfdrive/locationd/torqued.py (torque tuning)", "already wired"))
    else:
        src = replace_once(
            src,
            "from openpilot.selfdrive.locationd.helpers import PointBuckets, ParameterEstimator, PoseCalibrator, Pose",
            "from openpilot.selfdrive.locationd.helpers import PointBuckets, ParameterEstimator, PoseCalibrator, Pose\n"
            "from openpilot.selfdrive.controls.lib.epl_torque_tuning import (\n"
            "  CUSTOM_TORQUE_PARAMS, LIVE_TORQUE_PARAMS_RELAXED, LIVE_TORQUE_PARAMS_TOGGLE,\n"
            "  TORQUE_PARAMS_OVERRIDE_ENABLED, custom_estimator_baseline, custom_sanity_bounds,\n"
            "  learning_requested, learning_values_valid, relaxed_bucket_points, safe_bool_param,\n"
            ")  # EPL torque tuning",
            "torqued.py: import",
        )
        src = replace_once(
            src,
            "    if CP.lateralTuning.which() == 'torque':\n"
            "      self.offline_friction = CP.lateralTuning.torque.friction\n"
            "      self.offline_latAccelFactor = CP.lateralTuning.torque.latAccelFactor\n"
            "\n"
            "    self.calibrator = PoseCalibrator()\n",
            "    if CP.lateralTuning.which() == 'torque':\n"
            "      self.offline_friction = CP.lateralTuning.torque.friction\n"
            "      self.offline_latAccelFactor = CP.lateralTuning.torque.latAccelFactor\n"
            "\n"
            "    self._epl_params = Params()\n"
            "    self._epl_cp = CP\n"
            "    self._epl_frame = -1\n"
            "    self._epl_live_toggle = safe_bool_param(self._epl_params, LIVE_TORQUE_PARAMS_TOGGLE)\n"
            "    self._epl_override_enabled = safe_bool_param(self._epl_params, TORQUE_PARAMS_OVERRIDE_ENABLED)\n"
            "    self._epl_enforce = safe_bool_param(self._epl_params, 'EnforceTorqueControl')\n"
            "    self._epl_init_custom_params(CP, decimated)\n"
            "\n"
            "    self.calibrator = PoseCalibrator()\n",
            "torqued.py: init",
        )
        src = replace_once(
            src,
            "  @staticmethod\n"
            "  def get_restore_key(CP, version):\n",
            "  def _epl_init_custom_params(self, CP, decimated=False):\n"
            "    self._epl_cp = CP\n"
            "    self._epl_update_use_params()\n"
            "    if self._epl_enforce:\n"
            "      if safe_bool_param(self._epl_params, LIVE_TORQUE_PARAMS_RELAXED):\n"
            "        self.min_bucket_points = relaxed_bucket_points(decimated)\n"
            "        self.factor_sanity, self.friction_sanity = custom_sanity_bounds(\n"
            "          True, True, decimated, self.factor_sanity, self.friction_sanity)\n"
            "      if safe_bool_param(self._epl_params, CUSTOM_TORQUE_PARAMS):\n"
            "        self.offline_latAccelFactor, self.offline_friction = custom_estimator_baseline(\n"
            "          True, True, self._epl_params, self.offline_latAccelFactor, self.offline_friction)\n"
            "\n"
            "  def _epl_update_use_params(self):\n"
            "    if self._epl_frame % int(3.0 / DT_MDL) == 0:\n"
            "      self._epl_live_toggle = safe_bool_param(self._epl_params, LIVE_TORQUE_PARAMS_TOGGLE)\n"
            "      self._epl_override_enabled = safe_bool_param(self._epl_params, TORQUE_PARAMS_OVERRIDE_ENABLED)\n"
            "    self.use_params = self._epl_cp.lateralTuning.which() == 'torque' and learning_requested(\n"
            "      self._epl_live_toggle, self._epl_override_enabled)\n"
            "    self._epl_frame += 1\n"
            "\n"
            "  @staticmethod\n"
            "  def get_restore_key(CP, version):\n",
            "torqued.py: helper methods",
        )
        src = replace_once(
            src,
            "    if params_cache is not None and torque_cache is not None:\n",
            "    if self.use_params and params_cache is not None and torque_cache is not None:\n",
            "torqued.py: cache gate",
        )
        src = replace_once(
            src,
            "        if self.get_restore_key(cache_CP, cache_ltp.version) == self.get_restore_key(CP, VERSION):\n"
            "          if cache_ltp.liveValid:\n"
            "            initial_params = {\n"
            "              'latAccelFactor': cache_ltp.latAccelFactorFiltered,\n"
            "              'latAccelOffset': cache_ltp.latAccelOffsetFiltered,\n"
            "              'frictionCoefficient': cache_ltp.frictionCoefficientFiltered\n"
            "            }\n"
            "          initial_params['points'] = cache_ltp.points\n"
            "          self.decay = cache_ltp.decay\n"
            "          self.filtered_points.load_points(initial_params['points'])\n"
            "          cloudlog.info(\"restored torque params from cache\")\n",
            "        if self.get_restore_key(cache_CP, cache_ltp.version) == self.get_restore_key(CP, VERSION):\n"
            "          if cache_ltp.liveValid and learning_values_valid(\n"
            "              (cache_ltp.latAccelFactorFiltered, cache_ltp.latAccelOffsetFiltered,\n"
            "               cache_ltp.frictionCoefficientFiltered),\n"
            "              (self.offline_latAccelFactor, 0., self.offline_friction)):\n"
            "            initial_params = {\n"
            "              'latAccelFactor': cache_ltp.latAccelFactorFiltered,\n"
            "              'latAccelOffset': cache_ltp.latAccelOffsetFiltered,\n"
            "              'frictionCoefficient': cache_ltp.frictionCoefficientFiltered\n"
            "            }\n"
            "            initial_params['points'] = cache_ltp.points\n"
            "            self.decay = cache_ltp.decay\n"
            "            self.filtered_points.load_points(initial_params['points'])\n"
            "            cloudlog.info(\"restored torque params from cache\")\n",
            "torqued.py: cache validation",
        )
        src = replace_once(
            src,
            "      if self.filtered_points.is_valid():\n"
            "        if any(val is None or np.isnan(val) for val in [latAccelFactor, latAccelOffset, frictionCoeff]):\n"
            "          cloudlog.exception(\"Live torque parameters are invalid.\")\n"
            "          liveTorqueParameters.liveValid = False\n"
            "          self.reset()\n"
            "        else:\n"
            "          liveTorqueParameters.liveValid = True\n"
            "          latAccelFactor = np.clip(latAccelFactor, self.min_lataccel_factor, self.max_lataccel_factor)\n"
            "          frictionCoeff = np.clip(frictionCoeff, self.min_friction, self.max_friction)\n"
            "          self.update_params({'latAccelFactor': latAccelFactor, 'latAccelOffset': latAccelOffset, 'frictionCoefficient': frictionCoeff})\n",
            "      if self.filtered_points.is_valid():\n"
            "        if not learning_values_valid((latAccelFactor, latAccelOffset, frictionCoeff),\n"
            "                                     (self.offline_latAccelFactor, 0., self.offline_friction)):\n"
            "          cloudlog.exception(\"Live torque parameters are invalid.\")\n"
            "          liveTorqueParameters.liveValid = False\n"
            "          self.reset()\n"
            "          for name, value in [('latAccelFactor', self.offline_latAccelFactor),\n"
            "                              ('latAccelOffset', 0.), ('frictionCoefficient', self.offline_friction)]:\n"
            "            self.filtered_params[name].x = value\n"
            "        else:\n"
            "          liveTorqueParameters.liveValid = True\n"
            "          latAccelFactor = np.clip(latAccelFactor, self.min_lataccel_factor, self.max_lataccel_factor)\n"
            "          frictionCoeff = np.clip(frictionCoeff, self.min_friction, self.max_friction)\n"
            "          self.update_params({'latAccelFactor': latAccelFactor, 'latAccelOffset': latAccelOffset, 'frictionCoefficient': frictionCoeff})\n",
            "torqued.py: estimate validation",
        )
        src = replace_once(
            src,
            "    liveTorqueParameters.frictionCoefficientFiltered = float(self.filtered_params['frictionCoefficient'].x)\n"
            "    liveTorqueParameters.totalBucketPoints = len(self.filtered_points)\n",
            "    liveTorqueParameters.frictionCoefficientFiltered = float(self.filtered_params['frictionCoefficient'].x)\n"
            "    filtered = (liveTorqueParameters.latAccelFactorFiltered, liveTorqueParameters.latAccelOffsetFiltered,\n"
            "                liveTorqueParameters.frictionCoefficientFiltered)\n"
            "    if not self.use_params or not learning_values_valid(filtered, (self.offline_latAccelFactor, 0., self.offline_friction)):\n"
            "      liveTorqueParameters.liveValid = False\n"
            "      liveTorqueParameters.useParams = False\n"
            "      liveTorqueParameters.latAccelFactorFiltered = self.offline_latAccelFactor\n"
            "      liveTorqueParameters.latAccelOffsetFiltered = 0.\n"
            "      liveTorqueParameters.frictionCoefficientFiltered = self.offline_friction\n"
            "    liveTorqueParameters.totalBucketPoints = len(self.filtered_points)\n",
            "torqued.py: output gate",
        )
        src = replace_once(
            src,
            "          estimator.handle_log(t, which, sm[which])\n"
            "\n"
            "    # 4Hz driven by livePose\n",
            "          estimator.handle_log(t, which, sm[which])\n"
            "\n"
            "    estimator._epl_update_use_params()\n"
            "\n"
            "    # 4Hz driven by livePose\n",
            "torqued.py: main update",
        )
        if not check_only:
            write(path, src)
        results.append(("selfdrive/locationd/torqued.py (torque tuning)", "patched"))

    # 2) latcontrol_torque.py
    path = tpath(tree, "selfdrive", "controls", "lib", "latcontrol_torque.py")
    src = read(path)
    if "_epl_live_guard" in src:
        results.append(("selfdrive/controls/lib/latcontrol_torque.py (torque tuning)", "already wired"))
    else:
        src = replace_once(
            src,
            "from openpilot.common.pid import PIDController\n",
            "from openpilot.common.pid import PIDController\n"
            "from openpilot.common.params import Params\n"
            "from openpilot.selfdrive.controls.lib.epl_torque_tuning import LiveTorqueGuard, TorqueOverride  # EPL torque tuning\n",
            "latcontrol_torque.py: import",
        )
        src = replace_once(
            src,
            "    self.torque_params = CP.lateralTuning.torque.as_builder()\n",
            "    self.torque_params = CP.lateralTuning.torque.as_builder()\n"
            "    self._epl_baseline = (self.torque_params.latAccelFactor, self.torque_params.latAccelOffset,\n"
            "                          self.torque_params.friction)\n"
            "    self._epl_params = Params()\n"
            "    self._epl_live_guard = LiveTorqueGuard(self._epl_baseline)\n"
            "    self._epl_override = TorqueOverride(self._epl_params, self._epl_baseline)\n",
            "latcontrol_torque.py: init",
        )
        src = replace_once(
            src,
            "  def update_limits(self):\n",
            "  def consume_live_torque_params(self, message, valid):\n"
            "    return self._epl_live_guard.apply(self, self._epl_params, message, valid)\n"
            "\n"
            "  def update_limits(self):\n",
            "latcontrol_torque.py: consume method",
        )
        src = replace_once(
            src,
            "  def update(self, active, CS, VM, params, steer_limited_by_safety, desired_curvature, curvature_limited, lat_delay):\n"
            "    pid_log = log.ControlsState.LateralTorqueState.new_message()\n",
            "  def update(self, active, CS, VM, params, steer_limited_by_safety, desired_curvature, curvature_limited, lat_delay):\n"
            "    if self._epl_override.step(self.torque_params):\n"
            "      self.update_limits()\n"
            "    pid_log = log.ControlsState.LateralTorqueState.new_message()\n",
            "latcontrol_torque.py: update override",
        )
        if not check_only:
            write(path, src)
        results.append(("selfdrive/controls/lib/latcontrol_torque.py (torque tuning)", "patched"))

    # 3) controlsd.py
    path = tpath(tree, "selfdrive", "controls", "controlsd.py")
    src = read(path)
    if "consume_live_torque_params" in src:
        results.append(("selfdrive/controls/controlsd.py (torque tuning)", "already wired"))
    else:
        src = replace_once(
            src,
            "    if self.CP.lateralTuning.which() == 'torque':\n"
            "      torque_params = self.sm['liveTorqueParameters']\n"
            "      if self.sm.all_checks(['liveTorqueParameters']) and torque_params.useParams:\n"
            "        self.LaC.update_live_torque_params(torque_params.latAccelFactorFiltered, torque_params.latAccelOffsetFiltered,\n"
            "                                           torque_params.frictionCoefficientFiltered)\n",
            "    if self.CP.lateralTuning.which() == 'torque':\n"
            "      torque_params = self.sm['liveTorqueParameters']\n"
            "      if hasattr(self.LaC, 'consume_live_torque_params'):  # EPL torque tuning\n"
            "        self.LaC.consume_live_torque_params(torque_params, self.sm.all_checks(['liveTorqueParameters']))\n"
            "      elif self.sm.all_checks(['liveTorqueParameters']) and torque_params.useParams:\n"
            "        self.LaC.update_live_torque_params(torque_params.latAccelFactorFiltered, torque_params.latAccelOffsetFiltered,\n"
            "                                           torque_params.frictionCoefficientFiltered)\n",
            "controlsd.py: torque tuning",
        )
        if not check_only:
            write(path, src)
        results.append(("selfdrive/controls/controlsd.py (torque tuning)", "patched"))

    return results


def patch_longitudinal_planner_curve(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """longitudinal_planner.py：弯道减速倍数（默认关闭 = 不改 v_cruise）。"""
    name = "selfdrive/controls/lib/longitudinal_planner.py (curve speed)"
    if SUB:
        return [(name, MODELS_SKIP)]
    path = tpath(tree, "selfdrive", "controls", "lib", "longitudinal_planner.py")
    src = read(path)
    if "epl_curve_speed_cap_kph" in src:
        return [(name, "already wired")]
    import_anchor = "from openpilot.selfdrive.car.cruise import V_CRUISE_MAX, V_CRUISE_UNSET"
    if import_anchor not in src:
        raise SystemExit("longitudinal_planner.py: cruise import anchor not found")
    src = src.replace(
        import_anchor,
        import_anchor + "\nfrom openpilot.selfdrive.controls.lib.epl_curve_control import "
                       "epl_curve_speed_cap_kph  # EPL curve control",
        1,
    )
    anchor = "    prev_accel_constraint = not (reset_state or sm['carState'].standstill)\n"
    if anchor not in src:
        raise SystemExit("longitudinal_planner.py: prev_accel_constraint anchor not found")
    block = (
        "    # EPL curve speed: 弯道减速倍数（默认关闭时 cap=0，不改 v_cruise）\n"
        "    if not reset_state:\n"
        "      epl_cap_kph = epl_curve_speed_cap_kph(self, sm['modelV2'].action.desiredCurvature)\n"
        "      if epl_cap_kph > 0:\n"
        "        v_cruise = min(v_cruise, epl_cap_kph * CV.KPH_TO_MS)\n"
    )
    src = src.replace(anchor, anchor + block, 1)
    if not check_only:
        write(path, src)
    return [(name, "patched")]


def patch_longitudinal_planner_dec(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """longitudinal_planner.py：DEC 车速控制模式动态切换（默认关闭 = 官方行为）。"""
    name = "selfdrive/controls/lib/longitudinal_planner.py (DEC)"
    if SUB:
        return [(name, MODELS_SKIP)]
    path = tpath(tree, "selfdrive", "controls", "lib", "longitudinal_planner.py")
    src = read(path)
    if "epl_dec_experimental" in src:
        return [(name, "already wired")]
    import_anchor = ("from openpilot.selfdrive.controls.lib.epl_curve_control import "
                     "epl_curve_speed_cap_kph  # EPL curve control")
    if import_anchor not in src:
        raise SystemExit("longitudinal_planner.py: curve import anchor not found for DEC")
    src = src.replace(
        import_anchor,
        import_anchor + "\nfrom openpilot.selfdrive.controls.lib.epl_dec import "
                       "epl_dec_experimental, epl_lead_confidence  # EPL DEC",
        1,
    )
    anchor = "        v_cruise = min(v_cruise, epl_cap_kph * CV.KPH_TO_MS)\n"
    if anchor not in src:
        raise SystemExit("longitudinal_planner.py: curve speed anchor not found for DEC")
    block = (
        "    # EPL DEC: 车速控制模式动态切换（默认关闭 = 官方行为；需 ExperimentalMode 开）\n"
        "    epl_model = sm['modelV2']\n"
        "    epl_pos_x = epl_model.position.x\n"
        "    epl_pred_end_x = float(epl_pos_x[-1]) if len(epl_pos_x) > 0 else 0.0\n"
        "    epl_radar_lead = sm['radarState'].leadOne\n"
        "    epl_model_lead_prob = float(epl_model.leadsV3[0].prob) if len(epl_model.leadsV3) > 0 else 0.0\n"
        "    epl_lead_conf = epl_lead_confidence(\n"
        "      bool(epl_radar_lead.status),\n"
        "      float(epl_radar_lead.modelProb) if epl_radar_lead.status else 0.0,\n"
        "      epl_model_lead_prob)\n"
        "    epl_dec_experimental_on = epl_dec_experimental(\n"
        "      self, bool(sm['selfdriveState'].experimentalMode), v_ego, epl_pred_end_x,\n"
        "      10.0, epl_lead_conf, bool(sm['carState'].standstill), DT_MDL)\n"
        "    mode = 'blended' if epl_dec_experimental_on else 'acc'\n"
    )
    src = src.replace(anchor, anchor + block, 1)
    if not check_only:
        write(path, src)
    return [(name, "patched")]


def patch_longcontrol_accel_profile(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """longcontrol.py：起步提速 / 拟人停车档位（默认关闭 = 用 CP 原值）。"""
    name = "selfdrive/controls/lib/longcontrol.py (accel profile)"
    if SUB:
        return [(name, MODELS_SKIP)]
    path = tpath(tree, "selfdrive", "controls", "lib", "longcontrol.py")
    src = read(path)
    if "epl_accel_profile" in src:
        return [(name, "already wired")]
    import_anchor = "from openpilot.selfdrive.modeld.constants import ModelConstants"
    if import_anchor not in src:
        raise SystemExit("longcontrol.py: ModelConstants import anchor not found")
    src = src.replace(
        import_anchor,
        import_anchor + "\nfrom openpilot.selfdrive.controls.lib.epl_accel_profile import "
                       "epl_accel_profile  # EPL accel profile",
        1,
    )
    anchor = "    self.pid.neg_limit = accel_limits[0]"
    if anchor not in src:
        raise SystemExit("longcontrol.py: neg_limit anchor not found")
    block = (
        "    # EPL accel profile: 起步提速 / 拟人停车（默认关闭时与原值逐位相同）\n"
        "    epl_start_accel, epl_stop_accel = epl_accel_profile(self, self.CP.startAccel, self.CP.stopAccel)\n"
    )
    src = src.replace(anchor, block + anchor, 1)
    old_stop = "      if output_accel > self.CP.stopAccel:"
    old_start = "      output_accel = self.CP.startAccel"
    if old_stop not in src or old_start not in src:
        raise SystemExit("longcontrol.py: stopAccel/startAccel anchors not found")
    src = src.replace(old_stop, "      if output_accel > epl_stop_accel:  # EPL accel profile", 1)
    src = src.replace(old_start, "      output_accel = epl_start_accel  # EPL accel profile", 1)
    if not check_only:
        write(path, src)
    return [(name, "patched")]


def patch_card_speed_limit_cruise(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """card.py：限速巡航（默认关闭 = 完全不进入逻辑，官方行为不变）。"""
    name = "selfdrive/car/card.py (speed limit cruise)"
    if SUB:
        return [(name, MODELS_SKIP)]
    path = tpath(tree, "selfdrive", "car", "card.py")
    src = read(path)
    if "epl_speed_limit_cruise" in src and "apply_speed_limit_cruise" in src:
        return [(name, "already wired")]
    import_anchor = "from openpilot.selfdrive.car.cruise import VCruiseHelper"
    if import_anchor not in src:
        raise SystemExit("card.py: VCruiseHelper import anchor not found")
    if "import read_speed_limit_cruise_config" not in src:
        src = src.replace(
            import_anchor,
            import_anchor + "\nfrom openpilot.selfdrive.car.epl_speed_limit_cruise import "
                           "read_config as read_speed_limit_cruise_config, "
                           "apply_speed_limit_cruise, READ_EVERY as EPL_SLC_READ_EVERY  "
                           "# EPL speed limit cruise",
            1,
        )
    anchor = ("    # TODO: mirror the carState.cruiseState struct?\n"
              "    CS.vCruise = float(self.v_cruise_helper.v_cruise_kph)")
    if anchor not in src:
        raise SystemExit("card.py: CS.vCruise anchor not found")
    block = (
        "    # EasyPilot: 限速巡航（默认关闭；关闭时不进入本段逻辑）\n"
        "    epl_slc_tick = getattr(self, \"_epl_slc_tick\", 0) + 1\n"
        "    self._epl_slc_tick = epl_slc_tick\n"
        "    if epl_slc_tick == 1 or epl_slc_tick % EPL_SLC_READ_EVERY == 0:\n"
        "      try:\n"
        "        self._epl_slc_cfg = read_speed_limit_cruise_config(self.params)\n"
        "      except Exception:\n"
        "        self._epl_slc_cfg = (False, 0, 0)\n"
        "    epl_slc_enabled, epl_slc_limit, epl_slc_offset = getattr(self, \"_epl_slc_cfg\", (False, 0, 0))\n"
        "    if epl_slc_enabled:\n"
        "      apply_speed_limit_cruise(self.v_cruise_helper, epl_slc_enabled, epl_slc_limit,\n"
        "                               epl_slc_offset, self.sm['carControl'].enabled)\n"
        "\n"
    )
    if "epl_slc_tick" not in src:
        src = src.replace(anchor, block + anchor, 1)
    if not check_only:
        write(path, src)
    return [(name, "patched")]


def patch_cruise_acc_step(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """把 cruise.py 的加减速步进接到 epl_acc_step（默认关闭 = 官方行为）。"""
    name = "selfdrive/car/cruise.py (acc speed step)"
    if SUB:
        return [(name, MODELS_SKIP)]
    path = tpath(tree, "selfdrive", "car", "cruise.py")
    src = read(path)
    if "epl_acc_step" in src and "epl_acc_step(self, is_metric, long_press" in src:
        return [(name, "already wired")]
    import_anchor = "from openpilot.common.constants import CV"
    if import_anchor not in src:
        raise SystemExit("cruise.py: CV import anchor not found")
    old = "    v_cruise_delta = v_cruise_delta * (5 if long_press else 1)"
    if old not in src:
        raise SystemExit("cruise.py: v_cruise_delta anchor not found")
    if "import epl_acc_step" not in src:
        src = src.replace(
            import_anchor,
            import_anchor + "\nfrom openpilot.selfdrive.car.epl_acc_step import epl_acc_step  # EPL acc speed step",
            1,
        )
    src = src.replace(
        old,
        "    v_cruise_delta = epl_acc_step(self, is_metric, long_press, "
        "imperial_step=IMPERIAL_INCREMENT)  # EPL acc speed step",
        1,
    )
    if not check_only:
        write(path, src)
    return [(name, "patched")]


def patch_modeld_lane_offset(tree: str, check_only: bool = False) -> list[tuple[str, str]]:
    """modeld 的 desiredCurvature 叠加车道偏移量（0 = 原样，不改官方路径）。"""
    name = "selfdrive/modeld/modeld.py (lane offset)"
    if SUB:
        return [(name, MODELS_SKIP)]
    path = tpath(tree, "selfdrive", "modeld", "modeld.py")
    src = read(path)
    if "epl_lane_offset" in src and "lane_offset_cm: float = 0.0" in src \
            and "read_lane_offset_cm(params)" in src and "epl_lane_offset_cm" in src:
        return [(name, "already wired")]
    import_anchor = "from openpilot.common.params import Params"
    if import_anchor not in src:
        raise SystemExit("modeld.py: Params import anchor not found")
    if "import read_lane_offset_cm" not in src:
        src = src.replace(
            import_anchor,
            import_anchor + "\nfrom openpilot.selfdrive.controls.lib.epl_lane_offset import "
                           "lane_offset_curvature, read_lane_offset_cm  # EPL lane offset",
            1,
        )
    sig_old = "                          lat_action_t: float, long_action_t: float, v_ego: float) -> log.ModelDataV2.Action:"
    sig_new = ("                          lat_action_t: float, long_action_t: float, v_ego: float, "
               "lane_offset_cm: float = 0.0) -> log.ModelDataV2.Action:")
    if sig_old in src:
        src = src.replace(sig_old, sig_new, 1)
    elif sig_new not in src:
        raise SystemExit("modeld.py: get_action_from_model signature anchor not found")
    bias_old = ("                                                v_ego,\n"
                "                                                lat_action_t)\n"
                "    if v_ego > MIN_LAT_CONTROL_SPEED:")
    bias_new = ("                                                v_ego,\n"
                "                                                lat_action_t)\n"
                "    if lane_offset_cm:\n"
                "      desired_curvature += lane_offset_curvature(lane_offset_cm, v_ego)  # EPL lane offset\n"
                "    if v_ego > MIN_LAT_CONTROL_SPEED:")
    if bias_old in src:
        src = src.replace(bias_old, bias_new, 1)
    elif bias_new not in src:
        raise SystemExit("modeld.py: desired_curvature anchor not found")
    init_old = "  prev_action = log.ModelDataV2.Action()"
    init_new = ("  prev_action = log.ModelDataV2.Action()\n"
                "  epl_lane_offset_cm = 0.0  # EPL lane offset\n"
                "  epl_lane_offset_tick = 0")
    if init_old in src and "epl_lane_offset_cm = 0.0" not in src:
        src = src.replace(init_old, init_new, 1)
    elif "epl_lane_offset_cm = 0.0" not in src:
        raise SystemExit("modeld.py: prev_action anchor not found")
    call_old = "      action = get_action_from_model(model_output, prev_action, lat_delay + DT_MDL, long_delay + DT_MDL, v_ego)"
    call_new = ("      epl_lane_offset_tick += 1\n"
                "      if epl_lane_offset_tick % 20 == 1:\n"
                "        epl_lane_offset_cm = float(read_lane_offset_cm(params))\n"
                "      action = get_action_from_model(model_output, prev_action, lat_delay + DT_MDL, "
                "long_delay + DT_MDL, v_ego, epl_lane_offset_cm)")
    if call_old in src:
        src = src.replace(call_old, call_new, 1)
    elif call_new not in src:
        raise SystemExit("modeld.py: get_action_from_model call anchor not found")
    if not check_only:
        write(path, src)
    return [(name, "patched")]


def main() -> int:
    global SUB

    ap = argparse.ArgumentParser()
    ap.add_argument("tree", help="path to an openpilot source tree")
    ap.add_argument("--check", action="store_true", help="only verify, never write")
    ap.add_argument("--skip-ui", action="store_true",
                    help="skip UI patches (1.0's onroad/hud_renderer.py no longer has the "
                         "exp_button anchor; UI is being rewritten against 1.0 separately)")
    args = ap.parse_args()

    tree = os.path.abspath(args.tree)
    SUB = detect_sub(tree)
    targets = {
        "desire_helper.py": tpath(tree, "selfdrive", "controls", "lib", "desire_helper.py"),
        "controlsd.py": tpath(tree, "selfdrive", "controls", "controlsd.py"),
        "params_keys.h": tpath(tree, "common", "params_keys.h"),
        "card.py": tpath(tree, "selfdrive", "car", "card.py"),
        "process_config.py": tpath(tree, "system", "manager", "process_config.py"),
    }
    if not args.skip_ui:
        targets["settings.py"] = tpath(tree, "selfdrive", "ui", "layouts", "settings", "settings.py")
        targets["hud_renderer.py"] = tpath(tree, "selfdrive", "ui", "onroad", "hud_renderer.py")
        targets["ui_state.py"] = tpath(tree, "selfdrive", "ui", "ui_state.py")
        targets["model_renderer.py"] = tpath(tree, "selfdrive", "ui", "onroad", "model_renderer.py")
        targets["list_view.py"] = tpath(tree, "system", "ui", "widgets", "list_view.py")
        targets["toggles.py"] = tpath(tree, "selfdrive", "ui", "layouts", "settings", "toggles.py")
    targets["selfdrived.py"] = tpath(tree, "selfdrive", "selfdrived", "selfdrived.py")
    targets["loggerd.h"] = tpath(tree, "system", "loggerd", "loggerd.h")
    if not SUB:  # 模型选择器只接实车 0.10.3 分体模型管线
        targets["modeld.py"] = tpath(tree, "selfdrive", "modeld", "modeld.py")
    for name, p in targets.items():
        if not os.path.exists(p):
            raise SystemExit(f"missing {name}: {p}\nnot an openpilot tree?")

    print(f"tree: {tree}")
    if SUB:
        print(f"layout: openpilot 1.0 ({SUB}/ prefix)")

    ui_results = []
    if not args.skip_ui:
        if SUB:
            # 1.0：设置页/HUD 走原位补丁，模型选择器单独接
            ui_results = [
                ("selfdrive/ui/layouts/settings/settings.py", patch_settings_panel(targets["settings.py"], args.check)),
                ("selfdrive/ui/layouts/settings/settings.py", patch_settings_theme(targets["settings.py"], args.check)),
                ("selfdrive/ui/layouts/settings/settings.py", patch_sidebar_glass(targets["settings.py"], args.check)),
                ("selfdrive/ui/onroad/hud_renderer.py", patch_hud(targets["hud_renderer.py"], args.check)),
                ("selfdrive/ui/onroad/hud_renderer.py", patch_hud_theme(targets["hud_renderer.py"], args.check)),
                ("selfdrive/ui/layouts/settings/settings.py (models)",
                 patch_settings_models_panel(targets["settings.py"], args.check)),
            ]
        # 0.10.x 的 HUD/设置页/settings 由 copy_ui 拷专用模板（见 settings_010.py / hud_renderer_010.py）
        ui_results += [
            ("selfdrive/ui/ui_state.py (visuals)", patch_ui_state_visuals(targets["ui_state.py"], args.check)),
            ("selfdrive/ui/onroad/model_renderer.py (visuals)", patch_model_renderer_visuals(targets["model_renderer.py"], args.check)),
            ("system/ui/widgets/list_view.py (segmented)", patch_list_view_segmented(targets["list_view.py"], args.check)),
            ("selfdrive/ui/layouts/settings/toggles.py (groups)", patch_toggles_groups(targets["toggles.py"], args.check)),
        ]
        ui_results += [
            ("selfdrive/selfdrived/selfdrived.py (gps alert)", patch_selfdrived_gps_alert(targets["selfdrived.py"], args.check)),
            ("system/loggerd/loggerd.h (hq video)", patch_loggerd_hq(targets["loggerd.h"], args.check)),
        ]

    model_results = []
    if not SUB:
        model_results = [
            ("common/params_keys.h (models)", patch_params_keys_models(targets["params_keys.h"], args.check)),
            ("system/manager/process_config.py (models)", patch_process_config_models(targets["process_config.py"], args.check)),
        ] + check_modeld_v2(tree, args.check)
    else:
        model_results = [("model selector (0.10.x pipeline only)", MODELS_SKIP)]

    update_results = []
    if not SUB:
        update_results = [
            ("common/params_keys.h (update)", patch_params_keys_update(targets["params_keys.h"], args.check)),
            ("system/manager/process_config.py (update)", patch_process_config_update(targets["process_config.py"], args.check)),
        ]
    else:
        update_results = [("online patch updater (0.10.x only)", MODELS_SKIP)]

    results = [
        ((SUB + "/" if SUB else "") + "selfdrive/controls/lib/auto_lane_change.py", copy_module(tree, args.check)),
        ((SUB + "/" if SUB else "") + "selfdrive/controls/lib/desire_helper.py", patch_desire_helper(targets["desire_helper.py"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h", patch_params_keys(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (mads)", patch_params_keys_mads(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "selfdrive/controls/controlsd.py", patch_controlsd(targets["controlsd.py"], args.check)),
        ((SUB + "/" if SUB else "") + "selfdrive/controls/controlsd.py (alc pause)", patch_controlsd_alc(targets["controlsd.py"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (telemetry)", patch_params_keys_telemetry(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "selfdrive/controls/controlsd.py (telemetry)", patch_controlsd_telemetry(targets["controlsd.py"], args.check)),
        ((SUB + "/" if SUB else "") + "selfdrive/controls/controlsd.py (nnlc)", patch_controlsd_nnlc(targets["controlsd.py"], args.check)),
        ((SUB + "/" if SUB else "") + "selfdrive/car/card.py", patch_card(targets["card.py"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (collector)", patch_params_keys_collector(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "system/manager/process_config.py", patch_process_config(targets["process_config.py"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (calib)", patch_params_keys_calib(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "system/manager/process_config.py (calib)", patch_process_config_calib(targets["process_config.py"], args.check)),
        ((SUB + "/" if SUB else "") + "system/manager/process_config.py (trip)", patch_process_config_trip(targets["process_config.py"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (speed limit)", patch_params_keys_speed_limit(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (visuals)", patch_params_keys_visuals(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (p1)", patch_params_keys_p1(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (p2)", patch_params_keys_p2(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (p2 debug)", patch_params_keys_p2_debug(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (p2 dec)", patch_params_keys_p2_dec(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (p2 byd)", patch_params_keys_p2_byd(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (p2 torque)", patch_params_keys_p2_torque(targets["params_keys.h"], args.check)),
        ((SUB + "/" if SUB else "") + "common/params_keys.h (p2 custom)", patch_params_keys_p2_custom(targets["params_keys.h"], args.check)),
    ] + ui_results + model_results + update_results + patch_modeld_alc_edges(tree, args.check) \
      + patch_cruise_acc_step(tree, args.check) + patch_modeld_lane_offset(tree, args.check) \
      + patch_card_speed_limit_cruise(tree, args.check) \
      + patch_longcontrol_accel_profile(tree, args.check) \
      + patch_latcontrol_curve_centering(tree, args.check) \
      + patch_torque_tuning_backend(tree, args.check) \
      + patch_longitudinal_planner_curve(tree, args.check) \
      + patch_longitudinal_planner_dec(tree, args.check) \
      + patch_byd_vehicle_port(tree, args.check) \
      + patch_external_storage_backend(tree, args.check) \
      + patch_force_offroad_backend(tree, args.check)
    copies = (copy_mads(tree, args.check) + copy_telemetry(tree, args.check)
              + copy_collector(tree, args.check) + copy_calib(tree, args.check)
              + copy_trip(tree, args.check)
              + copy_p1(tree, args.check) + copy_p2(tree, args.check))
    if not SUB:
        copies += copy_models(tree, args.check)
        copies += copy_update(tree, args.check)
    if not args.skip_ui:
        copies += copy_ui(tree, args.check)
    for line in copies:
        status, _, name = line.partition("   ")
        results.append((name.strip(), status.strip()))
    bad = 0
    for name, status in results:
        print(f"  {status:<12} {name}")
        if args.check and status not in ("already wired", "already glass", "already themed", "up to date", MODELS_SKIP):
            bad += 1
    if args.check:
        print("wired" if bad == 0 else "NOT wired")
        return 0 if bad == 0 else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())