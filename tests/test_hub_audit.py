"""Hub audit: each test recreates a way the hub used to go wrong."""

import json
import threading
import time

from thea.api import Tokens
from thea.hub import Hub
from thea.model import Alert, Home, Reading
from thea.notify import Notifier
from thea.store import Store

from test_situations import ROOT, make


def feed_gas(hub, t, n=6):
    for _ in range(n):
        hub.feed(Reading("gas", "kitchen", {"ppm": 3000}, ts=t[0]))
        t[0] += 5
        hub.tick(t[0])


def test_automation_switches_nothing_during_a_gas_leak():
    hub, t = make()
    feed_gas(hub, t)
    assert hub.gas_leak()
    before = len(hub.outbox)
    hub.feed(Reading("tank", "", {"level_pct": 10}, ts=t[0]))          # would start the motor
    hub.feed(Reading("presence", "hall", {"present": True}, ts=t[0]))   # would switch lights / AC
    hub.feed(Reading("climate", "hall", {"temp": 34}, ts=t[0]))
    for _ in range(20):
        t[0] += 30
        hub.feed(Reading("gas", "kitchen", {"ppm": 3000}, ts=t[0]))
        hub.tick(t[0])
    assert len(hub.outbox) == before


def test_motor_off_held_by_gas_is_retried_after():
    hub, t = make()
    hub.feed(Reading("tank", "", {"level_pct": 20}, ts=t[0]))
    assert hub.is_on("motor_main")
    feed_gas(hub, t)
    hub.feed(Reading("leak", "kitchen", {"wet": True, "id": "leak_sink"}, ts=t[0]))
    assert hub.is_on("motor_main")                       # held: no switching near gas
    for _ in range(40):                                  # gas clears
        t[0] += 10
        hub.feed(Reading("gas", "kitchen", {"ppm": 50}, ts=t[0]))
        hub.tick(t[0])
    assert not hub.gas_leak()
    assert not hub.is_on("motor_main")                   # the off went out once it was safe


def test_one_off_alerts_alert_again_later():
    hub, t = make()
    hub.feed(Reading("contact", "hall", {"id": "win_hall", "open": True}, ts=t[0]))
    hub.feed(Reading("weather", "", {"rain": True}, ts=t[0]))
    hub.feed(Reading("weather", "", {"rain": False}, ts=t[0]))
    t[0] += 8 * 3600
    hub.tick(t[0])
    hub.feed(Reading("weather", "", {"rain": True}, ts=t[0]))
    rain = [s for s in hub.notifier.sent if s.alert.key == "rain:windows"]
    assert len(rain) == 2


def test_escalating_alerts_do_not_expire():
    hub, t = make()
    feed_gas(hub, t)
    t[0] += 8 * 3600
    hub.feed(Reading("gas", "kitchen", {"ppm": 3000}, ts=t[0]))
    hub.tick(t[0])
    assert "gas:kitchen" in hub.notifier.active


def test_dead_gas_sensor_is_reported_after_a_hub_restart(tmp_path):
    db = tmp_path / "thea.db"
    hub, t = make()
    hub.store = Store(db)
    hub.safety.sensors.clear()
    hub.feed(Reading("gas", "kitchen", {"ppm": 50}, ts=t[0]))
    # hub restarts; the kitchen node died meanwhile and never reports again
    home = Home.from_dict(json.loads((ROOT / "home.example.json").read_text()))
    hub2 = Hub(home, store=Store(db), notifier=Notifier(home, send=lambda *a: None),
               clock=lambda: t[0])
    t[0] += 11 * 60
    hub2.tick(t[0])
    assert "offline:gas:kitchen" in hub2.notifier.active


def test_clock_jump_forward_is_not_a_dry_run_or_everyone_leaving():
    home = Home.from_dict(json.loads((ROOT / "home.example.json").read_text()))
    wall, mono = [1_779_000_000.0], [1000.0]
    hub = Hub(home, notifier=Notifier(home, send=lambda *a: None), clock=lambda: wall[0],
              monotonic=lambda: mono[0])
    hub.feed(Reading("wifi_seen", "", {"mac": "aa:bb:cc:00:00:01"}, ts=wall[0]))
    hub.feed(Reading("tank", "", {"level_pct": 20}, ts=wall[0]))
    hub.tick(wall[0])
    wall[0] += 5
    mono[0] += 5
    hub.tick(wall[0])
    wall[0] += 3 * 3600                                  # NTP finally syncs: +3 h in a blink
    mono[0] += 5
    hub.feed(Reading("tank", "", {"level_pct": 21}, ts=wall[0]))
    hub.tick(wall[0])
    assert hub.is_on("motor_main")
    assert not [s for s in hub.notifier.sent if s.alert.key in ("dry_run", "motor_long")]
    assert hub.presence.is_home("sushen") is True


def test_unset_clock_alerts():
    home = Home.from_dict(json.loads((ROOT / "home.example.json").read_text()))
    hub = Hub(home, notifier=Notifier(home, send=lambda *a: None), clock=lambda: 86400.0 * 30)
    hub.tick()
    assert "clock_unset" in hub.notifier.active


def test_partial_safety_settings_keep_the_rest():
    d = json.loads((ROOT / "home.example.json").read_text())
    d["safety"] = {"gas": {"warn": 800}}
    hub, t = make(d)
    assert hub.home.safety["gas"] == {"warn": 800, "confirm_s": 20, "clear_s": 120,
                                      "level": "urgent"}
    feed_gas(hub, t)                                     # used to raise KeyError
    assert hub.gas_leak()


def test_a_bath_just_after_midnight_heats_the_night_before():
    d = json.loads((ROOT / "home.example.json").read_text())
    d["baths"] = [{"person": "sushen", "time": "00:10", "days": "daily"}]
    hub, t = make(d, day=18, hour=23)
    t[0] += 50 * 60                                      # 23:50, 20 min ahead of the bath
    hub.tick(t[0])
    assert hub.is_on("geyser")


def test_revoked_token_stops_working_on_the_running_hub(tmp_path):
    running = Tokens(tmp_path / "tokens.json")           # the hub's copy
    cli = Tokens(tmp_path / "tokens.json")               # `thea token` in another process
    tok = cli.issue("sushen")
    assert running.person(tok) == "sushen"               # new token seen without a restart
    time.sleep(0.01)
    assert cli.revoke("sushen") == 1
    assert running.person(tok) is None
    assert (tmp_path / "tokens.json").stat().st_mode & 0o077 == 0


def test_forget_me_does_not_hit_similar_names():
    s = Store()
    s.put("pref:a_b:day", 24)
    s.put("pref:axb:day", 25)
    s.forget_person("a_b")
    assert s.get("pref:a_b:day") is None and s.get("pref:axb:day") == 25


def test_ntfy_sends_json_so_any_title_works(monkeypatch):
    home = Home.from_dict(json.loads((ROOT / "home.example.json").read_text()))
    n = Notifier(home, ntfy_url="http://127.0.0.1:8080", send=lambda *a: None)
    seen = []

    class R:
        def close(self):
            pass

    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=0: seen.append(req) or R())
    n._deliver("ntfy:thea-sushen", Alert(key="k", title="Hall at 31°C · ₹ bill", message="m",
                                         level="warn"), 0)
    body = json.loads(seen[0].data)
    assert body["topic"] == "thea-sushen" and body["title"] == "Hall at 31°C · ₹ bill"
    assert body["priority"] == 4


def test_a_dead_ntfy_server_is_retried_and_never_blocks_the_hub():
    home = Home.from_dict(json.loads((ROOT / "home.example.json").read_text()))
    n = Notifier(home)                                   # real (threaded) delivery
    calls, done = [], threading.Event()

    def flaky(channel, a, repeat):
        calls.append(channel)
        if len(calls) == 1:
            time.sleep(0.2)
            raise OSError("ntfy down")
        done.set()

    n._send = flaky
    t0 = time.monotonic()
    n.alert(Alert(key="x", title="t", message="m", to=["sushen"]), 0)
    assert time.monotonic() - t0 < 0.1                   # the hub's thread didn't wait
    assert done.wait(10)                                 # and it got through on a retry


def test_api_ignores_a_non_object_body(tmp_path):
    import urllib.error
    import urllib.request
    from thea.api import serve
    hub, t = make()
    tokens = Tokens(tmp_path / "tokens.json")
    tok = tokens.issue("sushen")
    srv = serve(hub, tokens, host="127.0.0.1", port=0)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/api/control",
                                     data=b"[1,2]", method="POST",
                                     headers={"Authorization": f"Bearer {tok}"})
        try:
            urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as e:
            assert e.code == 409                         # a clear refusal, not a dropped socket
    finally:
        srv.shutdown()
