"""
Comfort per person, power-aware across the whole home.

Learning
  When someone changes an AC's temperature (remote, app, wall panel), that's
  their preference for that time of day. THEA keeps a running average per
  person per slot (day / evening / night). Unknown person -> the room learns.

Deciding a room's target
  Whoever is in the room (when known) -> their preferences, combined by the
  household rule (average / coolest / warmest / owner_first). Unknown -> the
  room's owner, then the room's own learned value, then the default.

Coordinating ACs (the power saver)
  * Only occupied rooms are cooled. A room empty for `empty_off_min` -> AC off.
  * One compressor start at a time (`stagger_s`), which avoids the big
    simultaneous inrush that trips inverters and spikes the bill.
  * A whole-home budget (`max_ac_kw`). When rooms ask for more, the rooms
    with the most people and the biggest gap to their target run at full;
    the rest run a couple of degrees warmer (inverter ACs then draw far less),
    or wait.
  * A window or door open while the AC runs -> nudge on the phone, and pause
    that AC if it stays open.

Weather and health
  * Raining with a window open -> phone nudge.
  * Cooler outside than in -> "open the windows instead" (once a day).
  * Each AC's cooling speed is remembered. Clearly slower than its own normal
    -> "filter dirty or gas low?"
"""

from __future__ import annotations

import statistics

from ..model import Alert, Command
from .base import Module

SLOTS = (("night", 22, 6), ("day", 6, 17), ("evening", 17, 22))
HEALTH_WINDOW_S = 30 * 60
APPROACH_PRECOOL_S = 20 * 60


def slot_of(hour: int) -> str:
    for name, start, end in SLOTS:
        if (start <= hour < end) if start < end else (hour >= start or hour < end):
            return name
    return "day"


class ClimateModule(Module):
    name = "climate"
    TIMES = ("windows_open", "last_start", "ac_on_since")

    def __init__(self, hub):
        super().__init__(hub)
        self.cfg = self.home.climate
        self.temp: dict[str, float] = {}
        self.humidity: dict[str, float] = {}
        self.outdoor: dict = {}
        self.windows_open: dict[str, float] = {}     # contact id -> opened at
        self.last_start = -1e9
        self.ac_on_since: dict[str, float] = {}
        self.session_start_temp: dict[str, float] = {}
        self.mode: dict[str, str] = {}               # room -> full | eco | waiting | off
        self.paused: set[str] = set()
        self.nudged_open_air_day = ""

    # -- learning --------------------------------------------------------------------
    def pref(self, who: str, hour: int) -> float | None:
        """This person's learned temperature for this time of day; if THEA hasn't
        seen this slot yet, their average across the slots it has seen."""
        exact = self.hub.store.get(f"pref:{who}:{slot_of(hour)}")
        if exact is not None:
            return exact
        known = [v for v in (self.hub.store.get(f"pref:{who}:{n}") for n, _, _ in SLOTS)
                 if v is not None]
        return round(sum(known) / len(known), 1) if known else None

    def learn(self, who: str, hour: int, temp: float) -> None:
        key = f"pref:{who}:{slot_of(hour)}"
        old = self.hub.store.get(key)
        a = self.cfg["learn_rate"]
        new = temp if old is None else round(old + a * (temp - old), 2)
        self.hub.store.put(key, new)

    def target(self, room: str, now: float) -> float:
        hour = self.hub.local(now).hour
        r = self.home.rooms[room]
        who = self.hub.presence.who_in(room, now)
        prefs = [p for p in (self.pref(w, hour) for w in who) if p is not None]
        rule = self.cfg["conflict_rule"]
        if prefs:
            if rule == "owner_first" and r.owner in who and self.pref(r.owner, hour) is not None:
                return self.pref(r.owner, hour)
            if rule == "coolest":
                return min(prefs)
            if rule == "warmest":
                return max(prefs)
            return round(sum(prefs) / len(prefs), 1)
        for key in (r.owner, f"room:{room}"):
            if key and (p := self.pref(key, hour)) is not None:
                return p
        return float(self.cfg["default_c"])

    # -- readings ----------------------------------------------------------------------
    def on_reading(self, r) -> None:
        v = r.value
        if r.kind == "climate" and r.room in self.home.rooms:
            self.temp[r.room] = float(v["temp"])
            if "humidity" in v:
                self.humidity[r.room] = float(v["humidity"])
        elif r.kind == "setpoint" and r.room in self.home.rooms:
            hour = self.hub.local(r.ts).hour
            who = v.get("person")
            if not who:
                inside = self.hub.presence.who_in(r.room, r.ts)
                who = inside[0] if len(inside) == 1 else f"room:{r.room}"
            self.learn(who, hour, float(v["temp"]))
            self.hub.store.log(r.ts, "learned_pref", room=r.room, person=who, temp=v["temp"])
        elif r.kind == "weather":
            was_dry = not self.outdoor.get("rain")
            self.outdoor = dict(v)
            if v.get("rain") and was_dry and self.windows_open:
                names = ", ".join(sorted(self.windows_open))
                self.hub.alert(Alert(key="rain:windows", title="It's raining",
                                     message=f"Window open: {names}.", level="info"), r.ts)
        elif r.kind == "contact" and r.value.get("id") != self.home.main_door:
            cid = v.get("id")
            if self.home.window_room(cid) is None:
                return
            if v.get("open"):
                self.windows_open.setdefault(cid, r.ts)
            else:
                self.windows_open.pop(cid, None)
                self.hub.notifier.clear(f"window_ac:{cid}", r.ts)

    # -- control -----------------------------------------------------------------------
    def tick(self, now: float) -> None:
        cfg = self.cfg
        presence = self.hub.presence
        if self.hub.energy.mains_cut_at is not None and not cfg.get("ac_on_inverter"):
            for room_id, room in self.home.rooms.items():     # ACs aren't on the inverter
                if room.ac:
                    self._off(room_id, room.ac["id"], now, "power cut")
            return
        want: list[tuple[float, str, float, float]] = []   # (priority, room, target, kw)
        for room_id, room in self.home.rooms.items():
            if not room.ac:
                continue
            ac = room.ac["id"]
            if self._window_pause(room_id, room, now):
                continue
            occupied = presence.occupied.get(room_id, False)
            precool = self._approaching_owner(room, now)
            if not occupied and not precool:
                if presence.empty_for(room_id, now) >= cfg["empty_off_min"] * 60:
                    self._off(room_id, ac, now, "room empty")
                continue
            t = self.temp.get(room_id)
            tgt = self.target(room_id, now)
            if t is None:
                continue
            running = self.mode.get(room_id) in ("full", "eco")
            if not running and t < tgt + 0.5:
                continue          # comfortable, nothing to start
            if t <= tgt - 1.5 and running:
                self._off(room_id, ac, now, "room is cool")
                continue
            people = max(1, presence.room_targets.get(room_id, 1))
            priority = people * 2 + max(0.0, t - tgt) + (0.5 if room.kind == "bedroom" else 0)
            if self.mode.get(room_id) == "full":
                priority += 1.5            # stickiness: don't swap rooms every few minutes
            want.append((priority, room_id, tgt, float(room.ac.get("kw", 1.5))))

        budget = float(cfg["max_ac_kw"])
        used = 0.0
        for priority, room_id, tgt, kw in sorted(want, reverse=True):
            ac = self.home.rooms[room_id].ac["id"]
            eco_kw = kw * cfg["eco_power_share"]
            if used + kw <= budget:
                mode, setp, cost = "full", tgt, kw
            elif used + eco_kw <= budget:
                mode, setp, cost = "eco", tgt + cfg["eco_offset_c"], eco_kw
            else:
                self._off(room_id, ac, now, "home AC budget reached", mode="waiting")
                continue
            starting = self.mode.get(room_id) not in ("full", "eco")
            if starting and now - self.last_start < cfg["stagger_s"]:
                self.mode[room_id] = "waiting"     # next start after the stagger gap
                used += cost                       # reserve its share meanwhile
                continue
            used += cost
            if starting:
                self.last_start = now
                self.ac_on_since[room_id] = now
                self.session_start_temp[room_id] = self.temp.get(room_id, tgt)
            self.mode[room_id] = mode
            self.hub.send(Command(ac, "set", {"power": "on", "mode": "cool",
                                              "setpoint": round(setp)},
                                  reason=f"{mode}: {self.home.rooms[room_id].name}"), now)
        self._open_air_nudge(now)

    def _off(self, room_id: str, ac: str, now: float, reason: str, mode: str = "off") -> None:
        if self.mode.get(room_id) in ("full", "eco"):
            self._record_health(room_id, now)
        self.mode[room_id] = mode
        self.ac_on_since.pop(room_id, None)
        self.hub.send(Command(ac, "off", {}, reason=reason), now)

    def _window_pause(self, room_id: str, room, now: float) -> bool:
        open_ = [(c, self.windows_open[c]) for c in room.windows if c in self.windows_open]
        if not open_:
            if room_id in self.paused:
                self.paused.discard(room_id)      # closed again: normal control resumes
            return False
        cid, since = min(open_, key=lambda x: x[1])
        running = self.mode.get(room_id) in ("full", "eco")
        if (running or room_id in self.paused) and now - since >= 120:
            self.hub.alert(Alert(key=f"window_ac:{cid}", to=self._room_people(room_id, now),
                                 title=f"{room.name}: window open with AC on",
                                 message="Close it, or THEA will pause the AC to save power."),
                           now)
        if running and now - since >= self.cfg["window_pause_min"] * 60:
            self._off(room_id, room.ac["id"], now, "window open")
            self.paused.add(room_id)
        return room_id in self.paused

    def _approaching_owner(self, room, now: float) -> bool:
        """The owner's phone geofence says they're nearly home: pre-cool their room."""
        if not room.owner:
            return False
        at = self.hub.presence.approaching_at.get(room.owner)
        return bool(at and now - at <= APPROACH_PRECOOL_S
                    and not self.hub.presence.home_state.get(room.owner))

    def _room_people(self, room_id: str, now: float) -> list[str]:
        who = self.hub.presence.who_in(room_id, now)
        owner = self.home.rooms[room_id].owner
        return who or ([owner] if owner else [])

    def _open_air_nudge(self, now: float) -> None:
        out = self.outdoor.get("temp")
        if out is None:
            return
        day = self.hub.local(now).strftime("%Y-%m-%d")
        if self.nudged_open_air_day == day or self.outdoor.get("rain"):
            return
        hot = [r for r, m in self.mode.items() if m in ("full", "eco")
               and self.temp.get(r, 0) - out >= 3]
        if hot:
            self.nudged_open_air_day = day
            names = ", ".join(self.home.rooms[r].name for r in hot)
            self.hub.alert(Alert(key=f"open_air:{day}", title="Cooler outside",
                                 message=f"It's {out:.0f}°C outside. Opening windows in {names} "
                                         "could replace the AC for now."), now)

    # -- AC health -----------------------------------------------------------------------
    def _record_health(self, room_id: str, now: float) -> None:
        start = self.ac_on_since.get(room_id)
        t0 = self.session_start_temp.get(room_id)
        t1 = self.temp.get(room_id)
        if start is None or t0 is None or t1 is None or now - start < 10 * 60:
            return
        minutes = min(now - start, HEALTH_WINDOW_S) / 60
        rate = (t0 - t1) / minutes * 10          # °C per 10 minutes
        if t0 - t1 < 0.5:
            rate = max(rate, 0.0)
        key = f"ac_rates:{room_id}"
        rates = self.hub.store.get(key, [])
        rates = (rates + [round(rate, 3)])[-40:]
        self.hub.store.put(key, rates)
        if len(rates) >= 13:
            normal = statistics.median(rates[:-3])
            recent = statistics.mean(rates[-3:])
            if normal > 0.2 and recent < 0.6 * normal:
                room = self.home.rooms[room_id]
                self.hub.alert(Alert(
                    key=f"ac_health:{room_id}", to=[room.owner] if room.owner else [],
                    title=f"{room.name} AC is cooling slowly",
                    message=f"About {100 * (1 - recent / normal):.0f}% slower than usual. "
                            "Clean the filter; if that doesn't help, the gas may be low."), now)

    def status(self) -> dict:
        now = self.hub.now
        return {r: {"temp": self.temp.get(r), "target": self.target(r, now),
                    "ac": self.mode.get(r, "off")}
                for r, room in self.home.rooms.items() if room.ac}
