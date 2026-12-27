"""Unit tests for the MADS core.  Run: python test_mads.py

Plain asserts, no pytest / cereal / openpilot dependency.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mads import (  # noqa: E402
    ALERT_ENABLED, ALERT_NO_ENTRY, ALERT_OVERRIDE, ALERT_SOFT_DISABLE, BrakeMode, MadsController, MadsInputs,
    MadsState, SOFT_DISABLE_TIME,
)

DT = 0.01


def step(m, seconds=0.0, **kw):
    """Tick the controller; returns the last output."""
    out = m.update(DT, MadsInputs(**kw))
    for _ in range(int(round(seconds / DT))):
        out = m.update(DT, MadsInputs(**kw))
    return out


def engaged(m, **kw):
    """Bring the controller to `enabled` with sensible defaults."""
    kw.setdefault("enabled_param", True)
    kw.setdefault("engage", False)
    out = step(m, 0.0, **kw)
    assert out.state == MadsState.enabled, out.state
    return m


# ---------------------------------------------------------------- param switch
def test_param_off_never_engages():
    m = MadsController()
    for _ in range(500):
        out = m.update(DT, MadsInputs(enabled_param=False, engage=True, long_active=True))
    assert out.state == MadsState.disabled
    assert out.lat_active is False


def test_param_turned_off_later_drops_engagement():
    m = MadsController()
    engaged(m, engage=True)
    out = step(m, 0.0, enabled_param=False, engage=False)
    assert out.state == MadsState.disabled


# ------------------------------------------------------------------- engage
def test_engage_without_longitudinal():
    m = MadsController()
    out = step(m, 0.0, enabled_param=True, engage=True, long_active=False)
    assert out.state == MadsState.enabled
    assert out.lat_active is True
    assert out.engaged is True
    assert out.alert == ALERT_ENABLED


def test_no_entry_blocks_engage():
    m = MadsController()
    out = step(m, 0.0, enabled_param=True, engage=True, no_entry=True)
    assert out.state == MadsState.disabled
    assert out.alert == ALERT_NO_ENTRY
    # condition clears, but the press was consumed -> no silent engage
    out = step(m, 0.0, enabled_param=True, engage=False)
    assert out.state == MadsState.disabled
    # a new press works
    out = step(m, 0.0, enabled_param=True, engage=True)
    assert out.state == MadsState.enabled


def test_no_implicit_engage_by_speed_or_long():
    m = MadsController()
    for _ in range(300):
        out = m.update(DT, MadsInputs(enabled_param=True, long_active=True, engage=False))
    assert out.state == MadsState.disabled


def test_disengage_press_pauses_when_long_active():
    m = MadsController()
    engaged(m, engage=True, long_active=True)
    out = step(m, 0.0, enabled_param=True, disengage=True, long_active=True)
    assert out.state == MadsState.paused
    assert out.lat_active is False
    assert out.engaged is True


def test_disengage_press_disables_when_lat_only():
    m = MadsController()
    engaged(m, engage=True, long_active=False)
    out = step(m, 0.0, enabled_param=True, disengage=True, long_active=False)
    assert out.state == MadsState.disabled


def test_resume_from_paused():
    m = MadsController()
    engaged(m, engage=True, long_active=True)
    step(m, 0.0, enabled_param=True, disengage=True, long_active=True)
    assert m.state == MadsState.paused
    out = step(m, 0.0, enabled_param=True, engage=True, long_active=True)
    assert out.state == MadsState.enabled


# ------------------------------------------------------------------- braking
def test_brake_pause_keeps_memory():
    m = MadsController()
    engaged(m, engage=True, long_active=True)
    out = step(m, 0.5, enabled_param=True, brake=True, long_active=True, brake_mode=BrakeMode.PAUSE)
    assert out.state == MadsState.paused
    assert out.lat_active is False
    # release + press LKAS again -> back
    out = step(m, 0.0, enabled_param=True, engage=True, long_active=True)
    assert out.state == MadsState.enabled


def test_brake_pause_without_long_disables():
    m = MadsController()
    engaged(m, engage=True, long_active=False)
    out = step(m, 0.0, enabled_param=True, brake=True, long_active=False, brake_mode=BrakeMode.PAUSE)
    assert out.state == MadsState.disabled


def test_brake_disengage_drops_everything():
    m = MadsController()
    engaged(m, engage=True, long_active=True)
    out = step(m, 0.0, enabled_param=True, brake=True, long_active=True, brake_mode=BrakeMode.DISENGAGE)
    assert out.state == MadsState.disabled


def test_brake_remain_active():
    m = MadsController()
    engaged(m, engage=True, long_active=True)
    out = step(m, 2.0, enabled_param=True, brake=True, long_active=True, brake_mode=BrakeMode.REMAIN_ACTIVE)
    assert out.state == MadsState.enabled
    assert out.lat_active is True


# ------------------------------------------------------------------ override
def test_driver_override_suspends_then_returns():
    m = MadsController()
    engaged(m, engage=True)
    out = step(m, 0.0, enabled_param=True, driver_override=True)
    assert out.state == MadsState.overriding
    assert out.alert == ALERT_OVERRIDE
    out = step(m, 0.3, enabled_param=True, driver_override=True)
    assert out.state == MadsState.overriding
    out = step(m, 0.0, enabled_param=True, driver_override=False)
    assert out.state == MadsState.enabled


def test_override_does_not_survive_param_off():
    m = MadsController()
    engaged(m, engage=True)
    step(m, 0.0, enabled_param=True, driver_override=True)
    out = step(m, 0.0, enabled_param=False, driver_override=True)
    assert out.state == MadsState.disabled


# -------------------------------------------------------------- soft disable
def test_soft_disable_counts_down_then_disables():
    m = MadsController()
    engaged(m, engage=True)
    out = step(m, SOFT_DISABLE_TIME - 0.05, enabled_param=True, soft_disable=True)
    assert out.state == MadsState.softDisabling
    assert out.alert == ALERT_SOFT_DISABLE
    assert out.lat_active is True       # still steering while counting down
    out = step(m, 0.1, enabled_param=True, soft_disable=True)
    assert out.state == MadsState.disabled


def test_soft_disable_clears_back_to_enabled():
    m = MadsController()
    engaged(m, engage=True)
    step(m, 0.5, enabled_param=True, soft_disable=True)
    out = step(m, 0.0, enabled_param=True, soft_disable=False)
    assert out.state == MadsState.enabled
    assert out.alert == ALERT_ENABLED


def test_soft_disable_clear_returns_to_override():
    """If the driver is still pulling the wheel when the condition clears, we
    must come back as `overriding`, not as a freshly engaged lateral."""
    m = MadsController()
    engaged(m, engage=True)
    out = step(m, 0.9, enabled_param=True, soft_disable=True, driver_override=True)
    assert out.state == MadsState.softDisabling          # soft beats override
    out = step(m, 0.0, enabled_param=True, driver_override=True, soft_disable=False)
    assert out.state == MadsState.overriding
    out = step(m, 0.0, enabled_param=True, driver_override=False)
    assert out.state == MadsState.enabled


# ---------------------------------------------------------------- hard stops
def test_immediate_disable_is_immediate():
    m = MadsController()
    engaged(m, engage=True)
    step(m, 0.5, enabled_param=True, soft_disable=True)
    out = step(m, 0.0, enabled_param=True, immediate_disable=True)
    assert out.state == MadsState.disabled


def test_user_disable_pauses_when_long_active():
    m = MadsController()
    engaged(m, engage=True, long_active=True)
    out = step(m, 0.0, enabled_param=True, user_disable=True, long_active=True)
    assert out.state == MadsState.paused


def test_user_disable_disables_when_lat_only():
    m = MadsController()
    engaged(m, engage=True, long_active=False)
    out = step(m, 0.0, enabled_param=True, user_disable=True, long_active=False)
    assert out.state == MadsState.disabled


# ------------------------------------------------------------------------ UEM
def test_unified_ignores_cancel_requests():
    m = MadsController()
    engaged(m, engage=True, unified=True, long_active=True)
    out = step(m, 0.0, enabled_param=True, unified=True, disengage=True, long_active=True)
    assert out.state == MadsState.enabled and out.lat_active
    out = step(m, 0.0, enabled_param=True, unified=True, user_disable=True, long_active=True)
    assert out.state == MadsState.enabled and out.lat_active


def test_unified_keeps_lateral_after_long_drops():
    m = MadsController()
    engaged(m, engage=True, unified=True, long_active=True)
    out = step(m, 0.0, enabled_param=True, unified=True, disengage=True, long_active=False)
    assert out.state == MadsState.enabled
    assert out.lat_active is True       # 安全层是否放行由桥的 require_long 决定
    assert out.engaged is True


def test_manual_disable_beats_unified():
    m = MadsController()
    engaged(m, engage=True, unified=True, long_active=True)
    out = step(m, 0.0, enabled_param=True, unified=True, manual_disable=True, long_active=True)
    assert out.state == MadsState.disabled
    # 不会因为巡航仍有效而偷偷重新接管，需要新的 engage 请求
    out = step(m, 0.5, enabled_param=True, unified=True, long_active=True)
    assert out.state == MadsState.disabled
    out = step(m, 0.0, enabled_param=True, unified=True, engage=True, long_active=True)
    assert out.state == MadsState.enabled


def test_manual_disable_works_without_unified():
    m = MadsController()
    engaged(m, engage=True, long_active=True)
    out = step(m, 0.0, enabled_param=True, manual_disable=True, long_active=True)
    assert out.state == MadsState.disabled


def test_unified_still_honors_brake_disengage_policy():
    m = MadsController()
    engaged(m, engage=True, unified=True, long_active=True)
    out = step(m, 0.0, enabled_param=True, unified=True, long_active=True,
               brake=True, brake_mode=BrakeMode.DISENGAGE)
    assert out.state == MadsState.disabled


def test_latched_state_after_disable_requires_press():
    m = MadsController()
    engaged(m, engage=True)
    step(m, 0.0, enabled_param=True, immediate_disable=True)
    for _ in range(200):
        out = m.update(DT, MadsInputs(enabled_param=True, engage=False))
    assert out.state == MadsState.disabled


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