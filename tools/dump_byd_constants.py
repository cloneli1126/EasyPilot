#!/usr/bin/env python3
"""Dump the BYD constants that live inside the encrypted `opendbc/car/byd` package.

Why this exists: on the sunnypilot_chn build the eight `opendbc/car/byd/*.py`
files are pyarmor-encrypted, so the numbers we need for a faithful port (NNLC
weights for the Tang, which platforms get openpilot longitudinal, controller
gains) cannot be read as text. They *can* be read by running the package, which
is what this script does.

Run it on the car / device from the openpilot root (nothing is written to the
car, it only prints JSON to stdout):

    python3 tools/dump_byd_constants.py > /tmp/byd_constants.json
    cat /tmp/byd_constants.json

Then copy the JSON back to the dev machine.
"""
from __future__ import annotations

import importlib
import json
import typing

MODULES = ("opendbc.car.byd.values", "opendbc.car.byd.interface", "opendbc.car.byd.carcontroller")
SKIP_TYPES = (type(json), type(typing), type(importlib))


def _plain(value, depth: int = 0):
    """Best-effort conversion of a module-level constant into JSON-able data."""
    if depth > 4:
        return repr(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (set, frozenset)):
        return sorted(str(v) for v in value)
    if isinstance(value, (list, tuple)):
        return [_plain(v, depth + 1) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, type):
        # classes such as CarControllerParams / BydSafetyFlags
        fields = {}
        for name, attr in vars(value).items():
          if name.startswith("_") or callable(attr):
            continue
          fields[name] = _plain(attr, depth + 1)
        return {"__class__": value.__name__, **fields}
    if hasattr(value, "name") and hasattr(value, "value"):  # enums / IntFlag
        return f"{value.name}={value.value}"
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


def dump_module(module_name: str) -> dict:
    module = importlib.import_module(module_name)
    out: dict = {}
    for name, value in vars(module).items():
        if name.startswith("__") or isinstance(value, SKIP_TYPES):
            continue
        if callable(value) and not isinstance(value, type):
            continue
        out[name] = _plain(value)
    return out


def dump_lateral_weights() -> dict:
    """The NNLC answer for every BYD platform, which is the main missing piece."""
    result: dict = {}
    try:
        values = importlib.import_module("opendbc.car.byd.values")
    except Exception as exc:  # pragma: no cover - device only
        return {"error": f"import failed: {exc!r}"}

    fn = getattr(values, "lateral_weights", None)
    if fn is None:
        return {"error": "opendbc.car.byd.values has no lateral_weights()"}

    car = getattr(values, "CAR", None)
    platforms = [str(p) for p in car] if car is not None else []
    # str(platform) may render like "BYD_TANG_DMI_21" or "CAR.BYD_TANG_DMI_21"
    for platform in platforms:
        for candidate in (platform, platform.split(".")[-1]):
            try:
                answer = fn(candidate)
            except Exception as exc:  # pragma: no cover - device only
                result[candidate] = {"error": repr(exc)}
                continue
            if answer is not None:
                result[candidate] = answer
                break
        else:
            result[platform] = None
    return result


def dump_live_car_params() -> dict:
    """What the car itself reported last time it was up: the exact platform string and
    safetyParam the working build produced. This is the ground truth we have to match
    when we swap the plaintext package in (BydSafetyFlags bit layout is consumed by the
    signed panda firmware, so a different bit means a different platform profile)."""
    try:
        from openpilot.common.params import Params
        from cereal import car
    except Exception as exc:  # pragma: no cover - device only
        return {"error": f"import failed: {exc!r}"}

    params = Params()
    out: dict = {}
    for key in ("CarParams", "CarParamsPersistent"):
        raw = params.get(key)
        if not raw:
            continue
        try:
            cp = car.CarParams.from_bytes(raw)
        except Exception as exc:  # pragma: no cover - device only
            out[key] = {"error": repr(exc)}
            continue
        tuning = cp.lateralTuning.which()
        entry = {
            "carFingerprint": str(cp.carFingerprint),
            "brand": str(cp.brand),
            "safetyConfigs": [{"model": str(sc.safetyModel), "safetyParam": int(sc.safetyParam)} for sc in cp.safetyConfigs],
            "openpilotLongitudinalControl": bool(cp.openpilotLongitudinalControl),
            "alphaLongitudinalAvailable": bool(cp.alphaLongitudinalAvailable),
            "alternativeExperience": int(cp.alternativeExperience),
            "steerControlType": str(cp.steerControlType),
            "enableBsm": bool(cp.enableBsm),
            "minSteerSpeed": float(cp.minSteerSpeed),
            "lateralTuning": tuning,
        }
        if tuning == "torque":
            entry["torque"] = {"latAccelFactor": float(cp.lateralTuning.torque.latAccelFactor),
                               "friction": float(cp.lateralTuning.torque.friction),
                               "latAccelOffset": float(cp.lateralTuning.torque.latAccelOffset)}
        out[key] = entry
    return out or {"error": "no CarParams / CarParamsPersistent param on this device"}


def main() -> None:
    payload = {
        "live_car_params": dump_live_car_params(),
        "modules": {},
        "lateral_weights": dump_lateral_weights(),
    }
    for module_name in MODULES:
        try:
            payload["modules"][module_name] = dump_module(module_name)
        except Exception as exc:  # pragma: no cover - device only
            payload["modules"][module_name] = {"error": repr(exc)}
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
