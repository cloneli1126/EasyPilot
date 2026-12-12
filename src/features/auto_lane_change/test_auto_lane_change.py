"""Unit tests for auto_lane_change.  Run: python test_auto_lane_change.py

No openpilot / capnp / pytest dependency: plain asserts so it runs on any box.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from auto_lane_change import (  # noqa: E402
    AUTO_LANE_CHANGE_DELAYS, DIR_LEFT, DIR_NONE, DIR_RIGHT, LANE_CHANGE_SPEED_MIN, AutoLaneChange,
)

DT = 0.01
FAST = LANE_CHANGE_SPEED_MIN + 5.0
SLOW = LANE_CHANGE_SPEED_MIN - 1.0


def drive(alc, seconds, *, one_blinker=True, direction=DIR_LEFT, blindspot=False,
          steering_torque=0.0, v_ego=FAST, lateral_active=True):
    """Tick the controller; return True if any tick allowed the change."""
    fired = False
    for _ in range(int(round(seconds / DT))):
        if alc.update(DT, one_blinker=one_blinker, direction=direction, blindspot=blindspot,
                      steering_torque=steering_torque, v_ego=v_ego, lateral_active=lateral_active):
            fired = True
    return fired


def test_disabled_never_fires():
    alc = AutoLaneChange(enabled=False, delay=1.0)
    assert drive(alc, 5.0) is False
    assert alc.blocker == "disabled"


def test_zero_delay_is_stock_nudge_only():
    alc = AutoLaneChange(enabled=True, delay=0.0)
    assert drive(alc, 5.0) is False
    assert alc.is_auto is False


def test_fires_after_delay_not_before():
    alc = AutoLaneChange(enabled=True, delay=1.0)
    assert drive(alc, 0.95) is False
    assert abs(alc.timer - 0.95) < 0.02
    assert drive(alc, 0.10) is True


def test_blinker_release_resets_timer():
    alc = AutoLaneChange(enabled=True, delay=1.0)
    drive(alc, 0.8)
    assert alc.timer > 0.7
    drive(alc, 0.2, one_blinker=False)
    assert alc.timer == 0.0
    assert drive(alc, 0.9) is False      # only 0.9 s since re-arm
    assert drive(alc, 0.2) is True


def test_direction_flip_restarts_count():
    alc = AutoLaneChange(enabled=True, delay=1.0)
    drive(alc, 0.9, direction=DIR_LEFT)
    drive(alc, 0.5, direction=DIR_RIGHT)
    assert alc.blocker == "arming"       # right side only armed 0.5 s
    assert drive(alc, 0.4, direction=DIR_RIGHT) is False
    assert drive(alc, 0.2, direction=DIR_RIGHT) is True


def test_blindspot_blocks_but_keeps_timer():
    alc = AutoLaneChange(enabled=True, delay=1.0)
    drive(alc, 1.2, blindspot=True)
    assert alc.timer > 1.1               # timer kept running
    assert alc.blocker == "blindspot"
    assert drive(alc, 0.05, blindspot=False) is True


def test_slow_speed_resets():
    alc = AutoLaneChange(enabled=True, delay=1.0)
    drive(alc, 0.8, v_ego=SLOW)
    assert alc.timer == 0.0
    assert drive(alc, 2.0, v_ego=SLOW) is False


def test_lateral_inactive_resets():
    alc = AutoLaneChange(enabled=True, delay=1.0)
    drive(alc, 0.8, lateral_active=False)
    assert alc.timer == 0.0
    assert drive(alc, 2.0, lateral_active=False) is False


def test_driver_veto_resets_and_requires_release():
    alc = AutoLaneChange(enabled=True, delay=1.0)
    drive(alc, 0.8)
    assert alc.timer > 0.7
    drive(alc, 0.05, steering_torque=-2.0)   # pulls right while signalling left
    assert alc.timer == 0.0
    assert drive(alc, 1.2, steering_torque=-2.0) is False
    assert drive(alc, 1.1, steering_torque=0.0) is True


def test_torque_into_direction_is_not_a_veto():
    alc = AutoLaneChange(enabled=True, delay=0.5)
    assert drive(alc, 0.8, steering_torque=+2.0) is True


def test_right_side_symmetric():
    alc = AutoLaneChange(enabled=True, delay=0.5)
    assert drive(alc, 0.4, direction=DIR_RIGHT) is False
    assert drive(alc, 0.2, direction=DIR_RIGHT) is True
    # torque sign: + pulls left, so for a right change the veto torque is positive
    alc2 = AutoLaneChange(enabled=True, delay=0.5)
    assert drive(alc2, 1.0, direction=DIR_RIGHT, steering_torque=+2.0) is False
    alc3 = AutoLaneChange(enabled=True, delay=0.5)
    assert drive(alc3, 0.8, direction=DIR_RIGHT, steering_torque=-2.0) is True


def test_delay_table_sane():
    assert AUTO_LANE_CHANGE_DELAYS[0] == 0.0
    assert list(AUTO_LANE_CHANGE_DELAYS) == sorted(AUTO_LANE_CHANGE_DELAYS)


def test_make_from_params_without_openpilot():
    class FakeParams:
        def __init__(self, d):
            self.d = d

        def get(self, k):
            return self.d.get(k)

    alc = AutoLaneChange.make_from_params(FakeParams({"AutoLaneChangeEnabled": b"1",
                                                      "AutoLaneChangeDelayMs": b"2000"}))
    assert alc.enabled is True and alc.delay == 2.0
    # unknown/garbage values fall back, never raise
    alc2 = AutoLaneChange.make_from_params(FakeParams({"AutoLaneChangeEnabled": b"1",
                                                       "AutoLaneChangeDelayMs": b"oops"}))
    assert alc2.delay == 1.0
    # off-table value snaps to the nearest allowed delay
    alc4 = AutoLaneChange.make_from_params(FakeParams({"AutoLaneChangeEnabled": b"1",
                                                       "AutoLaneChangeDelayMs": b"1800"}))
    assert alc4.delay == 2.0
    alc3 = AutoLaneChange.make_from_params(FakeParams({}))
    assert alc3.enabled is False


def test_held_blinker_does_not_chain():
    """One blinker engagement == one change (latched until released)."""
    alc = AutoLaneChange(enabled=True, delay=0.5)
    fired = 0
    for _ in range(int(round(2.0 / DT))):
        if alc.update(DT, one_blinker=True, direction=DIR_LEFT, blindspot=False,
                      steering_torque=0.0, v_ego=FAST):
            fired += 1
    assert fired == 1, fired
    assert alc.blocker == "latched"
    # release the stalk, re-signal -> armed again
    drive(alc, 0.1, one_blinker=False)
    assert drive(alc, 0.6) is True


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