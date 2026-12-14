"""THEA hub: each capability, driven by fake readings on a fake clock."""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from thea.hub import Hub
from thea.model import Home, Reading
from thea.notify import Notifier

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Asia/Kolkata")


def T(h, m=0, day=18):
    return datetime(2026, 5, day, h, m, tzinfo=TZ).timestamp()


class H:
    """A hub on a hand-cranked clock, with quiet notifications."""

    def __init__(self, at=None, **overrides):
        d = json.loads((ROOT / "home.example.json").read_text())
        for k, v in overrides.items():
            d[k] = {**d.get(k, {}), **v} if isinstance(v, dict) else v
        self.home = Home.from_dict(d)
        self.t = at or T(12)
        s = self.home.safety
        self.hub = Hub(self.home, notifier=Notifier(self.home, escalate_every_s=s["escalate_every_s"],
                                                    escalate_max=s["escalate_max"],
                                                    send=lambda *a: None),
                       clock=lambda: self.t)

    def feed(self, kind, room="", **value):
        self.hub.feed(Reading(kind, room, value, ts=self.t))

    def run(self, minutes, every=60, each=None):
        end = self.t + minutes * 60
        while self.t < end:
            self.t += every
            if each:
                each(self)
            self.hub.tick(self.t)

    def alerts(self):
        return [s.alert.title for s in self.hub.notifier.sent]

    def cmd(self, device):
        return self.hub.devices.get(device)

    def all_home(self):
        for p in self.home.people.values():
            self.feed("wifi_seen", mac=p.devices[0])


# ----------------------------------------------------------------- presence
def test_radar_hold_and_empty():
    h = H()
    h.feed("presence", "hall", present=True, targets=2)
    assert h.hub.presence.occupied["hall"]
    h.run(0.5)
    assert h.hub.presence.occupied["hall"]                 # still sitting still: held
    h.run(2)
    assert not h.hub.presence.occupied["hall"]


def test_wifi_away_only_after_long_silence():
    h = H()
    h.all_home()
    h.run(10, each=lambda x: [x.feed("wifi_seen", mac=m) for m in ("aa:bb:cc:00:00:02",
                                                                  "aa:bb:cc:00:00:03")])
    assert h.hub.presence.is_home("sushen")                 # phone napping, not gone
    h.run(10, each=lambda x: [x.feed("wifi_seen", mac=m) for m in ("aa:bb:cc:00:00:02",
                                                                  "aa:bb:cc:00:00:03")])
    assert h.hub.presence.is_home("sushen") is False
    assert h.hub.presence.is_home("amma")


def test_door_and_empty_home_means_away_sooner():
    h = H()
    h.all_home()
    h.feed("presence", "hall", present=True)
    h.run(1)
    h.feed("contact", id="main_door", open=True)
    h.feed("contact", id="main_door", open=False)
    h.run(4)
    assert h.hub.presence.everyone_away()                  # not 15 minutes, ~4


def test_everyone_away_needs_everyones_consent():
    h = H()
    d = json.loads((ROOT / "home.example.json").read_text())
    d["people"][2]["tracking_consent"] = False
    h.home = Home.from_dict(d)
    h.hub = Hub(h.home, clock=lambda: h.t)
    for p in d["people"][:2]:
        h.feed("wifi_seen", mac=p["devices"][0])
    h.run(20)
    assert h.hub.presence.is_home("nanna") is None         # not tracked at all
    assert not h.hub.presence.everyone_away()              # can't know Nanna's out


def test_who_in_from_tag_or_obvious():
    h = H()
    h.feed("wifi_seen", mac="aa:bb:cc:00:00:01")
    h.feed("presence", "bed_sushen", present=True)
    assert h.hub.presence.who_in("bed_sushen", h.t) == ["sushen"]   # only one person home
    h.all_home()
    h.feed("presence", "hall", present=True)
    assert h.hub.presence.who_in("hall", h.t) == []                 # don't guess
    h.feed("ble", "hall", addr="aa:bb:cc:10:00:02", rssi=-60)
    assert h.hub.presence.who_in("hall", h.t) == ["amma"]


# ----------------------------------------------------------------- climate
def test_learns_and_uses_preference():
    h = H(at=T(20))
    h.feed("wifi_seen", mac="aa:bb:cc:00:00:01")
    h.feed("presence", "bed_sushen", present=True)
    h.feed("setpoint", "bed_sushen", temp=23)
    assert h.hub.climate.pref("sushen", 20) == 23
    assert h.hub.climate.target("bed_sushen", h.t) == 23
    assert h.hub.climate.pref("sushen", 2) == 23          # unseen slot: falls back


def test_only_occupied_rooms_cool_and_empty_rooms_switch_off():
    h = H()
    def sense(x):
        x.feed("presence", "hall", present=True)
        for r in ("hall", "bed_sushen"):
            x.feed("climate", r, temp=31)
    h.run(3, each=sense)
    assert h.cmd("ac_hall")["power"] == "on"
    assert (h.cmd("ac_sushen") or {}).get("power") != "on"   # nobody there, never cooled
    h.run(15, each=lambda x: x.feed("climate", "hall", temp=31))
    assert h.cmd("ac_hall")["action"] == "off"            # hall empty 10+ min


def test_power_budget_and_stagger():
    h = H()
    def sense(x):
        for r in ("hall", "bed_sushen", "bed_parents"):
            x.feed("presence", r, present=True, targets=2 if r == "bed_parents" else 1)
            x.feed("climate", r, temp=31)
    h.run(1, each=sense)
    started = [d for d in ("ac_hall", "ac_sushen", "ac_parents")
               if (h.cmd(d) or {}).get("power") == "on"]
    assert len(started) == 1                              # one compressor start at a time
    h.run(6, each=sense)
    modes = h.hub.climate.mode
    on_kw = sum(h.home.rooms[r].ac["kw"] * (0.6 if m == "eco" else 1)
                for r, m in modes.items() if m in ("full", "eco"))
    assert on_kw <= h.home.climate["max_ac_kw"] + 1e-6
    assert modes["bed_parents"] == "full"                 # most people: served first
    assert "waiting" in modes.values() or "eco" in modes.values()


def test_window_open_nudges_then_pauses_ac():
    h = H()
    def sense(x):
        x.feed("presence", "bed_sushen", present=True)
        x.feed("climate", "bed_sushen", temp=30)
    h.run(2, each=sense)
    assert h.cmd("ac_sushen")["power"] == "on"
    h.feed("contact", id="win_sushen", open=True)
    h.run(3, each=sense)
    assert any("window open" in a for a in h.alerts())
    h.run(9, each=sense)
    assert h.cmd("ac_sushen")["action"] == "off"
    h.feed("contact", id="win_sushen", open=False)
    h.run(2, each=sense)
    assert h.cmd("ac_sushen")["power"] == "on"


def test_power_cut_turns_acs_off():
    h = H()
    def sense(x):
        x.feed("presence", "hall", present=True)
        x.feed("climate", "hall", temp=31)
    h.run(2, each=sense)
    h.feed("inverter", mains=False, battery_v=12.4, load_w=400, battery_wh=1800)
    h.run(1, each=sense)
    assert h.cmd("ac_hall")["action"] == "off"
    assert "Power cut" in h.alerts()


def test_ac_health_flags_slow_cooling():
    h = H()
    h.hub.store.put("ac_rates:hall", [1.0] * 12 + [0.3, 0.3])
    h.hub.climate.ac_on_since["hall"] = h.t - 1800
    h.hub.climate.session_start_temp["hall"] = 30.0
    h.hub.climate.temp["hall"] = 29.1
    h.hub.climate.mode["hall"] = "full"
    h.hub.climate._off("hall", "ac_hall", h.t, "test")
    assert any("cooling slowly" in a for a in h.alerts())


# ----------------------------------------------------------------- safety
def test_gas_blip_is_ignored_but_a_leak_alerts_everyone_until_acked():
    h = H()
    h.feed("gas", "kitchen", ppm=1500)
    h.t += 5
    h.feed("gas", "kitchen", ppm=80)
    h.run(2, each=lambda x: x.feed("gas", "kitchen", ppm=80))
    assert not h.alerts()                                  # one spike: silence
    before = len(h.hub.outbox)
    for _ in range(4):
        h.t += 10
        h.feed("gas", "kitchen", ppm=1800)
    sent = h.hub.notifier.sent
    assert sent and sent[-1].alert.level == "urgent" and sent[-1].to == ["sushen", "amma", "nanna"]
    h.run(5, each=lambda x: x.feed("gas", "kitchen", ppm=1800))
    assert any(s.repeat for s in sent)                     # reminders
    n = len(sent)
    h.hub.notifier.ack("gas:kitchen")
    h.run(5, each=lambda x: x.feed("gas", "kitchen", ppm=1800))
    assert len(sent) == n                                  # acknowledged: quiet
    assert len(h.hub.outbox) == before                     # nothing switched during gas


def test_silent_sensor_is_an_alert():
    h = H()
    h.feed("gas", "kitchen", ppm=80)
    h.run(12)
    assert any("offline" in a for a in h.alerts())


# ----------------------------------------------------------------- energy
def test_bill_slabs():
    from thea.modules.energy import bill_for
    tariff = {"fixed_per_month": 0, "slabs": [[50, 2.0], [100, 3.0], [None, 5.0]]}
    assert bill_for(40, tariff) == 80
    assert bill_for(120, tariff) == 50 * 2 + 50 * 3 + 20 * 5


def test_energy_integration_and_appliance_match():
    h = H()
    h.feed("power", circuit="main", watts=200)
    h.t += 60
    h.feed("power", circuit="main", watts=1650)           # +1450 W: a 1.5 ton AC
    for _ in range(60):                                   # an hour, a reading a minute
        h.t += 60
        h.feed("power", circuit="main", watts=1650)
    kwh = h.hub.store.get("kwh:main:2026-05")
    assert kwh == pytest.approx((200 + 1650) / 2 / 60 / 1000 + 1.65, rel=1e-3)
    h.t += 3600                                           # sensor gap: not counted
    h.feed("power", circuit="main", watts=1650)
    assert h.hub.store.get("kwh:main:2026-05") == pytest.approx(kwh)
    assert h.hub.energy.steps[-1]["appliance"] == "AC (1.5 ton)"


def test_geyser_left_on_but_not_during_a_scheduled_bath():
    h = H()
    h.run(50, each=lambda x: x.feed("power", circuit="geyser", watts=2000))
    assert "Geyser left on" in h.alerts()
    h2 = H(at=T(7, 9))
    h2.feed("wifi_seen", mac="aa:bb:cc:00:00:01")
    h2.run(65, each=lambda x: x.feed("power", circuit="geyser",
                                     watts=2000 if x.hub.is_on("geyser") else 0))
    assert "Geyser left on" not in h2.alerts()
    assert h2.cmd("geyser")["action"] == "off"            # THEA switched it off itself


def test_power_cut_estimate_and_load_shed():
    h = H()
    h.hub.devices["geyser"] = {"action": "on"}
    h.feed("inverter", mains=False, battery_v=12.7, load_w=500, battery_wh=1500)
    assert h.hub.energy.backup_hours() == pytest.approx(1500 * 0.8 / 500)
    assert h.cmd("geyser")["action"] == "off"
    h.t += 1800
    h.feed("inverter", mains=True, battery_v=12.5)
    assert "All clear" in h.alerts()


# ----------------------------------------------------------------- water
def test_tank_fills_and_stops_full():
    h = H()
    h.feed("tank", level_pct=20)
    assert h.cmd("motor_main")["action"] == "on"
    h.t += 600
    h.feed("tank", level_pct=96)
    assert h.cmd("motor_main")["action"] == "off"


def test_dry_run_stops_motor_and_locks_out():
    h = H()
    h.feed("tank", level_pct=20)
    h.run(6, each=lambda x: x.feed("tank", level_pct=20.5))
    assert h.cmd("motor_main")["action"] == "off"
    assert "Motor stopped: dry run" in h.alerts()
    h.feed("tank", level_pct=19)
    assert h.cmd("motor_main")["action"] == "off"          # locked out for a while


def test_leak_stops_motor():
    h = H()
    h.feed("tank", level_pct=20)
    h.feed("leak", "kitchen", wet=True)
    assert h.cmd("motor_main")["action"] == "off"
    assert any("leak" in a.lower() for a in h.alerts())


# ----------------------------------------------------------------- lights & security
def test_lights_follow_people_and_never_wake_a_bedroom():
    h = H(at=T(20))
    h.all_home()
    h.feed("presence", "hall", present=True)
    h.feed("lux", "hall", lux=5)
    h.run(1, each=lambda x: x.feed("presence", "hall", present=True))
    assert h.cmd("light_hall")["on"] and h.cmd("light_hall")["kelvin"] <= 2700
    h3 = H(at=T(2))
    h3.all_home()
    h3.feed("presence", "bed_sushen", present=True)
    h3.feed("presence", "corridor", present=True)
    h3.run(1, each=lambda x: [x.feed("presence", r, present=True)
                              for r in ("bed_sushen", "corridor")])
    assert h3.cmd("light_sushen") is None
    assert h3.cmd("light_corridor")["level"] == 10         # dim path light


def test_away_mode_and_movement_while_away():
    h = H(at=T(19))
    h.all_home()
    h.run(16)
    assert h.hub.presence.everyone_away()
    assert any(s and s.get("on") for d, s in h.hub.devices.items() if d.startswith("light_"))
    h.feed("presence", "hall", present=True)
    h.run(2, each=lambda x: x.feed("presence", "hall", present=True))
    assert any("moving in Hall" in a for a in h.alerts())


# ----------------------------------------------------------------- platform
def test_api_scopes_to_the_person(tmp_path):
    import urllib.request
    from thea.api import Tokens, serve
    h = H()
    h.all_home()
    tokens = Tokens(tmp_path / "tokens.json")
    tok = tokens.issue("amma")
    srv = serve(h.hub, tokens, host="127.0.0.1", port=0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        req = urllib.request.Request(base + "/api/status",
                                     headers={"Authorization": f"Bearer {tok}"})
        s = json.loads(urllib.request.urlopen(req).read())
        assert s["you"] == "amma" and s["presence"]["people_home"] == 3
        assert "home" not in s["presence"]                 # nobody else's presence by name
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/api/status")
        assert tok not in (tmp_path / "tokens.json").read_text()   # only hashes stored
    finally:
        srv.shutdown()


def test_mcp_lists_and_calls_tools():
    from thea.mcp_server import handle
    class Fake:
        def call(self, m, p, b=None):
            return {"path": p, "body": b}
    init = handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, Fake())
    assert init["result"]["serverInfo"]["name"] == "thea"
    names = [t["name"] for t in handle({"id": 2, "method": "tools/list"}, Fake())["result"]["tools"]]
    assert "home_status" in names and "set_my_comfort" in names
    out = handle({"id": 3, "method": "tools/call",
                  "params": {"name": "set_my_comfort", "arguments": {"room": "hall", "temp": 24}}},
                 Fake())
    assert json.loads(out["result"]["content"][0]["text"])["path"] == "/api/comfort"


def test_mqtt_topics():
    from thea.model import Command
    from thea.mqtt_bridge import command_topic, ha_discovery, topic_to_reading
    r = topic_to_reading("home", "thea/home/bed_sushen/climate", b'{"temp": 27.5, "node": "n1"}')
    assert r.kind == "climate" and r.room == "bed_sushen" and r.value == {"temp": 27.5}
    assert topic_to_reading("home", "thea/other/x/climate", b"{}") is None
    assert command_topic("home", Command("ac_hall", "off"))[0] == "thea/home/cmd/ac_hall"
    assert len(ha_discovery(H().home)) == 10


def test_neighbour_table_parsing():
    from thea.netscan import parse_neighbours
    mac_arp = ("? (192.168.29.1) at 4:5f:a7:aa:b:1 on en0 ifscope [ethernet]\n"
               "? (192.168.29.40) at (incomplete) on en0 ifscope [ethernet]\n"
               "? (224.0.0.251) at 1:0:5e:0:0:fb on en0 ifscope permanent [ethernet]\n")
    linux = "192.168.1.23 dev wlan0 lladdr 3c:22:fb:12:34:56 REACHABLE\n"
    assert parse_neighbours(mac_arp) == {"04:5f:a7:aa:0b:01": "192.168.29.1"}
    assert parse_neighbours(linux) == {"3c:22:fb:12:34:56": "192.168.1.23"}


def test_forget_person():
    h = H(at=T(20))
    h.feed("setpoint", "bed_sushen", temp=23, person="sushen")
    assert h.hub.climate.pref("sushen", 20) == 23
    h.hub.store.forget_person("sushen")
    assert h.hub.climate.pref("sushen", 20) is None


def test_sun_times_hyderabad():
    from datetime import date
    from thea.sun import sun_times
    rise, sset = sun_times(date(2026, 5, 18), 17.39, 78.49)
    assert rise.astimezone(TZ).strftime("%H") == "05"      # ~05:42
    assert sset.astimezone(TZ).strftime("%H") == "18"      # ~18:44


def test_simulated_day_end_to_end():
    from thea.sim import run_day
    out = run_day(verbose=False)
    log = "\n".join(out["log"])
    assert out["ac_kwh"] < out["naive_ac_kwh"]
    assert out["learned_sushen_evening"] == 23
    for expected in ("Gas leak suspected", "dry run", "Power cut", "It's raining",
                     "window open with AC on", "bath at 07:30"):
        assert expected in log, expected
    assert "Geyser left on" not in log
