"""Scripted-timeline tests for the MADS bridge.  Run: python test_bridge.py

Each test is a little drive: engage, then whatever the scenario is about.  The
point is to pin down the behaviour that the controlsd patch will rely on.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bridge import BridgeSignals, MadsBridge  # noqa: E402
from mads import BrakeMode, MadsState  # noqa: E402

DT = 0.01


def run(bridge, seconds, **kw):
    s = BridgeSignals(**kw)
    out = bridge.update(DT, s)
    for _ in range(int(round(seconds / DT))):
        out = bridge.update(DT, s)
    return out


def engaged(**kw):
    """Press ACC once (selfdriveState.active rising) and return the bridge."""
    b = MadsBridge(brake_mode=kw.pop("brake_mode", int(BrakeMode.REMAIN_ACTIVE)),
                   require_long=kw.pop("require_long", True))
    kw.setdefault("param_on", True)
    kw.setdefault("active", True)
    out = run(b, 0.0, **kw)
    assert out.state == MadsState.enabled, out.state
    return b


def test_param_off_is_silent():
    b = MadsBridge()
    out = run(b, 1.0, param_on=False, active=True, long_active=True)
    assert out.lat_active is False
    assert out.state == MadsState.disabled


def test_engage_on_active_rising_edge():
    b = MadsBridge()
    out = run(b, 0.0, param_on=True, active=True, long_active=True)
    assert out.state == MadsState.enabled and out.lat_active


def test_lateral_survives_acc_cancel_when_safety_allows():
    """The goal of MADS: driver kills ACC, lane keeping stays.

    Needs `require_long=False`, i.e. safety firmware that no longer ties
    `controls_allowed` to AccState.
    """
    b = engaged(long_active=True, require_long=False)
    out = run(b, 2.0, param_on=True, active=False, long_active=False)
    assert out.state == MadsState.enabled, out.state
    assert out.lat_active is True
    assert out.enabled is True


def test_require_long_can_be_flipped_at_runtime():
    """The adapter sets this from MadsLatOnly every tick; flipping it must take effect."""
    b = engaged(long_active=True)
    assert run(b, 2.0, param_on=True, active=False, long_active=False).lat_active is False
    b.require_long = False
    assert run(b, 2.0, param_on=True, active=False, long_active=False).lat_active is True


def test_lateral_held_back_while_safety_needs_acc():
    """Until byd.h decouples controls_allowed, a long-off lateral request would be
    commanded by openpilot and dropped by the panda.  Memory stays, torque does not."""
    b = engaged(long_active=True)
    out = run(b, 2.0, param_on=True, active=False, long_active=False)
    assert out.state == MadsState.enabled, out.state
    assert out.lat_active is False


def test_cancel_pauses_when_long_active():
    b = engaged(long_active=True)
    out = run(b, 0.0, param_on=True, active=True, long_active=True, cancel_pressed=True)
    assert out.state == MadsState.paused
    assert out.lat_active is False
    # active still high, so no rising edge: must NOT silently re-engage
    out = run(b, 1.0, param_on=True, active=True, long_active=True)
    assert out.state == MadsState.paused


def test_cancel_hard_disables_without_long():
    b = engaged(long_active=False)
    out = run(b, 0.0, param_on=True, active=True, long_active=False, cancel_pressed=True)
    assert out.state == MadsState.disabled
    assert out.lat_active is False


def test_brake_pause_policy():
    b = engaged(long_active=True, brake_mode=int(BrakeMode.PAUSE))
    out = run(b, 0.5, param_on=True, active=True, long_active=True, brake_pressed=True)
    assert out.state == MadsState.paused
    assert out.lat_active is False


def test_brake_remain_policy_keeps_steering():
    b = engaged(long_active=True, brake_mode=int(BrakeMode.REMAIN_ACTIVE))
    out = run(b, 1.0, param_on=True, active=True, long_active=True, brake_pressed=True)
    assert out.state == MadsState.enabled and out.lat_active


def test_brake_disengage_policy():
    b = engaged(long_active=True, brake_mode=int(BrakeMode.DISENGAGE))
    out = run(b, 0.2, param_on=True, active=True, long_active=True, brake_pressed=True)
    assert out.state == MadsState.disabled


def test_driver_override_then_hand_back():
    b = engaged(long_active=True)
    out = run(b, 0.5, param_on=True, active=True, long_active=True, steering_pressed=True)
    assert out.state == MadsState.overriding
    out = run(b, 0.0, param_on=True, active=True, long_active=True, steering_pressed=False)
    assert out.state == MadsState.enabled and out.lat_active


def test_permanent_fault_kills_lateral():
    b = engaged(long_active=False)
    out = run(b, 0.0, param_on=True, active=False, long_active=False, steer_fault_perm=True)
    assert out.state == MadsState.disabled
    assert out.lat_active is False


def test_bad_steer_ratio_blocks_output_but_not_state():
    b = engaged(long_active=False)
    out = run(b, 0.0, param_on=True, active=False, long_active=False, steer_ratio_ok=False)
    assert out.state == MadsState.enabled
    assert out.lat_active is False        # never command torque on a bad ratio


def test_temp_fault_runs_soft_disable():
    b = engaged(long_active=False)
    out = run(b, 0.5, param_on=True, active=False, long_active=False, steer_fault_temp=True)
    assert out.state == MadsState.softDisabling
    out = run(b, 1.0, param_on=True, active=False, long_active=False, steer_fault_temp=True)
    assert out.state == MadsState.disabled


def test_param_flip_off_while_active():
    b = engaged(long_active=False)
    out = run(b, 0.0, param_on=False, active=False, long_active=False)
    assert out.state == MadsState.disabled and out.lat_active is False


# ------------------------------------------------------- Main cruise / UEM
def test_main_cruise_toggle_engages_and_disables():
    b = MadsBridge(require_long=False, main_cruise_allowed=True)
    out = run(b, 0.0, param_on=True, cruise_available=True)
    assert out.state == MadsState.enabled, out.state
    assert out.lat_active is True
    assert run(b, 0.5, param_on=True, cruise_available=True).state == MadsState.enabled
    out = run(b, 0.0, param_on=True, cruise_available=False)
    assert out.state == MadsState.disabled and out.lat_active is False


def test_main_cruise_toggle_off_by_default():
    b = MadsBridge(require_long=False)
    out = run(b, 0.5, param_on=True, cruise_available=True)
    assert out.state == MadsState.disabled


def test_main_cruise_off_disables_even_when_engaged_by_acc():
    b = MadsBridge(require_long=False, main_cruise_allowed=True)
    out = run(b, 0.0, param_on=True, active=True, long_active=True, cruise_available=True)
    assert out.state == MadsState.enabled
    out = run(b, 0.0, param_on=True, active=False, long_active=False, cruise_available=False)
    assert out.state == MadsState.disabled


def test_unified_survives_acc_cancel_until_manual_disable():
    b = MadsBridge(require_long=False, unified=True)
    out = run(b, 0.0, param_on=True, active=True, long_active=True, cruise_available=True)
    assert out.state == MadsState.enabled and out.lat_active
    # ACC 退出（带 cancel 键），Main 巡航仍可用：UEM 保持已接管
    out = run(b, 1.0, param_on=True, active=False, long_active=False,
              cruise_available=True, cancel_pressed=True)
    assert out.state == MadsState.enabled, out.state
    assert out.lat_active is True
    # 关掉 Main 巡航 = 手动关 MADS（BYD 无独立 LKAS 键）
    out = run(b, 0.0, param_on=True, active=False, long_active=False, cruise_available=False)
    assert out.state == MadsState.disabled and out.lat_active is False


def test_unified_still_gated_by_require_long_for_safety():
    b = MadsBridge(require_long=True, unified=True)
    run(b, 0.0, param_on=True, active=True, long_active=True, cruise_available=True)
    out = run(b, 0.5, param_on=True, active=False, long_active=False, cruise_available=True)
    assert out.state == MadsState.enabled       # 记忆保留
    assert out.lat_active is False               # 但 safety 未放开前不发扭矩
    b.require_long = False
    assert run(b, 0.0, param_on=True, active=False, long_active=False,
               cruise_available=True).lat_active is True


def test_unified_off_keeps_old_cancel_behavior():
    b = MadsBridge(require_long=False)
    run(b, 0.0, param_on=True, active=True, long_active=True)
    out = run(b, 0.0, param_on=True, active=True, long_active=True, cancel_pressed=True)
    assert out.state == MadsState.paused, out.state
    assert out.lat_active is False


def main():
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