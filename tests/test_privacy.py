"""Local-only and data protection."""

import json
import shutil
import ssl
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from thea.hub import Hub
from thea.model import Alert, Home, Reading
from thea.notify import Notifier, is_local_url

ROOT = Path(__file__).resolve().parent.parent
HOME = json.loads((ROOT / "home.example.json").read_text())


def test_offline_by_default():
    home = Home.from_dict(HOME)
    assert home.privacy == {"internet": False, "weather": "off", "retention_days": 90}


@pytest.mark.parametrize("url,local", [
    ("http://192.168.29.10:8080", True), ("http://10.0.0.2", True), ("http://localhost:80", True),
    ("http://thea.local:8080", True), ("http://100.101.1.2", True),     # VPN range
    ("https://8.8.8.8/hook", False), ("https://1.1.1.1", False)])
def test_local_url_check(url, local):
    assert is_local_url(url) is local


def test_alerts_never_go_to_the_internet_when_offline():
    home = Home.from_dict({**HOME, "people": [{"id": "p", "name": "P",
                                               "notify": ["webhook:https://8.8.8.8/hook"]}]})
    calls = []
    n = Notifier(home, allow_internet=False)
    n._send_http = calls.append
    import thea.notify as mod
    real = mod.urllib.request.urlopen
    mod.urllib.request.urlopen = lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError)
    try:
        n.alert(Alert(key="k", title="t", message="m"), 0)
    finally:
        mod.urllib.request.urlopen = real
    assert calls == []


def test_old_events_are_deleted():
    home = Home.from_dict({**HOME, "privacy": {"retention_days": 1}})
    t = [datetime(2026, 5, 18, 12, tzinfo=ZoneInfo("Asia/Kolkata")).timestamp()]
    hub = Hub(home, notifier=Notifier(home, send=lambda *a: None), clock=lambda: t[0])
    hub.store.log(t[0] - 3 * 86400, "room_occupied", room="hall")
    hub.store.log(t[0] - 3600, "room_occupied", room="hall")
    hub.tick(t[0])
    old = [e for e in hub.store.events() if e["ts"] < t[0] - 86400]
    recent = [e for e in hub.store.events() if e["ts"] == t[0] - 3600]
    assert old == [] and len(recent) == 1


def test_only_consenting_peoples_tags_are_reported():
    from thea.mqtt_bridge import tag_allowlist
    d = json.loads(json.dumps(HOME))
    d["people"][1]["tracking_consent"] = False
    assert tag_allowlist(Home.from_dict(d)) == ["aa:bb:cc:10:00:01"]


def test_node_going_offline_shows_up():
    from thea.mqtt_bridge import topic_to_reading
    home = Home.from_dict(HOME)
    hub = Hub(home, notifier=Notifier(home, send=lambda *a: None))
    hub.feed(topic_to_reading("home", "thea/home/hall/status", b"offline"))
    assert hub.status()["nodes"] == {"hall": "offline"}


def test_strangers_wifi_devices_are_not_recorded():
    home = Home.from_dict(HOME)
    hub = Hub(home, notifier=Notifier(home, send=lambda *a: None))
    hub.feed(Reading("wifi_seen", value={"mac": "de:ad:be:ef:00:01"}))
    assert hub.presence.wifi_seen == {} and not hub.store.events()


def test_node_secrets_are_unique():
    from thea.security import node_secret
    a, b = node_secret("node-hall", "room", "home", "hall"), node_secret("node-hall", "room", "home", "hall")
    assert a != b and "mosquitto_passwd" in a and "CHANGE_ME" not in a


def test_each_node_may_only_send_its_own_kind():
    from thea.security import node_acl
    kitchen = node_acl("home", "node-kitchen", "kitchen", "kitchen").splitlines()
    assert "topic write thea/home/kitchen/gas" in kitchen
    assert not any("presence" in l or "cmd" in l and "write" in l for l in kitchen)
    water = node_acl("home", "node-water", "water")
    assert "topic write thea/home/_/tank" in water and "power" not in water
    with pytest.raises(ValueError):
        from thea.security import node_secret
        node_secret("node-x", "room", "home")              # room node without a room


def test_hub_does_not_read_its_own_config_topic_as_a_reading():
    from thea.mqtt_bridge import topic_to_reading
    assert topic_to_reading("home", "thea/home/config/tags", b'["aa"]') is None


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")
def test_status_page_over_tls_trusts_only_the_home_ca(tmp_path):
    from thea.api import Tokens, serve
    from thea.security import make_certs
    make_certs(tmp_path / "tls", host="localhost")
    home = Home.from_dict(HOME)
    hub = Hub(home, notifier=Notifier(home, send=lambda *a: None))
    tokens = Tokens(tmp_path / "tokens.json")
    tok = tokens.issue("sushen")
    srv = serve(hub, tokens, host="127.0.0.1", port=0,
                certfile=str(tmp_path / "tls/hub.pem"), keyfile=str(tmp_path / "tls/hub.key"))
    url = f"https://localhost:{srv.server_address[1]}/api/status"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
    try:
        ctx = ssl.create_default_context(cafile=str(tmp_path / "tls/ca.pem"))
        assert json.loads(urllib.request.urlopen(req, context=ctx).read())["you"] == "sushen"
        with pytest.raises(urllib.error.URLError):                 # not the home CA: refused
            urllib.request.urlopen(req, context=ssl.create_default_context())
        assert oct((tmp_path / "tls/hub.key").stat().st_mode)[-3:] == "600"
    finally:
        srv.shutdown()
