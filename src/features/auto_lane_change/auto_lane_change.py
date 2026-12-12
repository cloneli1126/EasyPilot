"""Blinker-triggered automatic lane change (drop-in module for openpilot 0.10.3).

Stock openpilot only changes lanes when the driver keeps the blinker on **and**
nudges the wheel in that direction (`desire_helper.py`, `torque_applied`).
This module adds an opt-in "auto" mode: after the blinker has been held for a
configurable delay, the lane change starts on its own, with hard safety gates.

Design rules (all of them are intentional and each has a unit test):

* Disabled by default.  ``delay <= 0`` reproduces stock (nudge-only) behaviour
  exactly, so an install without params keeps upstream semantics.
* The blinker has to be held *continuously* for ``delay`` seconds.  Releasing
  it, flipping direction, dropping below the minimum speed, or losing lateral
  control resets the timer -- no "sticky" arming.
* A blind-spot warning on the target side never starts the change.  The timer
  keeps running (it only *blocks*), so the change begins as soon as the spot
  clears while the blinker is still on.  This mirrors how humans wait.
* Steering torque *against* the target direction is a veto (driver disagrees);
  it resets the timer.  Torque *into* the target direction is left to the
  caller (stock nudge path).
* One blinker engagement fires at most one automatic change (latched).  To chain
  two lanes the driver releases and re-signals, or flips the stalk.
* No cereal / openpilot imports here on purpose: the decision logic is pure
  Python so it can be unit tested on a dev box without capnp, scons or a car.

The openpilot-side adapter lives in ``desire_helper.py`` after running
``tools/wire_features.py``; ``make_from_params()`` is that adapter's helper.
"""

from __future__ import annotations

from dataclasses import dataclass

# Speed floor used by upstream DesireHelper (20 mph).
LANE_CHANGE_SPEED_MIN = 8.9408  # m/s == 20 mph

# Nm of steering torque against the target direction treated as "driver veto".
DRIVER_VETO_TORQUE = 0.5

# direction codes shared with the caller
DIR_NONE = 0
DIR_LEFT = 1
DIR_RIGHT = -1

DIRECTION_NAMES = {DIR_NONE: "none", DIR_LEFT: "left", DIR_RIGHT: "right"}

# selectable delays in seconds; 0 == stock nudge-only
AUTO_LANE_CHANGE_DELAYS = (0.0, 0.5, 1.0, 2.0, 3.0)


@dataclass
class AutoLaneChangeState:
    """Snapshot for UI / debugging; not required by the logic itself."""
    enabled: bool
    timer: float
    armed: bool
    blocker: str


class AutoLaneChange:
    def __init__(self, enabled: bool = False, delay: float = 1.0) -> None:
        self.enabled = bool(enabled)
        self.delay = float(delay)
        self.timer = 0.0
        self.blocker = "disabled" if not self.enabled else "idle"
        self._direction = DIR_NONE
        self._latched = False

    # ------------------------------------------------------------------ utils
    @property
    def is_auto(self) -> bool:
        """True when a delay is configured, i.e. the auto path can ever fire."""
        return self.enabled and self.delay > 0.0

    def reset(self, blocker: str = "idle") -> None:
        self.timer = 0.0
        self._direction = DIR_NONE
        self.blocker = blocker

    def snapshot(self) -> AutoLaneChangeState:
        return AutoLaneChangeState(self.is_auto, self.timer, self.blocker == "armed", self.blocker)

    # ------------------------------------------------------------------- main
    def update(self, dt: float, *, one_blinker: bool, direction: int, blindspot: bool,
               steering_torque: float, v_ego: float,
               min_speed: float = LANE_CHANGE_SPEED_MIN,
               lateral_active: bool = True) -> bool:
        """Advance one control tick and report whether a change may start now.

        ``direction`` is +1 for left, -1 for right (use DIR_LEFT / DIR_RIGHT).
        ``steering_torque`` follows openpilot's sign convention: positive pulls
        left.  Returns True only on the tick the delay has fully elapsed, and
        only when every gate passes.
        """
        if not self.is_auto:
            self.blocker = "disabled"
            self.timer = 0.0
            return False

        # ---- gates that reset the arming timer -----------------------------
        if not lateral_active:
            self.reset("lateral_inactive")
            return False
        if not one_blinker:
            self.reset("no_blinker")
            self._latched = False          # releasing the stalk re-arms the feature
            return False
        if direction == DIR_NONE:
            self.reset("no_direction")
            return False
        if v_ego < min_speed:
            self.reset("too_slow")
            return False
        if direction != self._direction:
            # new signal (or direction flip): start counting from zero
            self.timer = 0.0
            self._direction = direction
            self._latched = False

        against = steering_torque * direction  # >0 means driver pulls the other way
        if against < -DRIVER_VETO_TORQUE:
            self.reset("driver_veto")
            self._direction = direction
            return False

        if self._latched:
            # one blinker engagement == at most one automatic change; the driver
            # has to release and re-signal to chain a second one
            self.blocker = "latched"
            return False

        # ---- gates that only block this tick (timer keeps running) ---------
        self.timer = min(self.timer + dt, 10.0)
        if blindspot:
            self.blocker = "blindspot"
            return False
        if self.timer < self.delay:
            self.blocker = "arming"
            return False

        self._latched = True
        self.timer = 0.0
        self.blocker = "fired"
        return True

    # -------------------------------------------------------------- param glue
    @classmethod
    def make_from_params(cls, params=None) -> "AutoLaneChange":
        """Build from openpilot Params, tolerating missing keys / bad values."""
        if params is None:
            try:
                from openpilot.common.params import Params
            except Exception:
                return cls(False, 0.0)
            params = Params()
        enabled = _safe_get(params, "AutoLaneChangeEnabled", "0") in ("1", "true", "True")
        # stored as INT milliseconds: FLOAT keys in params_keys.h need a default
        # literal, INT keys do not -- keeps the patch to one line per key
        try:
            delay_ms = int(float(_safe_get(params, "AutoLaneChangeDelayMs", "1000")))
        except (TypeError, ValueError):
            delay_ms = 1000
        delay = delay_ms / 1000.0
        if delay not in AUTO_LANE_CHANGE_DELAYS:
            delay = min(AUTO_LANE_CHANGE_DELAYS, key=lambda d: abs(d - delay))
        return cls(enabled, delay)


def _safe_get(params, key: str, default: str) -> str:
    try:
        v = params.get(key)
    except Exception:
        return default
    if v is None:
        return default
    if isinstance(v, bytes):
        v = v.decode("utf-8", "ignore")
    return str(v)
