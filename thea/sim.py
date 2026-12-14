"""
A simulated day in a Hyderabad flat, so all of THEA can be seen working
before a single sensor is soldered.

Three people (Sushen, Amma, Nanna), three ACs on a 3 kW budget, a geyser,
an overhead tank, a hot afternoon, an evening shower, a power cut, a gas
false-alarm blip and then a real leak. Room temperatures follow a simple
heat model that reacts to the commands THEA sends.

  python -m thea sim            prints the day and the power saved
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .hub import Hub
from .model import Home, Reading

HERE = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Asia/Kolkata")


def outdoor(minute: int) -> float:
    """27 °C at 5am, 38 °C at 3pm."""
    h = minute / 60
    return 32.5 + 5.5 * math.sin((h - 9) / 24 * 2 * math.pi)


def at(h: int, m: int = 0) -> int:
    return h * 60 + m


# where people are, minute ranges [start, end)
SCHEDULE = {
    "sushen": [(at(0), at(7, 15), "bed_sushen"), (at(7, 15), at(7, 50), "corridor"),
               (at(7, 50), at(9, 10), "hall"), (at(9, 10), at(9, 15), "corridor"),
               (at(18, 50), at(19, 30), "bed_sushen"), (at(19, 30), at(20, 0), "hall"),
               (at(20, 0), at(24), "bed_sushen")],
    "amma": [(at(0), at(6, 0), "bed_parents"), (at(6, 0), at(9, 30), "kitchen"),
             (at(9, 30), at(13, 0), "hall"), (at(13, 0), at(16, 0), "bed_parents"),
             (at(16, 0), at(19, 30), "hall"), (at(19, 30), at(20, 30), "kitchen"),
             (at(20, 30), at(22, 30), "hall"), (at(22, 30), at(24), "bed_parents")],
    "nanna": [(at(0), at(6, 15), "bed_parents"), (at(6, 15), at(7, 10), "corridor"),
              (at(7, 10), at(13, 0), "hall"), (at(13, 0), at(16, 0), "bed_parents"),
              (at(16, 0), at(22, 30), "hall"), (at(22, 30), at(24), "bed_parents")],
}
AWAY = {"sushen": [(at(9, 15), at(18, 50))]}


def where(person: str, minute: int) -> str | None:
    for s, e, room in SCHEDULE[person]:
        if s <= minute < e:
            return room
    return None


class House:
    """Heat and water physics that respond to THEA's commands."""

    def __init__(self, home: Home):
        self.home = home
        self.temp = {r: 29.0 for r in home.rooms}
        self.tank = 60.0
        self.supply = True

    def step(self, minute: int, hub: Hub, occupants: dict[str, int]) -> dict[str, float]:
        out = outdoor(minute)
        ac_kw: dict[str, float] = {}
        for rid, room in self.home.rooms.items():
            t = self.temp[rid]
            t += (out - t) * 0.012 + occupants.get(rid, 0) * 0.004
            if room.ac:
                cmd = hub.devices.get(room.ac["id"]) or {}
                if cmd.get("action") == "set" and cmd.get("power") == "on":
                    setp = float(cmd["setpoint"])
                    eco = hub.climate.mode.get(rid) == "eco"
                    if t > setp - 0.3:
                        t -= 0.10 if not eco else 0.07
                        ac_kw[rid] = room.ac["kw"] * (0.6 if eco else 1.0)
                    else:
                        ac_kw[rid] = room.ac["kw"] * 0.25          # inverter idling
            self.temp[rid] = t
        # water: use in the morning and evening, motor fills ~1%/min if supply
        use = 0.35 if at(6) <= minute < at(9) or at(19) <= minute < at(21) else 0.03
        self.tank = max(0.0, self.tank - use)
        if hub.is_on(hub.home.water["motor"]) and self.supply:
            self.tank = min(100.0, self.tank + 2.5)
        return ac_kw


def run_day(day: datetime | None = None, verbose: bool = True) -> dict:
    home = Home.load(HERE / "home.example.json")
    day = day or datetime(2026, 5, 18, tzinfo=TZ)      # a hot Monday in May
    t0 = day.timestamp()
    clock = [t0]
    from .notify import Notifier
    quiet = Notifier(home, escalate_every_s=home.safety["escalate_every_s"],
                     escalate_max=home.safety["escalate_max"], send=lambda *a: None)
    hub = Hub(home, notifier=quiet, clock=lambda: clock[0])
    house = House(home)
    log: list[str] = []
    shown_alerts = 0
    shown_cmds = 0
    ac_kwh = 0.0
    naive_kwh = 0.0
    mac = {p.id: p.devices[0] for p in home.people.values()}
    tag = {p.id: p.tags[0] for p in home.people.values() if p.tags}

    def feed(kind, room="", **value):
        hub.feed(Reading(kind, room, value, ts=clock[0]))

    for minute in range(0, 24 * 60):
        clock[0] = t0 + minute * 60
        away = {p for p, spans in AWAY.items() if any(s <= minute < e for s, e in spans)}
        occ: dict[str, int] = {}
        for p in SCHEDULE:
            if p in away:
                continue
            r = where(p, minute)
            if r:
                occ[r] = occ.get(r, 0) + 1
        # --- scripted events -------------------------------------------------
        if minute == at(9, 15):
            feed("contact", id="main_door", open=True)
            feed("contact", id="main_door", open=False)
        if minute == at(18, 30):
            feed("geofence", person="sushen", state="approaching")
        if minute == at(18, 50):
            feed("contact", id="main_door", open=True)
            feed("contact", id="main_door", open=False)
            feed("geofence", person="sushen", state="arrived")
        if minute == at(20, 5):
            feed("setpoint", "bed_sushen", temp=23)                 # Sushen likes it cooler
        if minute == at(20, 30):
            feed("contact", id="win_sushen", open=True)
        if minute == at(21, 0):
            feed("weather", temp=26.0, rain=True)
        if minute == at(21, 20):
            feed("contact", id="win_sushen", open=False)
        if at(20, 0) <= minute < at(21, 0):
            house.supply = False                                  # municipal supply off
        else:
            house.supply = True
        # --- sensors ------------------------------------------------------------
        for rid in home.rooms:
            feed("presence", rid, present=rid in occ, targets=occ.get(rid, 0))
            feed("climate", rid, temp=round(house.temp[rid], 2), humidity=55)
            feed("lux", rid, lux=600 if at(7) <= minute < at(18, 15) else 5)
        if minute % 5 == 0:
            for p in home.people:
                if p not in away:
                    feed("wifi_seen", mac=mac[p])
        if minute % 2 == 0:
            for p, addr in tag.items():
                r = where(p, minute)
                if p not in away and r:
                    feed("ble", r, addr=addr, rssi=-60)
        if minute % 15 == 0 and minute < at(21):
            feed("weather", temp=round(outdoor(minute), 1), rain=False)
        gas = 1300 if minute == at(13, 2) else (1800 if at(19, 40) <= minute < at(19, 46) else 80)
        feed("gas", "kitchen", ppm=gas)
        if minute == at(19, 40):                                  # leak: readings every 10 s
            for s in (10, 20, 30, 40):
                hub.feed(Reading("gas", "kitchen", {"ppm": 1800}, ts=clock[0] + s))
        feed("tank", level_pct=round(house.tank, 1))
        cut = at(21, 30) <= minute < at(22, 10)
        feed("inverter", mains=not cut, battery_v=12.4 - (0.3 if cut else 0), load_w=400,
             battery_wh=1800)
        geyser_on = hub.is_on("geyser") and not cut
        motor_on = hub.is_on("motor_main")
        ac = house.step(minute, hub, occ)
        main_w = 250 + 2000 * geyser_on + 750 * motor_on + sum(ac.values()) * 1000
        feed("power", circuit="main", watts=main_w)
        feed("power", circuit="geyser", watts=2000 if geyser_on else 0)
        hub.tick(clock[0])
        if minute == at(19, 43):
            hub.notifier.ack("gas:kitchen")                       # Amma taps OK
        # --- accounting -----------------------------------------------------------
        ac_kwh += sum(ac.values()) / 60
        for rid, room in home.rooms.items():                      # naive: every occupied room's AC flat out
            if room.ac and occ.get(rid) and house.temp[rid] > 24.5:
                naive_kwh += room.ac["kw"] / 60
        # --- narrate ---------------------------------------------------------------
        stamp = datetime.fromtimestamp(clock[0], TZ).strftime("%H:%M")
        for ts, cmd in hub.outbox[shown_cmds:]:
            if cmd.device.startswith(("ac_", "geyser", "motor")):
                p = cmd.params
                what = (f"cool to {p['setpoint']}°C" if "setpoint" in p else cmd.action)
                log.append(f"{stamp}  ⚙ {cmd.device:<11} {what:<12} ({cmd.reason})")
        shown_cmds = len(hub.outbox)
        for s in hub.notifier.sent[shown_alerts:]:
            rep = f" [reminder {s.repeat}]" if s.repeat else ""
            log.append(f"{stamp}  📱 {s.alert.title}{rep} → {', '.join(s.to)}")
        shown_alerts = len(hub.notifier.sent)

    summary = {"ac_kwh": round(ac_kwh, 1), "naive_ac_kwh": round(naive_kwh, 1),
               "saved_pct": round(100 * (1 - ac_kwh / naive_kwh)) if naive_kwh else 0,
               "learned_sushen_evening": hub.climate.pref("sushen", 20),
               "alerts": len(hub.notifier.sent), "bill": hub.energy.bill_estimate(clock[0])}
    if verbose:
        print("\n".join(log))
        print(f"\nAC energy today: {summary['ac_kwh']} kWh with THEA vs "
              f"{summary['naive_ac_kwh']} kWh if every occupied room ran its AC flat out "
              f"({summary['saved_pct']}% less).")
    return {"log": log, "hub": hub, **summary}
