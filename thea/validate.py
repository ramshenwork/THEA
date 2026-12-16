"""
Every reading is checked at the hub's door. A faulty or tampered node can send
anything; modules only ever see well-typed, in-range values. Bad readings are
dropped and counted (per node) so a misbehaving node shows up in the status.
"""

from __future__ import annotations

import math

from .model import Reading


def _num(lo: float, hi: float):
    def f(v):
        if isinstance(v, bool) or v is None:
            raise ValueError
        x = float(v)
        if math.isnan(x) or math.isinf(x) or not lo <= x <= hi:
            raise ValueError
        return x
    return f


def _int(lo: int, hi: int):
    def f(v):
        x = _num(lo, hi)(v)
        return int(round(x))
    return f


def _bool(v):
    if isinstance(v, bool):
        return v
    if v in (0, 1) and not isinstance(v, float):
        return bool(v)
    if isinstance(v, str) and v.lower() in ("true", "false", "on", "off", "1", "0"):
        return v.lower() in ("true", "on", "1")
    raise ValueError


def _str(maxlen: int = 64):
    def f(v):
        if not isinstance(v, str) or not v or len(v) > maxlen:
            raise ValueError
        return v
    return f


def _choice(*opts):
    def f(v):
        if v not in opts:
            raise ValueError
        return v
    return f


PPM = _num(0, 100_000)
# kind -> {field: (converter, required)}
SCHEMA: dict[str, dict[str, tuple]] = {
    "presence": {"present": (_bool, True), "targets": (_int(0, 10), False),
                 "moving": (_bool, False)},
    "climate": {"temp": (_num(-20, 70), True), "humidity": (_num(0, 100), False)},
    "lux": {"lux": (_num(0, 200_000), True)},
    "gas": {"ppm": (PPM, True)},
    "co2": {"ppm": (PPM, True)},
    "pm25": {"ppm": (_num(0, 2000), True)},
    "smoke": {"detected": (_bool, False), "value": (_num(0, 100_000), False)},
    "power": {"circuit": (_str(), True), "watts": (_num(0, 100_000), True)},
    "tank": {"level_pct": (_num(0, 100), True), "tank": (_str(), False)},
    "leak": {"wet": (_bool, True), "id": (_str(), False)},
    "contact": {"id": (_str(), True), "open": (_bool, True)},
    "vibration": {"g": (_num(0, 50), False), "level": (_num(0, 50), False),
                  "threshold": (_num(0, 50), False)},
    "ble": {"addr": (_str(32), True), "rssi": (_int(-127, 20), True)},
    "wifi_seen": {"mac": (_str(32), True)},
    "geofence": {"person": (_str(), True), "state": (_choice("left", "arrived", "approaching"), True)},
    "weather": {"temp": (_num(-30, 60), False), "humidity": (_num(0, 100), False),
                "rain": (_bool, False)},
    "inverter": {"mains": (_bool, True), "battery_v": (_num(0, 100), False),
                 "load_w": (_num(0, 20_000), False), "battery_wh": (_num(0, 100_000), False),
                 "soc": (_num(0, 1), False), "cells_12v": (_int(1, 8), False)},
    "setpoint": {"temp": (_num(16, 32), True), "person": (_str(), False)},
    "status": {"value": (_choice("online", "offline"), True)},
    "relay": {"device": (_str(), True), "on": (_bool, True), "why": (_str(64), False)},
}
# pm25 sensors report µg/m³; accept "value" or "ugm3" as aliases for the one number
ALIASES = {"gas": {"value": "ppm"}, "co2": {"value": "ppm"},
           "pm25": {"value": "ppm", "ugm3": "ppm"}}


def clean(r: Reading) -> Reading | None:
    """A well-typed copy of the reading, or None if it can't be trusted."""
    schema = SCHEMA.get(r.kind)
    if schema is None or not isinstance(r.value, dict):
        return None
    if not isinstance(r.room, str) or len(r.room) > 64:
        return None
    raw = dict(r.value)
    for alias, field in ALIASES.get(r.kind, {}).items():
        if field not in raw and alias in raw:
            raw[field] = raw.pop(alias)
    out = {}
    for field, (conv, required) in schema.items():
        if field not in raw or raw[field] is None:
            if required:
                return None
            continue
        try:
            out[field] = conv(raw[field])
        except (TypeError, ValueError):
            if required:
                return None
    if r.kind == "smoke" and not out:
        return None
    try:
        ts = float(r.ts or 0)
    except (TypeError, ValueError):
        ts = 0.0
    return Reading(r.kind, r.room, out, ts=ts if math.isfinite(ts) else 0.0,
                   node=str(r.node)[:64] if r.node else "")
