"""
Routines and anything unusual.

* Each room's occupancy is counted per hour of the week (Mon 07:00 ...), so
  THEA knows when rooms are normally used.
* Each person's usual arrival time per weekday, from home/away changes.
* Unusual:
  - a room becoming occupied at an hour it almost never is (motion at 3am),
    once there are two weeks of history;
  - main-circuit power far above its usual level for this hour of the week.
"""

from __future__ import annotations

import statistics

from ..model import Alert
from .base import Module

MIN_WEEKS = 2
RARE = 0.03
POWER_Z = 4.0


class LearningModule(Module):
    name = "learning"

    def __init__(self, hub):
        super().__init__(hub)
        self.last_hour_key = ""
        self.hour_power: list[float] = []
        self.was_occupied: dict[str, bool] = {}
        self.was_home: dict[str, bool] = {}

    @staticmethod
    def _how(d) -> str:
        return f"{d.weekday()}:{d.hour:02d}"

    def tick(self, now: float) -> None:
        d = self.hub.local(now)
        how = self._how(d)
        hour_key = d.strftime("%Y-%m-%d %H")
        p = self.hub.presence
        if hour_key != self.last_hour_key:
            if self.last_hour_key:
                self._close_hour(now)
            self.last_hour_key = hour_key
            self.hub.store.put("weeks_seen", self.hub.store.get("weeks_seen", 0) + 1 / 168)
        # occupancy onsets
        for rid, occ in p.occupied.items():
            if occ and not self.was_occupied.get(rid):
                self._onset(rid, how, now)
            self.was_occupied[rid] = occ
        # arrivals
        for pid, home in p.home_state.items():
            if home and self.was_home.get(pid) is False:
                key = f"arrivals:{pid}:{d.weekday()}"
                times = (self.hub.store.get(key, []) + [d.hour * 60 + d.minute])[-20:]
                self.hub.store.put(key, times)
            self.was_home[pid] = home
        main = next((c for c, v in self.home.circuits.items() if v.get("kind") == "main"), None)
        if main and main in self.hub.energy.watts:
            self.hour_power.append(self.hub.energy.watts[main])

    def _onset(self, rid: str, how: str, now: float) -> None:
        key = f"occ:{rid}:{how}"
        count = self.hub.store.get(key, 0) + 1
        self.hub.store.put(key, count)
        weeks = self.hub.store.get("weeks_seen", 0)
        hour = int(how.split(":")[1])
        if weeks >= MIN_WEEKS and (count - 1) / weeks < RARE and hour < 5:  # small hours only
            room = self.home.rooms[rid]
            day = self.hub.local(now).strftime("%Y-%m-%d")
            self.hub.alert(Alert(key=f"unusual_occ:{rid}:{day}", level="info",
                                 title=f"Unusual: {room.name} in use",
                                 message=f"{room.name} is rarely used at {hour:02d}:00."),
                           now)

    def _close_hour(self, now: float) -> None:
        if not self.hour_power:
            return
        mean_w = statistics.mean(self.hour_power)
        self.hour_power = []
        how = self.last_hour_key and self._how(self.hub.local(now - 1800))
        key = f"power:{how}"
        hist = self.hub.store.get(key, [])
        if len(hist) >= 3:
            mu = statistics.mean(hist)
            sd = max(statistics.pstdev(hist), 0.1 * mu, 50)
            if (mean_w - mu) / sd >= POWER_Z:
                self.hub.notifier.active.pop(f"power_unusual:{how}", None)
                self.hub.alert(Alert(key=f"power_unusual:{how}", level="info",
                                     title="Unusual power use",
                                     message=f"{mean_w:.0f} W this hour vs a usual {mu:.0f} W. "
                                             "Something left running?"), now)
        self.hub.store.put(key, (hist + [round(mean_w)])[-12:])

    def usual_arrival(self, pid: str, weekday: int) -> str | None:
        times = self.hub.store.get(f"arrivals:{pid}:{weekday}", [])
        if len(times) < 3:
            return None
        m = int(statistics.median(times))
        return f"{m // 60:02d}:{m % 60:02d}"

    def status(self) -> dict:
        d = self.hub.local()
        return {"weeks_of_history": round(self.hub.store.get("weeks_seen", 0), 1),
                "usual_arrivals_today": {p: self.usual_arrival(p, d.weekday())
                                         for p in self.home.people}}
