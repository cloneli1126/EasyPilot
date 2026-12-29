"""Bridge between openpilot 0.10.3 signals and the MADS core.

`mads.py` is deliberately ignorant of cereal, Params and events.  This module is
the thin, testable layer that knows *which* 0.10.3 field means what.  Keeping the
mapping in one place is what lets the core stay unit-testable and lets the
integration patch in `controlsd.py` be a handful of lines.

Mapping (all names below exist in openpilot 0.10.3):

| MADS input        | source                                                      |
|-------------------|-------------------------------------------------------------|
| enabled_param     | Params `Mads`                                               |
| long_active       | `CC.longActive`                                             |
| engage            | rising edge of `selfdriveState.active`                     |
| disengage         | `CS.buttonEvents` cancel  (user cancel, may only pause)     |
| no_entry          | `selfdriveState.active` edge refused: `steerFaultTemporary` |
| brake             | `CS.brakePressed`                                           |
| brake_mode        | Params `MadsSteeringModeOnBrake` (0 remain / 1 pause / 2 off)|
| driver_override   | `CS.steeringPressed` and lateral output being fought        |
| soft_disable      | `steerFaultTemporary` or lane-change blocking condition     |
| immediate_disable | `steerFaultPermanent`, `CS.steerFaultPermanent`, param off  |
| lat output        | `lat_active and steerRatio > 0 and not steer fault`         |
| cruise_available  | `CS.cruiseState.available` (main cruise on, BYD ACC_STATE 2/3/5) |

Optional engagement policies (Params read by controlsd and set on the bridge):

* ``MadsMainCruiseAllowed``: main-cruise rising edge requests lateral and its
  falling edge is a manual disable.  Off by default (old behavior).
* ``MadsUnifiedEngagementMode``: cruise engagement also latches lateral; cruise
  cancel no longer drops it, but main-cruise off is still a manual disable.

Two of these deserve a note, because "the obvious mapping" is wrong:

* ``engage`` is the **rising edge** of selfdriveState.active, not its level: ACC
  being on must never silently re-engage lateral after the driver cancelled.
* a user cancel downgrades to ``paused`` only when longitudinal is still
  active; otherwise it is a hard disable (see mads.py).
"""

from __future__ import annotations

from dataclasses import dataclass

try:                        # imported as part of the feature package
    from .mads import BrakeMode, MadsController, MadsInputs, MadsOutputs, MadsState
except ImportError:         # imported flat, e.g. straight from selfdrive/controls/lib
    from mads import BrakeMode, MadsController, MadsInputs, MadsOutputs, MadsState


@dataclass
class BridgeSignals:
    """Everything the bridge needs from one loop iteration of controlsd."""
    param_on: bool = False           # Params "Mads"
    active: bool = False             # selfdriveState.active
    long_active: bool = False        # CC.longActive
    brake_pressed: bool = False
    steering_pressed: bool = False   # CS.steeringPressed
    cancel_pressed: bool = False     # cancel button event
    steer_ratio_ok: bool = True      # liveParameters.steerRatio > 0
    steer_fault_temp: bool = False
    steer_fault_perm: bool = False
    cruise_available: bool = False   # CS.cruiseState.available (main cruise on)


@dataclass
class BridgeOutput:
    lat_active: bool
    enabled: bool         # "MADS is engaged" (UI)
    state: MadsState
    alert: str


class MadsBridge:
    def __init__(self, brake_mode: int = int(BrakeMode.REMAIN_ACTIVE), require_long: bool = True,
                 main_cruise_allowed: bool = False, unified: bool = False) -> None:
        self.ctrl = MadsController()
        self.brake_mode = brake_mode
        self.main_cruise_allowed = bool(main_cruise_allowed)
        self.unified = bool(unified)
        # Temporary constraint, not a design goal: BYD's safety firmware still
        # only allows steering torque while AccState says ACC is engaged, so a
        # lateral request with long_active off would be *commanded* by openpilot
        # and *dropped* by the panda -- the worst combination (the UI says it is
        # steering, the car is not). Keep this True until `controls_allowed` is
        # decoupled from AccState in safety/modes/byd.h.
        self.require_long = require_long
        self._prev_active = False
        self._prev_available = False

    def update(self, dt: float, s: BridgeSignals) -> BridgeOutput:
        rising = s.active and not self._prev_active
        self._prev_active = s.active

        avail_rising = s.cruise_available and not self._prev_available
        avail_falling = self._prev_available and not s.cruise_available
        self._prev_available = s.cruise_available

        # Main-cruise toggle: on BYD there is no LKAS button, so pressing the
        # main cruise switch is the only manual lateral request.  UEM also uses
        # the falling edge as its "manual disable" because BYD has no MADS key.
        engage = rising or (self.main_cruise_allowed and avail_rising)
        manual_disable = (self.main_cruise_allowed or self.unified) and avail_falling

        i = MadsInputs(
            enabled_param=s.param_on,
            long_active=s.long_active,
            engage=engage,
            disengage=s.cancel_pressed,
            brake=s.brake_pressed,
            # "steering pressed" alone is not an override: openpilot already
            # tolerates small torque.  Treat it as override only while we are
            # actively commanding lateral and the driver torque exceeds the
            # noise the actuator adds back.
            driver_override=s.steering_pressed and self.ctrl.state in (MadsState.enabled, MadsState.overriding),
            no_entry=s.steer_fault_temp,
            soft_disable=s.steer_fault_temp,
            immediate_disable=s.steer_fault_perm or not s.param_on,
            user_disable=s.cancel_pressed and not s.long_active,
            brake_mode=self.brake_mode,   # policy comes from Params, not the tick
            unified=self.unified,
            manual_disable=manual_disable,
        )
        out: MadsOutputs = self.ctrl.update(dt, i)

        lat_active = (out.lat_active and s.steer_ratio_ok and not s.steer_fault_perm and s.param_on
                      and (s.long_active or not self.require_long))
        return BridgeOutput(lat_active=lat_active, enabled=out.engaged, state=out.state, alert=out.alert)