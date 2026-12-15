"""
The hub: every reading goes in here, every command and alert comes out.

It owns no logic of its own beyond routing. Each capability is a module, so a
home without a water tank simply has the water module doing nothing.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from .model import Alert, Command, Home, Reading
from .notify import Notifier
from .store import Store

logger = logging.getLogger(__name__)


class Hub:
    def __init__(self, home: Home, store: Store | None = None, notifier: Notifier | None = None,
                 publish=None, clock=time.time):
        self.home = home
        self.store = store or Store()
        s = home.safety
        self.notifier = notifier or Notifier(home, escalate_every_s=s["escalate_every_s"],
                                             escalate_max=s["escalate_max"],
                                             allow_internet=home.privacy["internet"])
        self.clock = clock
        self.tz = ZoneInfo(home.timezone)
        self._publish = publish            # called with each Command (MQTT bridge)
        self.devices: dict[str, dict] = {} # last state THEA asked each device for
        self.outbox: list[tuple[float, Command]] = []
        self.last_seen: dict[tuple[str, str], float] = {}   # (room, kind) -> ts
        self.rejected: dict[str, int] = {}                   # node/room -> bad readings dropped
        self.node_status: dict[str, str] = {}                # room -> online / offline (MQTT will)
        self._pruned_day = -1
        self.now = clock()

        from .modules import (ClimateModule, EnergyModule, LearningModule, LightsModule,
                              PresenceModule, SafetyModule, SecurityModule, WaterModule)
        self.presence = PresenceModule(self)
        self.learning = LearningModule(self)
        self.climate = ClimateModule(self)
        self.safety = SafetyModule(self)
        self.energy = EnergyModule(self)
        self.water = WaterModule(self)
        self.lights = LightsModule(self)
        self.security = SecurityModule(self)
        self.modules = [self.presence, self.learning, self.climate, self.safety, self.energy,
                        self.water, self.lights, self.security]

    # -- input -------------------------------------------------------------------
    def feed(self, r: Reading) -> None:
        from .validate import clean
        checked = clean(r)
        if checked is None:
            self.rejected[r.node or r.room or "?"] = self.rejected.get(r.node or r.room or "?", 0) + 1
            logger.debug("dropped bad reading %s/%s", r.room, r.kind)
            return
        r = checked
        if r.kind == "status":
            self.node_status[r.room or r.node] = r.value["value"]
            return
        if not r.ts or r.ts > self.clock() + 300:   # missing, or from the future
            r.ts = self.clock()
        self.now = max(self.now, r.ts)
        self.last_seen[(r.room, r.kind)] = r.ts
        for m in self.modules:
            try:
                m.on_reading(r)
            except Exception:
                logger.exception("%s failed on %s", m.name, r.kind)

    def tick(self, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        self.now = max(self.now, now)
        for m in self.modules:
            try:
                m.tick(now)
            except Exception:
                logger.exception("%s tick failed", m.name)
        self.notifier.tick(now)
        day = int(now // 86400)
        if day != self._pruned_day:
            self._pruned_day = day
            keep = float(self.home.privacy["retention_days"]) * 86400
            self.store.prune(now - keep)

    # -- output ------------------------------------------------------------------
    def send(self, cmd: Command, now: float | None = None) -> bool:
        """Send only if it changes something. True if sent."""
        now = self.now if now is None else now
        want = {"action": cmd.action, **cmd.params}
        if self.devices.get(cmd.device) == want:
            return False
        self.devices[cmd.device] = want
        self.outbox.append((now, cmd))
        if len(self.outbox) > 2000:
            del self.outbox[:500]
        self.store.log(now, "command", device=cmd.device, action=cmd.action,
                       params=cmd.params, reason=cmd.reason)
        if self._publish:
            try:
                self._publish(cmd)
            except Exception:
                logger.exception("publish failed for %s", cmd.device)
        return True

    def alert(self, a: Alert, now: float | None = None) -> bool:
        now = self.now if now is None else now
        sent = self.notifier.alert(a, now)
        if sent:
            self.store.log(now, "alert", key=a.key, title=a.title, message=a.message,
                           level=a.level)
        return sent

    def is_on(self, device: str) -> bool:
        return (self.devices.get(device) or {}).get("action") in ("on", "set")

    # -- time --------------------------------------------------------------------
    def local(self, ts: float | None = None) -> datetime:
        return datetime.fromtimestamp(self.now if ts is None else ts, self.tz)

    def status(self) -> dict:
        return {"home": self.home.name, "at": self.local().isoformat(timespec="minutes"),
                "rejected_readings": dict(self.rejected),
                "nodes": dict(self.node_status),
                **{m.name: m.status() for m in self.modules},
                "active_alerts": [{"key": k, "title": v.alert.title, "level": v.alert.level,
                                   "acked": v.acked}
                                  for k, v in self.notifier.active.items()]}
