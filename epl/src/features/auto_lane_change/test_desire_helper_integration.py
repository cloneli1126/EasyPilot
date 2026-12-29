"""Integration test: patched DesireHelper + auto_lane_change, no build required.

Loads the *patched* ``selfdrive/controls/lib/desire_helper.py`` from a tree with
stubbed cereal/openpilot modules, so the real state machine is exercised on a
dev box without capnp, scons or a car.

Run: python test_desire_helper_integration.py [path-to-openpilot-tree]
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
from enum import IntEnum

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

DEFAULT_TREE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE))))
# pytest 收集用例时不会跑 main()，所以 TREE 必须在模块级就有值；
# 想测别的树就设 EASYPILOT_TREE，或按脚本方式运行时把路径作为第一个参数。
TREE = os.path.abspath(os.environ.get("EASYPILOT_TREE", DEFAULT_TREE))
DT_MDL = 0.01


# --------------------------------------------------------------------- stubs
class LaneChangeState(IntEnum):
    off = 0
    preLaneChange = 1
    laneChangeStarting = 2
    laneChangeFinishing = 3


class LaneChangeDirection(IntEnum):
    none = 0
    left = 1
    right = 2


class Desire(IntEnum):
    none = 0
    keepLeft = 1
    keepRight = 2
    laneChangeLeft = 3
    laneChangeRight = 4


def install_stubs(tree: str) -> None:
    log = types.ModuleType("cereal.log")
    log.LaneChangeState = LaneChangeState
    log.LaneChangeDirection = LaneChangeDirection
    log.Desire = Desire
    cereal = types.ModuleType("cereal")
    cereal.log = log
    sys.modules["cereal"] = cereal
    sys.modules["cereal.log"] = log

    # 1.0 的 desire_helper.py 写的是 `from openpilot.cereal import log`
    # （0.10.3 是 `from cereal import log`），两套都要能 import
    op_cereal = types.ModuleType("openpilot.cereal")
    op_cereal.log = log
    sys.modules["openpilot.cereal"] = op_cereal
    sys.modules["openpilot.cereal.log"] = log

    constants = types.ModuleType("openpilot.common.constants")
    constants.CV = types.SimpleNamespace(MPH_TO_MS=0.44704)
    realtime = types.ModuleType("openpilot.common.realtime")
    realtime.DT_MDL = DT_MDL
    for name in ("openpilot", "openpilot.common", "openpilot.selfdrive",
                 "openpilot.selfdrive.controls", "openpilot.selfdrive.controls.lib"):
        sys.modules.setdefault(name, types.ModuleType(name))
    sys.modules["openpilot.common.constants"] = constants
    sys.modules["openpilot.common.realtime"] = realtime

    # the feature module itself: register under the import name the patch uses
    spec = importlib.util.spec_from_file_location(
        "alc", os.path.join(_lib_dir(tree), "auto_lane_change.py"))
    alc = importlib.util.module_from_spec(spec)
    sys.modules["alc"] = alc          # needed by @dataclass introspection
    spec.loader.exec_module(alc)
    sys.modules["openpilot.selfdrive.controls.lib.auto_lane_change"] = alc


def _lib_dir(tree: str) -> str:
    """1.0 把源码收进 <tree>/openpilot/，0.10.x 是平铺在 <tree>/ 下。"""
    sub = "openpilot" if os.path.isdir(os.path.join(tree, "openpilot", "selfdrive")) else ""
    return os.path.join(tree, sub, "selfdrive", "controls", "lib")


def load_desire_helper(tree: str):
    path = os.path.join(_lib_dir(tree), "desire_helper.py")
    spec = importlib.util.spec_from_file_location("desire_helper_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# 不管是被 pytest 收集还是按脚本直接运行，加载 desire_helper 之前都得先装 stub。
# 早先写成 pytest fixture，本地没装 pytest 时整项直接跑不起来；install_stubs 幂等。
# 默认路径在 WSL 下不存在（H:\ 是 Windows 盘符），这时交给 main() 用显式参数重装。
if os.path.isdir(TREE):
  install_stubs(TREE)


class FakeCS:
    def __init__(self, *, left=False, right=False, lb=False, rb=False, v=30.0):
        self.leftBlinker = left
        self.rightBlinker = right
        self.leftBlindspot = lb
        self.rightBlindspot = rb
        self.vEgo = v
        self.steeringPressed = False
        self.steeringTorque = 0.0


def make_helper(mod, enabled: bool, delay: float):
    helper = mod.DesireHelper()
    # replace the param-driven controller with a deterministic one
    helper.auto_lane_change = mod.AutoLaneChange(enabled=enabled, delay=delay)
    return helper


def run(helper, cs, ticks):
    states = []
    for _ in range(ticks):
        helper.update(cs, lateral_active=True, lane_change_prob=1.0)
        states.append(helper.lane_change_state)
    return states


def test_auto_starts_change():
    mod = load_desire_helper(TREE)
    h = make_helper(mod, True, 1.0)
    cs = FakeCS(left=True)
    run(h, cs, 95)
    assert h.lane_change_state == LaneChangeState.preLaneChange, h.lane_change_state
    run(h, cs, 10)
    assert h.lane_change_state == LaneChangeState.laneChangeStarting, h.lane_change_state
    assert h.desire == Desire.laneChangeLeft, h.desire


def test_auto_disabled_keeps_stock():
    mod = load_desire_helper(TREE)
    h = make_helper(mod, False, 0.0)
    run(h, FakeCS(left=True), 300)
    assert h.lane_change_state == LaneChangeState.preLaneChange
    assert h.desire == Desire.none


def test_auto_blocked_by_blindspot():
    mod = load_desire_helper(TREE)
    h = make_helper(mod, True, 0.5)
    cs = FakeCS(left=True, lb=True)
    run(h, cs, 300)
    assert h.lane_change_state == LaneChangeState.preLaneChange
    cs.leftBlindspot = False
    run(h, cs, 2)
    assert h.lane_change_state == LaneChangeState.laneChangeStarting


def test_auto_ignored_below_speed():
    mod = load_desire_helper(TREE)
    h = make_helper(mod, True, 0.5)
    run(h, FakeCS(left=True, v=3.0), 300)
    assert h.lane_change_state == LaneChangeState.off


def test_stock_nudge_still_works():
    mod = load_desire_helper(TREE)
    h = make_helper(mod, False, 0.0)
    cs = FakeCS(left=True)
    run(h, cs, 5)
    cs.steeringPressed = True
    cs.steeringTorque = 1.0          # pull left
    run(h, cs, 2)
    assert h.lane_change_state == LaneChangeState.laneChangeStarting


def test_completes_and_disarms():
    """Full change: fade out, finish, fade in, then re-arm (no instant re-fire)."""
    mod = load_desire_helper(TREE)
    h = make_helper(mod, True, 0.5)
    cs = FakeCS(left=True)
    run(h, cs, 60)
    assert h.lane_change_state == LaneChangeState.laneChangeStarting
    # lane change in progress: lane_change_prob drops to ~0
    for _ in range(200):
        h.update(cs, lateral_active=True, lane_change_prob=0.01)
    assert h.lane_change_state in (LaneChangeState.laneChangeFinishing, LaneChangeState.preLaneChange)
    for _ in range(300):
        h.update(cs, lateral_active=True, lane_change_prob=1.0)
    # back to preLaneChange with blinker held, but timer restarted -> still pre
    assert h.lane_change_state == LaneChangeState.preLaneChange, h.lane_change_state
    assert h.auto_lane_change.timer < 0.5


def main():
    global TREE
    TREE = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TREE)
    print(f"tree: {TREE}")
    install_stubs(TREE)
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"FAIL {name}: {e!r}")
        else:
            print(f"ok   {name}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())