"""
Electricity: what's using it, what it'll cost, and what happens in a power cut.

* Per circuit: PZEM-004T meters report watts; THEA integrates them into kWh
  per day and per month.
* Geyser left on: a geyser circuit drawing power longer than `max_on_min`.
* Bill: month-to-date units projected to month end, priced on the tariff's
  slabs (the shipped slabs are an EXAMPLE; copy your bill's real rates).
* Appliances: sudden steps on the main circuit, matched against the
  appliance wattages in home.json ("AC ~1450 W on"). Unmatched steps are
  kept so the household can name them later.
* Power cuts: the inverter node reports mains and battery voltage; THEA
  estimates how long the battery will last at the current load.
"""

from __future__ import annotations

from ..model import Alert, Command
from .base import Module

MAX_GAP_S = 300        # don't integrate across long sensor gaps
STEP_W = 150           # a jump this big on the main circuit = something switched
MATCH = 0.15           # ±15% wattage match


def bill_for(units: float, tariff: dict) -> float:
    total, prev = float(tariff.get("fixed_per_month", 0)), 0.0
    for upto, rate in tariff["slabs"]:
        cap = units if upto is None else min(units, upto)
        if cap > prev:
            total += (cap - prev) * rate
            prev = cap
        if upto is not None and units <= upto:
            break
    return round(total, 2)


def battery_soc(volts: float, cells_12v: int = 1) -> float:
    """Lead-acid resting voltage -> state of charge (rough, per 12 V battery)."""
    v = volts / max(1, cells_12v)
    return max(0.0, min(1.0, (v - 11.8) / (12.7 - 11.8)))


class EnergyModule(Module):
    name = "energy"
    TIMES = ("last_ts", "on_since", "mains_cut_at")

    def __init__(self, hub):
        super().__init__(hub)
        self.watts: dict[str, float] = {}
        self.last_ts: dict[str, float] = {}
        self.on_since: dict[str, float] = {}
        self.inverter: dict = {}
        self.mains_cut_at: float | None = None
        self.steps: list[dict] = []
        self._main_hist: list[float] = []

    def _main(self) -> str | None:
        for cid, c in self.home.circuits.items():
            if c.get("kind") == "main":
                return cid
        return None

    def on_reading(self, r) -> None:
        if r.kind == "power":
            self._power(r)
        elif r.kind == "inverter":
            self._inverter(r)

    def _power(self, r) -> None:
        cid = r.value.get("circuit")
        if cid not in self.home.circuits:
            return
        w = float(r.value.get("watts", 0))
        prev_w, prev_ts = self.watts.get(cid), self.last_ts.get(cid)
        if prev_w is not None and prev_ts is not None and 0 < r.ts - prev_ts <= MAX_GAP_S:
            kwh = (prev_w + w) / 2 * (r.ts - prev_ts) / 3_600_000
            day = self.hub.local(r.ts).strftime("%Y-%m-%d")
            month = day[:7]
            for key in (f"kwh:{cid}:{day}", f"kwh:{cid}:{month}"):
                self.hub.store.put(key, round(self.hub.store.get(key, 0.0) + kwh, 5))
        self.watts[cid], self.last_ts[cid] = w, r.ts
        circuit = self.home.circuits[cid]
        if w > circuit.get("on_w", 300):
            self.on_since.setdefault(cid, r.ts)
        else:
            self.on_since.pop(cid, None)
            self.hub.notifier.active.pop(f"left_on:{cid}", None)
        if cid == self._main() and prev_w is not None:
            self._step(prev_w, w, r.ts)

    def _step(self, before: float, after: float, ts: float) -> None:
        hist = self._main_hist
        hist.append(after)
        del hist[:-3]
        delta = after - before
        if abs(delta) < STEP_W:
            return
        size = abs(delta)
        name = None
        for appliance, watts in self.home.appliances.items():
            if abs(size - watts) <= watts * MATCH:
                name = appliance
                break
        ev = {"ts": ts, "watts": round(size), "on": delta > 0, "appliance": name}
        self.steps.append(ev)
        del self.steps[:-200]
        self.hub.store.log(ts, "appliance", appliance=name or "unknown", watts=round(size),
                           on=delta > 0)

    def _inverter(self, r) -> None:
        v = r.value
        self.inverter = dict(v, ts=r.ts)
        mains = bool(v.get("mains", True))
        if not mains and self.mains_cut_at is None:
            self.mains_cut_at = r.ts
            self.hub.store.log(r.ts, "power_cut")
            hrs = self.backup_hours()
            msg = (f"Running on inverter. About {hrs:.1f} h of backup at the current load."
                   if hrs is not None else "Running on inverter.")
            self.hub.alert(Alert(key="power_cut", title="Power cut", message=msg), r.ts)
            # big loads off so the battery lasts
            for cid, c in self.home.circuits.items():
                if c.get("shed_on_cut") and self.hub.is_on(cid):
                    self.hub.send(Command(cid, "off", reason="power cut: saving battery"), r.ts)
        elif mains and self.mains_cut_at is not None:
            mins = (r.ts - self.mains_cut_at) / 60
            self.mains_cut_at = None
            self.hub.store.log(r.ts, "power_back", minutes=round(mins))
            self.hub.notifier.clear("power_cut", r.ts, f"Power's back after {mins:.0f} min.")
        if not mains and (soc := self.soc()) is not None and soc < 0.2:
            self.hub.alert(Alert(key="inverter_low", level="warn", title="Inverter battery low",
                                 message=f"About {soc * 100:.0f}% left. Switch off what you "
                                         "don't need."), r.ts)

    def soc(self) -> float | None:
        if "soc" in self.inverter:
            return float(self.inverter["soc"])
        if "battery_v" in self.inverter:
            return battery_soc(float(self.inverter["battery_v"]),
                               int(self.inverter.get("cells_12v", 1)))
        return None

    def backup_hours(self) -> float | None:
        soc, load = self.soc(), float(self.inverter.get("load_w", 0))
        if load <= 0:                      # no load from the inverter: the main meter's
            main = self._main()            # reading, if it's fresh (it's on the inverter side)
            if main and self.hub.now - self.last_ts.get(main, -1e9) <= 120:
                load = self.watts.get(main, 0.0)
        wh = float(self.inverter.get("battery_wh", 0))
        if soc is None or load <= 0 or wh <= 0:
            return None
        return soc * wh * 0.8 / load      # ~80% usable through the inverter

    def tick(self, now: float) -> None:
        for cid, since in self.on_since.items():
            c = self.home.circuits[cid]
            limit = c.get("max_on_min")
            if c.get("kind") == "geyser" and self.hub.water.geyser_until is not None:
                continue                   # THEA switched it on for a bath; it'll switch it off
            if limit and now - since >= limit * 60:
                self.hub.alert(Alert(key=f"left_on:{cid}", level="warn",
                                     title=f"{c.get('name', cid)} left on",
                                     message=f"On for {(now - since) / 60:.0f} minutes."), now)

    def month_units(self, now: float) -> float:
        main = self._main()
        month = self.hub.local(now).strftime("%Y-%m")
        if main:
            return self.hub.store.get(f"kwh:{main}:{month}", 0.0)
        return sum(self.hub.store.get(f"kwh:{c}:{month}", 0.0) for c in self.home.circuits)

    def bill_estimate(self, now: float) -> dict:
        d = self.hub.local(now)
        start = d.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        nxt = (start.replace(month=start.month % 12 + 1, year=start.year + start.month // 12))
        frac = max(1e-6, (d - start) / (nxt - start))
        units = self.month_units(now)
        projected = units / frac if frac > 0.05 else None
        return {"units_so_far": round(units, 1),
                "projected_units": round(projected) if projected else None,
                "bill_so_far": bill_for(units, self.home.tariff),
                "projected_bill": bill_for(projected, self.home.tariff) if projected else None,
                "tariff": self.home.tariff.get("name", "")}

    def status(self) -> dict:
        now = self.hub.now
        return {"watts": self.watts, "bill": self.bill_estimate(now),
                "power_cut": self.mains_cut_at is not None,
                "backup_hours": self.backup_hours() if self.mains_cut_at else None,
                "recent_appliances": self.steps[-5:]}

