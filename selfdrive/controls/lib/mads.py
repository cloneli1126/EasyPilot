"""MADS (Modular Assistive Driving System) core for EasyPilot.

A lane-keeping assist that stays engaged while longitudinal control is *not*:
the driver steers or doesn't, openpilot holds the lane, and ACC stays manual.
sunnypilot ships this as a set of modules wired into selfdrived through custom
capnp types (``custom.ModularAssistiveDrivingSystem``); EasyPilot keeps the
behaviour but writes its own decision core with **no capnp dependency**, so the
state machine can be unit tested on a dev box and reviewed on its own.

Behaviour contract (each rule has a test):

* ``Mads`` off -> the module never engages, whatever the inputs are.
* Engagement needs an explicit lateral request (LKAS/SET button), never happens
  implicitly from speed or from longitudinal being on.
* Brake handling is a policy: ``REMAIN_ACTIVE`` / ``PAUSE`` / ``DISENGAGE``,
  read from ``MadsSteeringModeOnBrake``.
* Driver torque against the wheel suspends lateral (``overriding``) but keeps
  the engagement memory, so control comes back when the driver lets go.
* A soft-disable condition (e.g. a warning that forces attention) runs a
  countdown; if it clears the state returns to ``enabled``, otherwise it ends
  in ``disabled``. Hard disables are immediate and never recover on their own.
* ``unified`` (UEM): once latched via a cruise engagement, a cruise cancel
  (``disengage`` / ``user_disable``) no longer drops lateral; only an explicit
  ``manual_disable`` edge, a fault, or turning the master param off ends it.
* ``manual_disable`` is always a hard reset, UEM or not (MADS button / main
  cruise off).

What this module deliberately does *not* do: read Params, emit selfdrive events,
compute currents. The adapter in selfdrived translates events into the input
flags below and translates ``MadsOutputs.alert`` back into real events.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class MadsState(IntEnum):
    disabled = 0
    paused = 1
    enabled = 2
    softDisabling = 3
    overriding = 4


# states where lateral control is actually being commanded
ACTIVE_STATES = (MadsState.enabled, MadsState.softDisabling, MadsState.overriding)
# states where the system still "holds" an engagement (visible as engaged in UI)
ENGAGED_STATES = (MadsState.paused, *ACTIVE_STATES)


class BrakeMode(IntEnum):
    """Mirrors MadsSteeringModeOnBrake in sunnypilot."""
    REMAIN_ACTIVE = 0
    PAUSE = 1
    DISENGAGE = 2


SOFT_DISABLE_TIME = 1.0  # seconds, same as upstream SOFT_DISABLE_TIME

# alerts the adapter may want to raise; kept as short stable strings
ALERT_NONE = ""
ALERT_NO_ENTRY = "noEntry"
ALERT_ENABLED = "enabled"
ALERT_SOFT_DISABLE = "softDisable"
ALERT_OVERRIDE = "overrideLateral"


@dataclass
class MadsInputs:
    """One control tick of externally observed state."""
    enabled_param: bool = False   # Mads master switch
    long_active: bool = False     # openpilot/ACC longitudinal engaged
    engage: bool = False          # lateral engage request (LKAS / SET press)
    disengage: bool = False       # lateral cancel request (LKAS off press)
    brake: bool = False
    driver_override: bool = False  # driver torque over the lateral threshold
    no_entry: bool = False        # selfdrive says "can't engage right now"
    soft_disable: bool = False    # a soft-disable condition is present
    immediate_disable: bool = False
    user_disable: bool = False
    brake_mode: int = BrakeMode.PAUSE
    unified: bool = False          # UEM: cruise cancel keeps lateral latched
    manual_disable: bool = False   # explicit MADS-off button / main cruise off


@dataclass
class MadsOutputs:
    state: MadsState
    lat_active: bool
    engaged: bool                 # state in ENGAGED_STATES (UI "on")
    alert: str


class MadsController:
    def __init__(self) -> None:
        self.state = MadsState.disabled
        self.soft_disable_timer = 0.0
        self.alert = ALERT_NONE

    def reset(self) -> None:
        self.state = MadsState.disabled
        self.soft_disable_timer = 0.0
        self.alert = ALERT_NONE

    # ------------------------------------------------------------------ helpers
    def _engage(self, i: MadsInputs) -> None:
        self.state = MadsState.overriding if i.driver_override else MadsState.enabled
        self.alert = ALERT_OVERRIDE if i.driver_override else ALERT_ENABLED
        self.soft_disable_timer = 0.0

    def _start_soft_disable(self) -> None:
        self.state = MadsState.softDisabling
        self.soft_disable_timer = SOFT_DISABLE_TIME
        self.alert = ALERT_SOFT_DISABLE

    def _brake_action(self, i: MadsInputs) -> None:
        """Apply the configured brake policy; called only while active."""
        if not i.brake:
            return
        if i.brake_mode == BrakeMode.DISENGAGE:
            self.state = MadsState.disabled
            self.alert = ALERT_NONE
        elif i.brake_mode == BrakeMode.PAUSE:
            # keep remembering we were engaged, but stop steering
            self.state = MadsState.paused if i.long_active else MadsState.disabled
            self.alert = ALERT_NONE

    # --------------------------------------------------------------------- main
    def update(self, dt: float, i: MadsInputs) -> MadsOutputs:
        self.alert = ALERT_NONE

        if not i.enabled_param:
            self.reset()
            return self._out()

        # ---- hard disables always win -----------------------------------
        if i.manual_disable:
            self.reset()
            return self._out()
        if i.immediate_disable:
            self.reset()
            return self._out()

        # UEM latches lateral across a cruise cancel: only manual_disable (or
        # fault/param off above) may end the engagement.
        if not i.unified:
            if i.user_disable:
                # "user" here is the *system* user-cancel (LKAS off), which under
                # MADS may only pause lateral; the adapter decides which is which.
                self.state = MadsState.disabled if not i.long_active else MadsState.paused
                self.alert = ALERT_NONE
                return self._out()

            if i.disengage:
                if self.state in ACTIVE_STATES:
                    self.state = MadsState.paused if i.long_active else MadsState.disabled
                return self._out()

        if self.state == MadsState.disabled:
            if i.engage:
                if i.no_entry:
                    self.alert = ALERT_NO_ENTRY
                else:
                    self._engage(i)

        elif self.state == MadsState.paused:
            if i.engage and not i.no_entry:
                self._engage(i)
            elif not i.long_active and i.brake_mode == BrakeMode.DISENGAGE:
                # long gone and policy says brake ends everything
                self.state = MadsState.disabled

        elif self.state == MadsState.enabled:
            if i.soft_disable:
                self._start_soft_disable()
            elif i.driver_override:
                self.state = MadsState.overriding
                self.alert = ALERT_OVERRIDE
            else:
                self._brake_action(i)

        elif self.state == MadsState.overriding:
            if i.soft_disable:
                self._start_soft_disable()
            elif not i.driver_override:
                self.state = MadsState.enabled
                self.alert = ALERT_ENABLED

        elif self.state == MadsState.softDisabling:
            if not i.soft_disable:
                # condition cleared: go back to whichever active state the
                # driver's hands actually call for
                if i.driver_override:
                    self.state = MadsState.overriding
                    self.alert = ALERT_OVERRIDE
                else:
                    self.state = MadsState.enabled
                    self.alert = ALERT_ENABLED
            else:
                self.soft_disable_timer -= dt
                self.alert = ALERT_SOFT_DISABLE
                if self.soft_disable_timer <= 0.0:
                    self.reset()

        return self._out()

    def _out(self) -> MadsOutputs:
        return MadsOutputs(
            state=self.state,
            lat_active=self.state in ACTIVE_STATES,
            engaged=self.state in ENGAGED_STATES,
            alert=self.alert,
        )
