"""
Security without cameras: doors, windows, vibration and radar.

Everything here is a quiet phone alert, never a siren: the most likely cause
of "someone's moving and everyone's out" is a dead phone, a guest or the
maid, not a burglar.

* Main door opens, or shakes hard, while everyone's out -> alert.
* Radar sees someone moving for a while while everyone's out -> alert.
* Door or window left open at night -> one reminder.
"""

from __future__ import annotations

from ..model import Alert
from .base import Module


class SecurityModule(Module):
    name = "security"
    TIMES = ("moving_since", "last_alert")

    def __init__(self, hub):
        super().__init__(hub)
        self.cfg = self.home.security
        self.contacts: dict[str, bool] = {}
        self.moving_since: dict[str, float] = {}
        self.last_alert: dict[str, float] = {}
        self.night_reminded = ""

    def _alert(self, key: str, title: str, msg: str, now: float, level: str = "warn") -> None:
        last = self.last_alert.get(key, -1e9)
        if now - last < self.cfg["repeat_min"] * 60:
            return
        self.last_alert[key] = now
        self.hub.notifier.active.pop(key, None)
        self.hub.alert(Alert(key=key, title=title, message=msg, level=level), now)

    def on_reading(self, r) -> None:
        v = r.value
        away = self.hub.presence.everyone_away()
        if r.kind == "contact":
            cid = v.get("id", "")
            self.contacts[cid] = bool(v.get("open"))
            if away and v.get("open"):
                what = "Main door" if cid == self.home.main_door else cid.replace("_", " ")
                self._alert(f"open_away:{cid}", f"{what} opened",
                            "Everyone's phones are out of the house.", r.ts)
        elif r.kind == "vibration" and away and float(v.get("g", v.get("level", 0))) >= \
                float(v.get("threshold", 0.5)):
            self._alert("vibration_away", "Knocking or force on the main door",
                        "Strong vibration while everyone's out.", r.ts)

    def tick(self, now: float) -> None:
        p = self.hub.presence
        away = p.everyone_away()
        for rid, occ in p.occupied.items():
            if away and occ:
                since = self.moving_since.setdefault(rid, now)
                if now - since >= self.cfg["moving_while_away_s"]:
                    name = self.home.rooms[rid].name
                    self._alert(f"moving_away:{rid}", f"Someone's moving in {name}",
                                "But everyone's phones are out. A guest, help, or a phone "
                                "that died? Check if it's unexpected.", now)
            else:
                self.moving_since.pop(rid, None)
        d = self.hub.local(now)
        day = d.strftime("%Y-%m-%d")
        if d.hour == 23 and self.night_reminded != day:
            open_ = [c for c, o in self.contacts.items() if o]
            if open_:
                self.night_reminded = day
                self._alert(f"night_open:{day}", "Still open at 11pm",
                            ", ".join(c.replace("_", " ") for c in sorted(open_)), now,
                            level="info")

    def status(self) -> dict:
        return {"open": sorted(c for c, o in self.contacts.items() if o)}
