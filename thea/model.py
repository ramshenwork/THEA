"""
The vocabulary every part of THEA shares: readings in, commands and alerts
out, and the home's own description (rooms, people, devices, tariff).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Reading:
    """One measurement from a node, or an observation from the hub itself.

    kind:  presence | climate | lux | gas | smoke | co2 | pm25 | power | tank |
           leak | contact | vibration | ble | wifi_seen | geofence | weather |
           inverter | setpoint
    """
    kind: str
    room: str = ""
    value: dict = field(default_factory=dict)
    ts: float = 0.0
    node: str = ""


@dataclass
class Command:
    """Something THEA wants a device to do. device ids come from home.json."""
    device: str
    action: str                    # "set" | "on" | "off"
    params: dict = field(default_factory=dict)
    reason: str = ""


@dataclass
class Alert:
    """Sent to phones. THEA never sounds anything inside the home."""
    key: str                       # dedupe key, e.g. "gas:kitchen"
    title: str
    message: str
    level: str = "info"            # info | warn | urgent
    to: list[str] = field(default_factory=list)   # person ids; empty = everyone
    escalate: bool = False         # repeat until acknowledged


@dataclass
class Room:
    id: str
    name: str
    owner: str = ""
    kind: str = "room"             # bedroom | hall | kitchen | bathroom | corridor | room
    ac: dict | None = None         # {"id": "ac_bed1", "kw": 1.5}
    lights: list[str] = field(default_factory=list)
    windows: list[str] = field(default_factory=list)   # contact ids


@dataclass
class Person:
    id: str
    name: str
    devices: list[str] = field(default_factory=list)   # phone Wi-Fi addresses
    tags: list[str] = field(default_factory=list)      # Bluetooth band/tag addresses
    tracking_consent: bool = False                     # opt-in, per person
    notify: list[str] = field(default_factory=list)    # "ntfy:topic", "webhook:url", "console"


@dataclass
class Home:
    id: str
    name: str
    city: str
    lat: float
    lon: float
    timezone: str
    people: dict[str, Person]
    rooms: dict[str, Room]
    climate: dict[str, Any]
    circuits: dict[str, dict]
    water: dict[str, Any]
    lights: dict[str, Any]
    security: dict[str, Any]
    safety: dict[str, Any]
    tariff: dict[str, Any]
    appliances: dict[str, float]
    baths: list[dict]
    main_door: str = "main_door"
    privacy: dict = field(default_factory=dict)
    assistant: dict = field(default_factory=dict)    # local language model (docs/local-ai.md)

    @classmethod
    def load(cls, path: str | Path) -> "Home":
        return cls.from_dict(json.loads(Path(path).read_text()))

    @classmethod
    def from_dict(cls, d: dict) -> "Home":
        people = {p["id"]: Person(**p) for p in d.get("people", [])}
        rooms = {r["id"]: Room(**r) for r in d.get("rooms", [])}
        return cls(
            id=d.get("id", "home"), name=d.get("name", "Home"),
            city=d.get("city", ""), lat=float(d.get("lat", 17.385)),
            lon=float(d.get("lon", 78.4867)), timezone=d.get("timezone", "Asia/Kolkata"),
            people=people, rooms=rooms,
            climate={**CLIMATE_DEFAULTS, **d.get("climate", {})},
            circuits={c["id"]: c for c in d.get("circuits", [])},
            water={**WATER_DEFAULTS, **d.get("water", {})},
            lights={**LIGHT_DEFAULTS, **d.get("lights", {})},
            security={**SECURITY_DEFAULTS, **d.get("security", {})},
            safety=_merge(SAFETY_DEFAULTS, d.get("safety", {})),
            tariff=d.get("tariff", TARIFF_EXAMPLE),
            appliances=d.get("appliances", {}),
            baths=d.get("baths", []),
            main_door=d.get("main_door", "main_door"),
            privacy={**PRIVACY_DEFAULTS, **d.get("privacy", {})},
            assistant=dict(d.get("assistant", {})),
        )

    def window_room(self, contact: str) -> str | None:
        for r in self.rooms.values():
            if contact in r.windows:
                return r.id
        return None


def _merge(defaults: dict, given: dict) -> dict:
    """Defaults overlaid with home.json, one level deep: {"gas": {"warn": 800}} changes
    the gas threshold and keeps its confirm/clear times."""
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in defaults.items()}
    for k, v in (given or {}).items():
        out[k] = {**out[k], **v} if isinstance(out.get(k), dict) and isinstance(v, dict) else v
    return out


# Offline by default: nothing leaves the home network unless the household turns it on.
PRIVACY_DEFAULTS = {
    "internet": False,          # master switch for anything outside the home network
    "weather": "off",           # "off" | "sensor" (outdoor node) | "open-meteo" (needs internet)
    "retention_days": 90,       # raw events older than this are deleted
}

CLIMATE_DEFAULTS = {
    "default_c": 25.0,            # until THEA has learned someone
    "max_ac_kw": 3.0,             # whole-home AC budget
    "stagger_s": 90,              # one compressor start at a time
    "empty_off_min": 10,          # AC off once a room has been empty this long
    "conflict_rule": "average",   # average | coolest | warmest | owner_first
    "eco_offset_c": 2.0,          # over-budget rooms run this much warmer
    "eco_power_share": 0.6,       # ...and draw roughly this share of full power
    "window_pause_min": 10,       # pause the AC after a window is open this long
    "learn_rate": 0.3,
}
WATER_DEFAULTS = {"tank": "overhead", "motor": "motor_main", "low_pct": 25, "high_pct": 95,
                  "dry_run_min": 5, "dry_run_rise_pct": 2, "max_run_min": 45,
                  "lockout_min": 30, "fast_drain_pct": 15, "fast_drain_min": 30,
                  "geyser": "geyser", "bath_lead_min": 20, "bath_len_min": 40}
LIGHT_DEFAULTS = {"lux_on": 80, "off_after_min": 2, "night_start": 23, "night_end": 6,
                  "path_level": 10, "away_until_hour": 23}
SECURITY_DEFAULTS = {"moving_while_away_s": 30, "repeat_min": 30}
SAFETY_DEFAULTS = {
    "gas":   {"warn": 1000, "confirm_s": 20, "clear_s": 120, "level": "urgent"},
    "smoke": {"warn": 1, "confirm_s": 10, "clear_s": 120, "level": "urgent"},
    "co2":   {"warn": 1200, "confirm_s": 600, "clear_s": 600, "level": "warn"},
    "pm25":  {"warn": 60, "confirm_s": 900, "clear_s": 900, "level": "warn"},
    "offline_min": 10,
    "escalate_every_s": 120, "escalate_max": 5,
}
# EXAMPLE domestic slabs only, shaped like a Telangana (TSSPDCL) LT-I bill.
# Copy the real rates from your latest bill before trusting the rupee figure.
TARIFF_EXAMPLE = {
    "name": "example slabs - replace with your bill's rates",
    "fixed_per_month": 50.0,
    "slabs": [[50, 1.95], [100, 3.10], [200, 4.80], [300, 7.70],
              [400, 9.00], [800, 9.50], [None, 10.00]],
}
