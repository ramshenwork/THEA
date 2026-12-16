"""
Gas, smoke, CO2 and dust. Silent in the home; alerts go to phones.

False alarms are what make people unplug safety sensors, so nothing fires on
a single reading. A level has to stay over its threshold for `confirm_s`
(seconds for gas and smoke, many minutes for CO2 and dust) and must drop well
below it for `clear_s` before THEA calls it clear.

Gas and smoke go to everyone, at urgent priority, and repeat until someone
acknowledges. During a gas alert THEA deliberately switches nothing: a relay
clicking near LPG is a spark. A sensor that stops reporting is itself an
alert, since a dead gas sensor looks exactly like a safe kitchen.
"""

from __future__ import annotations

from ..model import Alert
from .base import Module

KINDS = ("gas", "smoke", "co2", "pm25")
ADVICE = {
    "gas": "Don't switch anything on or off. Open the windows, close the cylinder valve, "
           "and step out if the smell is strong.",
    "smoke": "Check the room. If there's fire, get everyone out first.",
    "co2": "Air is stale. Open a window or door for a few minutes.",
    "pm25": "Dusty or polluted air. Keep the windows shut; run a purifier if you have one.",
}
TITLES = {"gas": "Gas leak suspected", "smoke": "Smoke detected", "co2": "CO2 is high",
          "pm25": "Air pollution is high"}


class SafetyModule(Module):
    name = "safety"
    TIMES = ("over_since", "under_since", "started")

    def __init__(self, hub):
        super().__init__(hub)
        self.cfg = self.home.safety
        self.over_since: dict[tuple[str, str], float] = {}
        self.under_since: dict[tuple[str, str], float] = {}
        self.active: set[tuple[str, str]] = set()
        self.value: dict[tuple[str, str], float] = {}
        # Remembered across hub restarts: a kitchen node that died while the hub was
        # down must still be reported, not silently forgotten.
        self.sensors: set[tuple[str, str]] = {tuple(k) for k in hub.store.get("safety_sensors", [])
                                              if isinstance(k, list) and len(k) == 2}
        self.started = hub.clock()

    @staticmethod
    def _level(kind: str, v: dict) -> float:
        if kind == "smoke":
            return 1.0 if v.get("detected") else float(v.get("value", 0))
        return float(v.get("ppm", v.get("value", 0)))

    def on_reading(self, r) -> None:
        if r.kind not in KINDS:
            return
        key = (r.kind, r.room)
        cfg = self.cfg[r.kind]
        level = self._level(r.kind, r.value)
        self.value[key] = level
        if key not in self.sensors:
            self.sensors.add(key)
            self.hub.store.put("safety_sensors", sorted(list(k) for k in self.sensors))
        if level >= cfg["warn"]:
            self.over_since.setdefault(key, r.ts)
            self.under_since.pop(key, None)
        else:
            self.over_since.pop(key, None)
            if level < cfg["warn"] * 0.8:
                self.under_since.setdefault(key, r.ts)
        self._evaluate(key, r.ts)

    def tick(self, now: float) -> None:
        for key in list(self.sensors):
            self._evaluate(key, now)
            last = self.hub.last_seen.get((key[1], key[0]), self.started)
            if now - last > self.cfg["offline_min"] * 60:
                room = self.home.rooms.get(key[1])
                self.hub.alert(Alert(key=f"offline:{key[0]}:{key[1]}", level="warn",
                                     title=f"{key[0].upper()} sensor offline",
                                     message=f"The {key[0]} sensor in "
                                             f"{room.name if room else key[1]} stopped "
                                             "reporting. Check its power and Wi-Fi."), now)
            else:
                self.hub.notifier.active.pop(f"offline:{key[0]}:{key[1]}", None)

    def _evaluate(self, key: tuple[str, str], now: float) -> None:
        kind, room_id = key
        cfg = self.cfg[kind]
        since = self.over_since.get(key)
        room = self.home.rooms.get(room_id)
        name = room.name if room else room_id
        if key not in self.active and since is not None and now - since >= cfg["confirm_s"]:
            self.active.add(key)
            urgent = cfg["level"] == "urgent"
            to = [] if urgent else self._people_for(room_id, now)
            unit = "" if kind == "smoke" else (" µg/m³" if kind == "pm25" else " ppm")
            reading = "" if kind == "smoke" else f" ({self.value[key]:.0f}{unit})"
            self.hub.alert(Alert(key=f"{kind}:{room_id}", title=f"{TITLES[kind]}: {name}",
                                 message=f"{ADVICE[kind]}{reading}", level=cfg["level"],
                                 to=to, escalate=urgent), now)
            self.hub.store.log(now, f"safety_{kind}", room=room_id, value=self.value[key])
        under = self.under_since.get(key)
        if key in self.active and under is not None and now - under >= cfg["clear_s"]:
            self.active.discard(key)
            self.hub.notifier.clear(f"{kind}:{room_id}", now,
                                    message=f"{TITLES[kind]} in {name} has cleared.")

    def _people_for(self, room_id: str, now: float) -> list[str]:
        p = self.hub.presence
        who = p.who_in(room_id, now)
        if who:
            return who
        room = self.home.rooms.get(room_id)
        if room and room.owner:
            return [room.owner]
        return p.people_home()

    def status(self) -> dict:
        return {f"{k}:{r}": {"value": self.value.get((k, r)), "alert": (k, r) in self.active}
                for k, r in sorted(self.sensors)}
