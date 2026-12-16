"""
Every reading is checked at the hub's door. A faulty or tampered node can send
anything; modules only ever see well-typed, in-range values. Bad readings are
dropped and counted (per node) so a misbehaving node shows up in the status.
"""

from __future__ import annotations

import math
import re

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


IDENT = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def _ident(v):
    """An id (room, device, contact, address): letters, digits and _ . : - only.
    Ids end up in alert titles, the status page and an assistant's context, so a
    hacked node must not be able to smuggle markup or instructions in through them."""
    if not isinstance(v, str) or not IDENT.match(v):
        raise ValueError
    return v


def _text(maxlen: int = 64):
    """Short free text from a node (a relay's reason): plain printable words only."""
    def f(v):
        if not isinstance(v, str) or len(v) > maxlen or not re.match(r"^[A-Za-z0-9 _.,:()%-]*$", v):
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
    "power": {"circuit": (_ident, True), "watts": (_num(0, 100_000), True)},
    "tank": {"level_pct": (_num(0, 100), True), "tank": (_ident, False)},
    "leak": {"wet": (_bool, True), "id": (_ident, False)},
    "contact": {"id": (_ident, True), "open": (_bool, True)},
    "vibration": {"g": (_num(0, 50), False), "level": (_num(0, 50), False),
                  "threshold": (_num(0, 50), False)},
    "ble": {"addr": (_ident, True), "rssi": (_int(-127, 20), True)},
    "wifi_seen": {"mac": (_ident, True)},
    "geofence": {"person": (_ident, True), "state": (_choice("left", "arrived", "approaching"), True)},
    "weather": {"temp": (_num(-30, 60), False), "humidity": (_num(0, 100), False),
                "rain": (_bool, False)},
    "inverter": {"mains": (_bool, True), "battery_v": (_num(0, 100), False),
                 "load_w": (_num(0, 20_000), False), "battery_wh": (_num(0, 100_000), False),
                 "soc": (_num(0, 1), False), "cells_12v": (_int(1, 8), False)},
    "setpoint": {"temp": (_num(16, 32), True), "person": (_ident, False)},
    "status": {"value": (_choice("online", "offline"), True)},
    "relay": {"device": (_ident, True), "on": (_bool, True), "why": (_text(64), False)},
}
# pm25 sensors report µg/m³; accept "value" or "ugm3" as aliases for the one number
ALIASES = {"gas": {"value": "ppm"}, "co2": {"value": "ppm"},
           "pm25": {"value": "ppm", "ugm3": "ppm"}}


def clean(r: Reading) -> Reading | None:
    """A well-typed copy of the reading, or None if it can't be trusted."""
    schema = SCHEMA.get(r.kind)
    if schema is None or not isinstance(r.value, dict):
        return None
    if not isinstance(r.room, str) or (r.room and not IDENT.match(r.room)):
        return None
    if r.node and (not isinstance(r.node, str) or not IDENT.match(r.node)):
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
