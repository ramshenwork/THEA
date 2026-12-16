"""
Who is home, which rooms have people in them, and (when sure) who is where.

* Rooms: mmWave radar. It sees people sitting still, so a room stays occupied
  while someone reads. A short hold covers radar blips.
* Home / away: the hub watches its own Wi-Fi network for each person's phone
  (no router login, works with any Jio or Airtel router). Phones nap, so a
  person is away only after their phone has been unseen for a while. A phone
  geofence or the main door closing behind an empty home confirms it sooner.
* Who is in which room: only from a Bluetooth band or tag that person wears,
  or when it's obvious (one person home, one room occupied). Otherwise THEA
  says "someone" and doesn't guess.
* Only people who opted in are tracked at all.
"""

from __future__ import annotations

from ..netscan import norm_mac
from .base import Module

HOLD_S = 60             # radar: still occupied this long after the last detection
AWAY_AFTER_S = 15 * 60  # Wi-Fi: unseen this long = away
QUICK_AWAY_S = 180      # geofence "left" or door closed + empty home: away after this
TAG_FRESH_S = 90
TAG_MIN_RSSI = -80


class PresenceModule(Module):
    name = "presence"
    TIMES = ("room_seen", "changed_at", "wifi_seen", "left_at", "arrived_at", "approaching_at",
             "home_changed", "tag_seen", "door_closed_at")

    def __init__(self, hub):
        super().__init__(hub)
        self.room_seen: dict[str, float] = {}
        self.room_targets: dict[str, int] = {}
        self.occupied: dict[str, bool] = {r: False for r in self.home.rooms}
        self.changed_at: dict[str, float] = {}
        self.mac_owner = {norm_mac(m): p.id for p in self.home.people.values()
                          for m in p.devices if p.tracking_consent}
        self.tag_owner = {t.lower(): p.id for p in self.home.people.values()
                          for t in p.tags if p.tracking_consent}
        self.wifi_seen: dict[str, float] = {}
        self.left_at: dict[str, float] = {}
        self.arrived_at: dict[str, float] = {}
        self.approaching_at: dict[str, float] = {}
        self.home_state: dict[str, bool] = {}
        self.home_changed: dict[str, float] = {}
        self.tag_seen: dict[str, tuple[str, int, float]] = {}   # person -> (room, rssi, ts)
        self.door_closed_at: float | None = None

    # -- readings ------------------------------------------------------------------
    def on_reading(self, r) -> None:
        v = r.value
        if r.kind == "presence" and r.room in self.home.rooms:
            if v.get("present"):
                self.room_seen[r.room] = r.ts
                self._set_room(r.room, True, r.ts)
            self.room_targets[r.room] = int(v.get("targets", 1 if v.get("present") else 0))
        elif r.kind == "wifi_seen":
            pid = self.mac_owner.get(norm_mac(str(v.get("mac", ""))))
            if pid:
                self.wifi_seen[pid] = r.ts
                self._set_home(pid, True, r.ts)
        elif r.kind == "geofence":
            pid, state = v.get("person"), v.get("state")
            if pid not in self.home.people or not self.home.people[pid].tracking_consent:
                return
            if state == "left":
                self.left_at[pid] = r.ts
            elif state == "arrived":
                self.arrived_at[pid] = r.ts
                self.wifi_seen[pid] = max(self.wifi_seen.get(pid, 0), r.ts)
                self._set_home(pid, True, r.ts)
            elif state == "approaching":
                self.approaching_at[pid] = r.ts
        elif r.kind == "ble":
            pid = self.tag_owner.get(str(v.get("addr", "")).lower())
            rssi = int(v.get("rssi", -100))
            if pid and rssi >= TAG_MIN_RSSI:
                cur = self.tag_seen.get(pid)
                if not cur or cur[0] == r.room or rssi > cur[1] or r.ts - cur[2] > 10:
                    self.tag_seen[pid] = (r.room, rssi, r.ts)
        elif r.kind == "contact" and v.get("id") == self.home.main_door and not v.get("open"):
            self.door_closed_at = r.ts

    def tick(self, now: float) -> None:
        for room, was in list(self.occupied.items()):
            if was and now - self.room_seen.get(room, 0) > HOLD_S:
                self._set_room(room, False, now)
        for pid, person in self.home.people.items():
            if not person.tracking_consent:
                continue
            seen = self.wifi_seen.get(pid)
            if seen is None:
                continue
            unseen = now - seen
            away = unseen > AWAY_AFTER_S
            left = self.left_at.get(pid)
            if left and left >= seen - 60 and now - left >= QUICK_AWAY_S:
                away = True
            d = self.door_closed_at
            if (d and unseen >= QUICK_AWAY_S and now - d >= QUICK_AWAY_S and seen <= d + 60
                    and not any(self.occupied.values())
                    and max(self.room_seen.values(), default=0) <= d + 15):
                away = True
            if away and self.home_state.get(pid, True):
                self._set_home(pid, False, now)

    # -- answers for other modules ---------------------------------------------------
    def is_home(self, pid: str) -> bool | None:
        """True/False for people who opted in; None if THEA doesn't track them."""
        if not self.home.people[pid].tracking_consent:
            return None
        return self.home_state.get(pid)

    def people_home(self) -> list[str]:
        return [p for p, h in self.home_state.items() if h]

    def everyone_away(self) -> bool:
        """Only claims "everyone's out" when every resident opted in and all are away."""
        people = self.home.people.values()
        if not people or not all(p.tracking_consent for p in people):
            return False
        return all(self.home_state.get(p.id) is False for p in people)

    def empty_for(self, room: str, now: float) -> float:
        if self.occupied.get(room):
            return 0.0
        return now - self.changed_at.get(room, 0.0)

    def who_in(self, room: str, now: float) -> list[str]:
        """People known to be in the room. Empty list = unknown, not nobody."""
        if not self.occupied.get(room):
            return []
        sure = [p for p, (rm, _, ts) in self.tag_seen.items()
                if rm == room and now - ts <= TAG_FRESH_S]
        if sure:
            return sure
        home = self.people_home()
        occupied = [r for r, o in self.occupied.items() if o]
        if len(home) == 1 and occupied == [room]:
            return home
        return []

    def status(self) -> dict:
        return {"rooms": {r: {"occupied": o, "people": self.room_targets.get(r, 0)}
                          for r, o in self.occupied.items()},
                "home": {p: h for p, h in self.home_state.items()},
                "everyone_away": self.everyone_away()}

    # -- internals ---------------------------------------------------------------------
    def _set_room(self, room: str, occupied: bool, ts: float) -> None:
        if self.occupied.get(room) == occupied:
            return
        self.occupied[room] = occupied
        self.changed_at[room] = ts
        self.hub.store.log(ts, "room_occupied" if occupied else "room_empty", room=room)

    def _set_home(self, pid: str, home: bool, ts: float) -> None:
        if self.home_state.get(pid) == home:
            return
        self.home_state[pid] = home
        self.home_changed[pid] = ts
        self.hub.store.log(ts, "arrived" if home else "left", person=pid)
