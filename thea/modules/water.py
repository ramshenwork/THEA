"""
Water: the overhead tank, leaks, and the geyser.

Tank
  Motor on at `low_pct`, off at `high_pct`, so it never overflows. Safety
  stops: the level isn't rising after `dry_run_min` (no supply: a dry-running
  pump burns out) or the motor has run `max_run_min` (sensor stuck?). Both
  stop the motor, alert, and lock it out for a while. No motor during a power
  cut (it would drain the inverter).
  The tank dropping fast with the motor off -> "tap left open or leak?"

Leaks
  A wet sensor under a sink stops the motor and alerts everyone.

Geyser
  Heats up `bath_lead_min` before each person's bath time (from home.json),
  only if that person is home, and switches off after `bath_len_min`.
"""

from __future__ import annotations

from ..model import Alert, Command
from .base import Module

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _days(spec: str) -> set[int]:
    spec = (spec or "daily").lower()
    if spec in ("daily", "all", "*"):
        return set(range(7))
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = (DAYS.index(x.strip()[:3]) for x in part.split("-"))
            out |= set(range(a, b + 1)) if a <= b else set(range(a, 7)) | set(range(0, b + 1))
        elif part[:3] in DAYS:
            out.add(DAYS.index(part[:3]))
    return out


class WaterModule(Module):
    name = "water"
    TIMES = ("motor_on_at", "lockout_until", "geyser_until")

    def __init__(self, hub):
        super().__init__(hub)
        self.cfg = self.home.water
        self.level: float | None = None
        self.history: list[tuple[float, float]] = []
        self.motor_on_at: float | None = None
        self.motor_start_level: float | None = None
        self.lockout_until = 0.0
        self.geyser_until: float | None = None
        self.leaks: set[str] = set()

    @property
    def motor(self) -> str:
        return self.cfg["motor"]

    def on_reading(self, r) -> None:
        if r.kind == "tank" and r.value.get("tank", self.cfg["tank"]) == self.cfg["tank"]:
            self.level = float(r.value["level_pct"])
            self.history.append((r.ts, self.level))
            cutoff = r.ts - 2 * 3600
            self.history = [(t, l) for t, l in self.history if t >= cutoff]
            self._control(r.ts)
        elif r.kind == "relay":
            self._relay(r)
        elif r.kind == "leak":
            where = r.room or r.value.get("id", "")
            if r.value.get("wet"):
                if where not in self.leaks:
                    self.leaks.add(where)
                    self._motor_off(r.ts, "leak detected")
                    name = self.home.rooms[where].name if where in self.home.rooms else where
                    self.hub.alert(Alert(key=f"leak:{where}", level="urgent", escalate=True,
                                         title=f"Water leak: {name}",
                                         message="The tank motor is off. Check under the sink "
                                                 "and close the valve."), r.ts)
            elif where in self.leaks:
                self.leaks.discard(where)
                self.hub.notifier.clear(f"leak:{where}", r.ts, "Leak sensor is dry again.")

    def _control(self, now: float) -> None:
        lvl, cfg = self.level, self.cfg
        if lvl is None:
            return
        on = self.motor_on_at is not None
        if on and lvl >= cfg["high_pct"]:
            self._motor_off(now, "tank full")
            for key in ("dry_run", "motor_long"):       # it worked: next trouble alerts again
                self.hub.notifier.active.pop(key, None)
        elif (not on and lvl <= cfg["low_pct"] and now >= self.lockout_until
              and not self.leaks and not self.hub.energy.mains_cut_at):
            self.motor_on_at, self.motor_start_level = now, lvl
            self.hub.send(Command(self.motor, "on", reason=f"tank at {lvl:.0f}%"), now)

    def _relay(self, r) -> None:
        """The node switched a relay off by itself (its own limits, or a reboot)."""
        dev, why = r.value["device"], r.value.get("why", "")
        if r.value["on"]:
            return
        if dev == self.motor and self.motor_on_at is not None:
            self.motor_on_at = None             # not a dry run: the node stopped it
            if "too long" in why:
                self.lockout_until = r.ts + self.cfg["lockout_min"] * 60
                self.hub.alert(Alert(key="motor_long", level="warn", title="Motor ran too long",
                                     message="The water node stopped it at its own time "
                                             "limit. Check the tank sensor."), r.ts)
        if dev == self.cfg.get("geyser"):
            self.geyser_until = None

    def manual_motor(self, on: bool, now: float, who: str) -> tuple[bool, str]:
        """A person (or their assistant) switches the motor. Same rules as automation."""
        if not on:
            if self.motor_on_at is None and not self.hub.is_on(self.motor):
                return True, "The motor is already off."
            self._motor_off(now, who)
            return True, "Motor off sent."
        if self.leaks:
            return False, "A water leak is active; the motor stays off until it's dry."
        if self.hub.energy.mains_cut_at is not None:
            return False, "Power cut: the pump can't run on the inverter."
        if now < self.lockout_until:
            mins = (self.lockout_until - now) / 60
            return False, f"The motor is locked out for {mins:.0f} more min (dry run or ran too long)."
        if self.level is None:
            return False, "No tank level yet, so THEA won't pump blind."
        if self.level >= self.cfg["high_pct"]:
            return False, f"The tank is already {self.level:.0f}% full."
        if self.motor_on_at is not None:
            return True, "The motor is already running."
        self.motor_on_at, self.motor_start_level = now, self.level
        self.hub.send(Command(self.motor, "on", reason=who), now, manual=True)
        return True, (f"Motor on sent (tank at {self.level:.0f}%). It stops by itself when full, "
                      "on a dry run, or at the time limit.")

    def manual_geyser(self, geyser: str, on: bool, minutes: float, now: float,
                      who: str) -> tuple[bool, str]:
        if not on:
            self.geyser_until = None
            self.hub.send(Command(geyser, "off", reason=who), now, manual=True)
            return True, "Geyser off sent."
        if self.hub.energy.mains_cut_at is not None:
            return False, "Power cut: the geyser would drain the inverter battery."
        self.geyser_until = now + minutes * 60
        self.hub.send(Command(geyser, "on", reason=who), now, manual=True)
        return True, f"Geyser on for {minutes:.0f} min, then THEA switches it off."

    def _motor_off(self, now: float, reason: str) -> None:
        if self.motor_on_at is None and not self.hub.is_on(self.motor):
            return
        self.hub.send(Command(self.motor, "off", reason=reason), now)
        if not self.hub.is_on(self.motor):              # held (gas leak)? keep trying
            self.motor_on_at = None

    def tick(self, now: float) -> None:
        cfg = self.cfg
        if self.hub.energy.mains_cut_at is not None and self.motor_on_at is not None:
            self._motor_off(now, "power cut: the pump has stopped")   # not a dry run
        if self.motor_on_at is not None and self.level is not None:
            ran = now - self.motor_on_at
            rise = self.level - (self.motor_start_level or self.level)
            if ran >= cfg["dry_run_min"] * 60 and rise < cfg["dry_run_rise_pct"]:
                self._motor_off(now, "dry run: no water coming in")
                self.lockout_until = now + cfg["lockout_min"] * 60
                self.hub.alert(Alert(key="dry_run", level="warn", title="Motor stopped: dry run",
                                     message="The tank wasn't filling, so the motor was stopped "
                                             "to protect it. THEA will try again in "
                                             f"{cfg['lockout_min']} min."), now)
            elif ran >= cfg["max_run_min"] * 60:
                self._motor_off(now, "ran too long")
                self.lockout_until = now + cfg["lockout_min"] * 60
                self.hub.alert(Alert(key="motor_long", level="warn", title="Motor ran too long",
                                     message="Stopped it after "
                                             f"{cfg['max_run_min']} min. Check the tank sensor."),
                               now)
        self._fast_drain(now)
        self._geyser(now)

    def _fast_drain(self, now: float) -> None:
        cfg = self.cfg
        if self.motor_on_at is not None or len(self.history) < 2:
            return
        window = [(t, l) for t, l in self.history if now - t <= cfg["fast_drain_min"] * 60]
        if len(window) >= 2 and max(l for _, l in window) - window[-1][1] >= cfg["fast_drain_pct"]:
            self.hub.alert(Alert(key="fast_drain", level="warn", title="Tank emptying fast",
                                 message=f"Down {max(l for _, l in window) - window[-1][1]:.0f}% "
                                         f"in {cfg['fast_drain_min']} min. A tap left open, or a "
                                         "leak?"), now)
        else:
            self.hub.notifier.active.pop("fast_drain", None)

    def _geyser(self, now: float) -> None:
        geyser = self.cfg.get("geyser")
        if not geyser or geyser not in self.home.circuits:
            return
        if self.geyser_until is not None:
            if now >= self.geyser_until:
                self.hub.send(Command(geyser, "off", reason="bath time over"), now)
                if not self.hub.is_on(geyser):      # held (gas leak)? keep trying
                    self.geyser_until = None
            return
        # Look ahead by the heating lead time, so a 00:10 bath heats from 23:50 the day before.
        d = self.hub.local(now + self.cfg["bath_lead_min"] * 60)
        minute = d.hour * 60 + d.minute
        for bath in self.home.baths:
            if d.weekday() not in _days(bath.get("days", "daily")):
                continue
            try:
                hh, mm = (int(x) for x in str(bath["time"]).split(":"))
            except (KeyError, ValueError):
                continue
            start = hh * 60 + mm
            if start <= minute < start + 2 and self.hub.presence.is_home(bath["person"]) is not False:
                if self.hub.energy.mains_cut_at:
                    return
                self.geyser_until = now + (self.cfg["bath_lead_min"] + self.cfg["bath_len_min"]) * 60
                self.hub.send(Command(geyser, "on", reason=f"{bath['person']}'s bath at "
                                                           f"{bath['time']}"), now)
                return

    def status(self) -> dict:
        return {"tank_pct": self.level, "motor": "on" if self.motor_on_at else "off",
                "locked_out": self.hub.now < self.lockout_until, "leaks": sorted(self.leaks),
                "geyser_on": self.geyser_until is not None}
