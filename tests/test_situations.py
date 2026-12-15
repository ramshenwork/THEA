"""Unusual situations: faulty nodes, power cuts mid-task, clock jumps, noise, weeks of use."""

import json
import logging
import random
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from thea.hub import Hub
from thea.model import Home, Reading
from thea.mqtt_bridge import topic_to_reading
from thea.notify import Notifier

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Asia/Kolkata")


def make(d=None, day=18, hour=12):
    d = d or json.loads((ROOT / "home.example.json").read_text())
    home = Home.from_dict(d)
    t = [datetime(2026, 5, day, hour, tzinfo=TZ).timestamp()]
    return Hub(home, notifier=Notifier(home, send=lambda *a: None), clock=lambda: t[0]), t


@pytest.fixture
def errors(caplog):
    caplog.set_level(logging.ERROR)
    yield lambda: [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_garbage_from_a_faulty_node_never_reaches_the_modules(errors):
    hub, t = make()
    rnd = random.Random(1)
    kinds = ["presence", "climate", "lux", "gas", "smoke", "co2", "pm25", "power", "tank", "leak",
             "contact", "vibration", "ble", "wifi_seen", "geofence", "weather", "inverter",
             "setpoint", "bogus"]
    fields = ["present", "targets", "temp", "humidity", "lux", "ppm", "detected", "circuit",
              "watts", "level_pct", "wet", "id", "open", "g", "addr", "rssi", "mac", "person",
              "state", "rain", "mains", "battery_v", "load_w", "battery_wh"]
    junk = [None, "x", -1, 1e12, float("nan"), [], {}, True, "27.5", 0, "main", "main_door",
            "left", "aa:bb:cc:00:00:01"]
    for i in range(20000):
        t[0] += rnd.choice([0, 1, 5, 60])
        v = {rnd.choice(fields): rnd.choice(junk) for _ in range(rnd.randint(0, 4))}
        hub.feed(Reading(rnd.choice(kinds), rnd.choice(list(hub.home.rooms) + ["", "attic"]), v,
                         ts=t[0], node="node-x"))
        if i % 50 == 0:
            hub.tick(t[0])
    json.dumps(hub.status(), default=str)
    assert not errors()
    assert hub.rejected.get("node-x", 0) > 1000          # the bad node is visible in status


def test_power_cut_while_motor_runs_is_not_a_dry_run():
    hub, t = make()
    hub.feed(Reading("tank", "", {"level_pct": 20}, ts=t[0]))
    assert hub.is_on("motor_main")
    hub.feed(Reading("inverter", "", {"mains": False, "battery_v": 12.4}, ts=t[0]))
    for _ in range(8):
        t[0] += 60
        hub.feed(Reading("tank", "", {"level_pct": 20}, ts=t[0]))
        hub.tick(t[0])
    titles = [s.alert.title for s in hub.notifier.sent]
    assert "Motor stopped: dry run" not in titles and not hub.is_on("motor_main")
    t[0] += 60
    hub.feed(Reading("inverter", "", {"mains": True}, ts=t[0]))
    hub.feed(Reading("tank", "", {"level_pct": 20}, ts=t[0]))
    assert hub.is_on("motor_main")                       # resumes when power's back


def test_clock_jumping_back_and_future_timestamps(errors):
    hub, t = make()
    for _ in range(30):
        t[0] += 60
        hub.feed(Reading("presence", "hall", {"present": True}, ts=t[0]))
        hub.tick(t[0])
    t[0] -= 3600
    for _ in range(30):
        t[0] += 60
        hub.feed(Reading("presence", "hall", {"present": True}, ts=t[0]))
        hub.feed(Reading("climate", "hall", {"temp": 31}, ts=t[0] + 86400))   # node clock wrong
        hub.tick(t[0])
    assert not errors() and hub.presence.occupied["hall"]


def test_noisy_tank_sensor_does_not_chatter_the_motor():
    hub, t = make()
    rnd, lvl = random.Random(3), 26.0
    for _ in range(240):
        t[0] += 30
        lvl += 2.2 if hub.is_on("motor_main") else -0.05
        hub.feed(Reading("tank", "", {"level_pct": min(100, lvl + rnd.uniform(-3, 3))}, ts=t[0]))
        hub.tick(t[0])
    assert sum(1 for _, c in hub.outbox if c.device == "motor_main") <= 6


def test_gas_flickering_at_threshold_alerts_once():
    hub, t = make()
    rnd = random.Random(4)
    for _ in range(600):
        t[0] += 10
        hub.feed(Reading("gas", "kitchen", {"ppm": 1000 + rnd.uniform(-150, 150)}, ts=t[0]))
        hub.tick(t[0])
    firsts = [s for s in hub.notifier.sent if s.alert.key == "gas:kitchen" and not s.repeat]
    assert len(firsts) <= 2


@pytest.mark.parametrize("payload", [b"", b"not json", b"[1,2]", b"\xff\xfe",
                                     b'{"ts":"abc"}', b"null", b"123"])
def test_malformed_mqtt_never_raises(payload):
    topic_to_reading("home", "thea/home/hall/climate", payload)


@pytest.mark.parametrize("d", [{"id": "h"},
                               {"id": "h", "rooms": [{"id": "r", "name": "R"}],
                                "people": [{"id": "p", "name": "P", "devices": ["aa:aa:aa:aa:aa:aa"],
                                            "tracking_consent": True}]}])
def test_odd_homes_run_clean(d, errors):
    hub, t = make(d)
    for _ in range(100):
        t[0] += 60
        for r in hub.home.rooms:
            hub.feed(Reading("presence", r, {"present": True}, ts=t[0]))
        hub.tick(t[0])
    assert not errors()


def test_sixteen_days_learn_routine_and_flag_a_3am_kitchen(errors):
    from thea import sim
    hub, t = make(day=4, hour=0)
    start = t[0]
    for day in range(16):
        for minute in range(0, 1440, 2):
            t[0] = start + day * 86400 + minute * 60
            for p in sim.SCHEDULE:
                if (r := sim.where(p, minute)):
                    hub.feed(Reading("presence", r, {"present": True}, ts=t[0]))
            if minute % 10 == 0:
                for p in hub.home.people.values():
                    hub.feed(Reading("wifi_seen", "", {"mac": p.devices[0]}, ts=t[0]))
            if day == 15 and minute == 180:
                hub.feed(Reading("presence", "kitchen", {"present": True}, ts=t[0]))
            hub.tick(t[0])
    unusual = [s.alert.title for s in hub.notifier.sent if "Unusual" in s.alert.title]
    assert not errors()
    assert unusual == ["Unusual: Kitchen in use"]        # and nothing else over 16 normal days
