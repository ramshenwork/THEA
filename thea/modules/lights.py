"""
Lights that follow people and the sun.

* On when someone's in a dark room (`lux_on`), off `off_after_min` after
  it empties.
* Colour follows the day: cool daylight, warm after sunset, very warm late.
* Night (23:00-06:00): bedrooms never switch themselves on; corridors and
  halls get a dim path light instead, so a 3am walk isn't blinding.
* Away mode: when everyone's out after dark, one room at a time lights up for
  a while, like someone's home, until `away_until_hour`.
"""

from __future__ import annotations

import random

from ..model import Command
from ..sun import is_dark
from .base import Module

PATH_KINDS = ("corridor", "hall")


class LightsModule(Module):
    name = "lights"

    def __init__(self, hub):
        super().__init__(hub)
        self.cfg = self.home.lights
        self.lux: dict[str, float] = {}
        self.away_room: str | None = None
        self.away_until = 0.0
        self.rng = random.Random(7)

    def on_reading(self, r) -> None:
        if r.kind == "lux":
            self.lux[r.room] = float(r.value.get("lux", 0))

    def _kelvin(self, now: float) -> int:
        d = self.hub.local(now)
        if d.hour >= 22 or d.hour < 6:
            return 2200
        if is_dark(d, self.home.lat, self.home.lon):
            return 2700
        return 5000

    def _night(self, now: float) -> bool:
        h = self.hub.local(now).hour
        return h >= self.cfg["night_start"] or h < self.cfg["night_end"]

    def tick(self, now: float) -> None:
        p = self.hub.presence
        if p.everyone_away():
            self._away_mode(now)
            return
        if self.away_room:
            self._room(self.away_room, False, now, "away mode over")
            self.away_room = None
        dark_out = is_dark(self.hub.local(now), self.home.lat, self.home.lon)
        night = self._night(now)
        for rid, room in self.home.rooms.items():
            if not room.lights:
                continue
            if p.occupied.get(rid):
                dark = self.lux.get(rid, 0 if dark_out else 1000) < self.cfg["lux_on"]
                if not dark:
                    continue
                if night and room.kind == "bedroom":
                    continue                      # never wake anyone
                level = self.cfg["path_level"] if night and room.kind in PATH_KINDS else 100
                self._room(rid, True, now, "someone's here", level)
            elif p.empty_for(rid, now) >= self.cfg["off_after_min"] * 60:
                self._room(rid, False, now, "room empty")

    def _away_mode(self, now: float) -> None:
        d = self.hub.local(now)
        evening = is_dark(d, self.home.lat, self.home.lon) and d.hour >= 12 \
            and d.hour < self.cfg["away_until_hour"]
        if not evening:
            if self.away_room:
                self._room(self.away_room, False, now, "away mode: bedtime")
                self.away_room = None
            return
        if self.away_room and now < self.away_until:
            return
        lit = [r for r, room in self.home.rooms.items() if room.lights
               and room.kind in ("hall", "bedroom", "kitchen", "room")]
        if not lit:
            return
        if self.away_room:
            self._room(self.away_room, False, now, "away mode")
        self.away_room = self.rng.choice(lit)
        self.away_until = now + self.rng.randint(20, 60) * 60
        self._room(self.away_room, True, now, "away mode: looks lived-in")

    def _room(self, rid: str, on: bool, now: float, reason: str, level: int = 100) -> None:
        for light in self.home.rooms[rid].lights:
            if on:
                self.hub.send(Command(light, "set", {"on": True, "level": level,
                                                     "kelvin": self._kelvin(now)}, reason), now)
            else:
                self.hub.send(Command(light, "off", {}, reason), now)

    def status(self) -> dict:
        return {"away_mode_room": self.away_room,
                "on": sorted(d for d, s in self.hub.devices.items()
                             if s.get("action") == "set" and s.get("on")
                             and any(d in r.lights for r in self.home.rooms.values()))}
