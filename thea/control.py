"""
Direct control of the home's appliances, for people and their AI assistants.

This is real control: a request becomes a Command, the hub publishes it on MQTT
(thea/<home>/cmd/<device>), and the node switches the contactor or sends the AC's
IR code. Nothing here asks an AI to do anything; an assistant only *calls* these
functions (through the local API, via the MCP tools), and every call goes through
the same safety rules as THEA's own automation:

  * a confirmed gas leak: nothing is switched at all (a relay spark could ignite it)
  * motor: not during a leak, a power cut, a dry-run lockout, or into a full tank;
    once on, the usual dry-run and max-run checks still stop it
  * geyser: always on a timer (never left on), not during a power cut
  * AC: someone else's bedroom only by its owner; setpoint 16-30 °C
  * the nodes keep their own hard limits whatever the hub says

A manual AC or light setting is held for `manual_hold_min` so THEA's automation
doesn't undo it a minute later. The node's relay report (kind "relay") tells the
hub what really happened, and `devices()` shows it.
"""

from __future__ import annotations

from .model import Command, Reading

DEFAULT_HOLD_MIN = 120


def _kind(hub, device: str) -> tuple[str, str] | None:
    """(kind, room) for a device id, or None if THEA doesn't control it."""
    for rid, room in hub.home.rooms.items():
        if room.ac and room.ac.get("id") == device:
            return "ac", rid
        if device in room.lights:
            return "light", rid
    water = hub.home.water or {}
    if device == water.get("motor"):
        return "motor", ""
    if device == water.get("geyser") or (device in hub.home.circuits
                                          and hub.home.circuits[device].get("kind") == "geyser"):
        return "geyser", ""
    return None


def _may_use(hub, person: str, room_id: str) -> bool:
    if not room_id:
        return True
    room = hub.home.rooms[room_id]
    return not (room.kind == "bedroom" and room.owner and room.owner != person)


def _gas_leak(hub) -> bool:
    return any(kind == "gas" for kind, _ in hub.safety.active)


def devices(hub, person: str) -> list[dict]:
    """Everything this person may switch, with what THEA last asked for and what the
    node last reported (relays only: the AC is infrared, so there's no feedback)."""
    out = []
    ids = [r.ac["id"] for r in hub.home.rooms.values() if r.ac]
    ids += [lt for r in hub.home.rooms.values() for lt in r.lights]
    water = hub.home.water or {}
    ids += [d for d in (water.get("motor"), water.get("geyser")) if d]
    for dev in dict.fromkeys(ids):
        k = _kind(hub, dev)
        if not k or not _may_use(hub, person, k[1]):
            continue
        kind, room = k
        out.append({"device": dev, "kind": kind, "room": room,
                    "actions": ACTIONS[kind],
                    "asked": hub.devices.get(dev),
                    "reported": hub.reported.get(dev),
                    "held_until": hub.holds.get(dev)})
    return out


ACTIONS = {
    "ac": {"set": {"setpoint": "16-30 °C"}, "off": {}},
    "light": {"set": {"level": "1-100 %"}, "off": {}},
    "motor": {"on": {}, "off": {}},
    "geyser": {"on": {"minutes": "5-60, default 30"}, "off": {}},
}


def control(hub, person: str, device: str, action: str, params: dict | None = None,
            now: float | None = None) -> dict:
    """Switch one appliance. Returns {"ok": bool, "message": str, ...}."""
    now = hub.clock() if now is None else now
    params = params if isinstance(params, dict) else {}
    k = _kind(hub, str(device))
    if not k:
        return {"ok": False, "message": f"THEA doesn't control '{device}'."}
    kind, room = k
    if not _may_use(hub, person, room):
        return {"ok": False, "message": "That's someone else's bedroom; only they can change it."}
    if action not in ACTIONS[kind]:
        return {"ok": False, "message": f"{kind} accepts: {', '.join(ACTIONS[kind])}."}
    if _gas_leak(hub):
        return {"ok": False, "message": "A gas leak is active: THEA won't switch anything "
                                        "(a spark could ignite it). Ventilate and close the "
                                        "cylinder valve first."}
    who = f"{person} asked"
    hold_s = float(hub.home.climate.get("manual_hold_min", DEFAULT_HOLD_MIN)) * 60

    if kind == "ac":
        if action == "off":
            cmd = Command(device, "off", {}, reason=who)
            hub.climate.mode[room] = "off"
        else:
            sp = params.get("setpoint", hub.climate.target(room, now))
            if isinstance(sp, bool) or not isinstance(sp, (int, float)) or not 16 <= sp <= 30:
                return {"ok": False, "message": "setpoint must be 16-30 °C."}
            cmd = Command(device, "set", {"power": "on", "mode": "cool",
                                          "setpoint": round(sp)}, reason=who)
            hub.climate.mode[room] = "full"
            hub.climate.ac_on_since.setdefault(room, now)
            # how they set the AC is what THEA learns their comfort from
            hub.feed(Reading("setpoint", room, {"temp": float(sp), "person": person}, ts=now))
        hub.holds[device] = now + hold_s
        sent = hub.send(cmd, now, manual=True)
        return {"ok": True, "sent": sent, "message": f"AC {action} sent; THEA keeps your setting "
                                                     f"for {hold_s / 60:.0f} min."}

    if kind == "light":
        if action == "off":
            cmd = Command(device, "off", {}, reason=who)
        else:
            lvl = params.get("level", 100)
            if isinstance(lvl, bool) or not isinstance(lvl, (int, float)) or not 1 <= lvl <= 100:
                return {"ok": False, "message": "level must be 1-100."}
            cmd = Command(device, "set", {"on": True, "level": round(lvl)}, reason=who)
        hub.holds[device] = now + hold_s
        sent = hub.send(cmd, now, manual=True)
        return {"ok": True, "sent": sent, "message": f"Light {action} sent."}

    if kind == "motor":
        ok, msg = hub.water.manual_motor(action == "on", now, who)
        return {"ok": ok, "message": msg}

    # geyser
    if action == "off":
        ok, msg = hub.water.manual_geyser(device, False, 0, now, who)
    else:
        mins = params.get("minutes", 30)
        if isinstance(mins, bool) or not isinstance(mins, (int, float)) or not 5 <= mins <= 60:
            return {"ok": False, "message": "minutes must be 5-60."}
        ok, msg = hub.water.manual_geyser(device, True, float(mins), now, who)
    return {"ok": ok, "message": msg}
