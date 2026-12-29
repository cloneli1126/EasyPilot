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

import math
from dataclasses import dataclass

# Speed floor used by upstream DesireHelper (20 mph).
LANE_CHANGE_SPEED_MIN = 8.9408  # m/s == 20 mph

# Selectable extra hold after a blind-spot clears before firing (0 == stock ALC).
AUTO_LANE_CHANGE_BLINDSPOT_WAITS = (0.0, 0.5, 1.0, 2.0)

# Road-edge guard.  Only points 5..35 m ahead are inspected; an edge closer than
# 4.5 m to the centreline on the target side means the adjacent lane is gone
# (shoulder / road end) and an automatic change must not start.
ROAD_EDGE_X_MIN = 5.0
ROAD_EDGE_X_MAX = 35.0
ROAD_EDGE_BLOCK_GAP = 4.5
ROAD_EDGE_MIN_HITS = 2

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
    def __init__(self, enabled: bool = False, delay: float = 1.0,
                 road_edge_check: bool = False, blindspot_wait: float = 0.0) -> None:
        self.enabled = bool(enabled)
        self.delay = float(delay)
        self.road_edge_check = bool(road_edge_check)
        self.blindspot_wait = max(0.0, float(blindspot_wait))
        self.timer = 0.0
        self.blocker = "disabled" if not self.enabled else "idle"
        self._direction = DIR_NONE
        self._latched = False
        self._blindspot_hold = 0.0

    # ------------------------------------------------------------------ utils
    @property
    def is_auto(self) -> bool:
        """True when a delay is configured, i.e. the auto path can ever fire."""
        return self.enabled and self.delay > 0.0

    def reset(self, blocker: str = "idle") -> None:
        self.timer = 0.0
        self._direction = DIR_NONE
        self._blindspot_hold = 0.0
        self.blocker = blocker

    def snapshot(self) -> AutoLaneChangeState:
        return AutoLaneChangeState(self.is_auto, self.timer, self.blocker == "armed", self.blocker)

    # ------------------------------------------------------------------- main
    def update(self, dt: float, *, one_blinker: bool, direction: int, blindspot: bool,
               steering_torque: float, v_ego: float,
               min_speed: float = LANE_CHANGE_SPEED_MIN,
               lateral_active: bool = True,
               road_edges=None) -> bool:
        """Advance one control tick and report whether a change may start now.

        ``direction`` is +1 for left, -1 for right (use DIR_LEFT / DIR_RIGHT).
        ``steering_torque`` follows openpilot's sign convention: positive pulls
        left.  ``road_edges`` is the modelV2 roadEdges list (objects with x/y or
        (xs, ys) pairs) and is only inspected when ``road_edge_check`` is on.
        Returns True only on the tick the delay has fully elapsed, and only
        when every gate passes.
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
        if self.road_edge_check and road_edge_blocked(road_edges, direction):
            # 道路边缘出现时需要重新等满 delay，避免边缘刚消失就立刻打方向
            self.timer = 0.0
            self._blindspot_hold = 0.0
            self.blocker = "road_edge"
            return False
        if blindspot:
            # 盲区有车只拦不重置计时；清空后如配置了等待时间，再稳定 hold 秒
            self._blindspot_hold = self.blindspot_wait
            self.blocker = "blindspot"
            return False
        if self._blindspot_hold > 0.0:
            self._blindspot_hold = max(0.0, self._blindspot_hold - dt)
            self.blocker = "blindspot_wait"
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
        road_edge_check = _safe_get(params, "AutoLaneChangeRoadEdgeCheck", "0") in ("1", "true", "True")
        try:
            wait_ms = int(float(_safe_get(params, "AutoLaneChangeBlindspotWaitMs", "0")))
        except (TypeError, ValueError):
            wait_ms = 0
        wait = wait_ms / 1000.0
        if wait not in AUTO_LANE_CHANGE_BLINDSPOT_WAITS:
            wait = min(AUTO_LANE_CHANGE_BLINDSPOT_WAITS, key=lambda d: abs(d - wait))
        return cls(enabled, delay, road_edge_check, wait)


def _edge_xy(edge):
    """Accept modelV2 XYZTData objects (x/y attrs) or plain (xs, ys) pairs."""
    if edge is None:
        return (), ()
    if hasattr(edge, "x") and hasattr(edge, "y"):
        return edge.x, edge.y
    try:
        xs, ys = edge
        return xs, ys
    except (TypeError, ValueError):
        return (), ()


def road_edge_blocked(road_edges, direction: int, *,
                      x_min: float = ROAD_EDGE_X_MIN,
                      x_max: float = ROAD_EDGE_X_MAX,
                      min_gap: float = ROAD_EDGE_BLOCK_GAP,
                      min_hits: int = ROAD_EDGE_MIN_HITS) -> bool:
    """Return True when the target side's road edge is closer than one lane.

    modelV2.roadEdges[0] is the left edge (y > 0), [1] the right one (y < 0).
    Missing / all-zero edges or edges on the opposite side are ignored, so a
    model with no edge output never blocks a change.
    """
    if direction not in (DIR_LEFT, DIR_RIGHT) or not road_edges:
        return False
    idx = 0 if direction == DIR_LEFT else 1
    try:
        edge = road_edges[idx]
    except (IndexError, TypeError):
        return False
    xs, ys = _edge_xy(edge)
    hits = 0
    for x_raw, y_raw in zip(xs, ys):
        try:
            x = float(x_raw)
            y = float(y_raw)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        if x < x_min or x > x_max:
            continue
        if direction == DIR_LEFT:
            if y <= 0.0:
                continue
        else:
            if y >= 0.0:
                continue
        if abs(y) < min_gap:
            hits += 1
            if hits >= min_hits:
                return True
    return False


def should_pause_lat(pause_enabled: bool, alc_enabled: bool,
                     left_blinker: bool, right_blinker: bool) -> bool:
    """Blinker pause policy: exclusive with auto lane change (ALC needs lateral)."""
    return bool(pause_enabled) and not bool(alc_enabled) and (
        bool(left_blinker) != bool(right_blinker))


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
