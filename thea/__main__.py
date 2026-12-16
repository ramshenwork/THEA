"""
python -m thea run    --home home.json [--mqtt localhost] [--ntfy http://hub:8080]
python -m thea sim    a simulated day, no hardware needed
python -m thea scan   list devices on this Wi-Fi network (run only on your own network)
python -m thea token  <person> [--revoke]   issue (or cancel all) API tokens for a person
python -m thea mcp    --hub https://thea.local:8420 [--ca data/tls/ca.pem]   (token in THEA_TOKEN)
python -m thea certs  [--host thea.local]    make the home's own TLS certificates (no internet)
python -m thea node-secret <node> --type room|kitchen|door|energy|water|inverter [--room <room>]
                                             a node's login, permissions and setup code
"""

from __future__ import annotations

import argparse
import logging
import threading
import time
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(prog="thea")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--home", default="home.json")
    run.add_argument("--db", default="data/thea.db")
    run.add_argument("--mqtt", default="localhost")
    run.add_argument("--ntfy", default="")
    run.add_argument("--port", type=int, default=8420)
    run.add_argument("--no-wifi-scan", action="store_true")
    run.add_argument("--tls-dir", default="data/tls", help="certs from `thea certs`")
    sub.add_parser("sim")
    sub.add_parser("scan")
    tok = sub.add_parser("token")
    tok.add_argument("person")
    tok.add_argument("--home", default="home.json")
    tok.add_argument("--revoke", action="store_true", help="cancel all of this person's tokens")
    tok.add_argument("--db", default="data/thea.db", help="tokens live next to the database")
    mcp = sub.add_parser("mcp")
    mcp.add_argument("--hub", required=True)
    mcp.add_argument("--token", default="", help="prefer THEA_TOKEN or --token-file "
                                                  "(arguments show in the process list)")
    mcp.add_argument("--token-file", default="")
    mcp.add_argument("--ca", default="", help="the home CA, to trust the hub's certificate")
    certs = sub.add_parser("certs")
    certs.add_argument("--host", default="thea.local")
    certs.add_argument("--dir", default="data/tls")
    ns = sub.add_parser("node-secret")
    ns.add_argument("node", help="a unique id, e.g. node-bed1")
    ns.add_argument("--type", required=True)
    ns.add_argument("--room", default="")
    ns.add_argument("--home", default="home.json")
    a = ap.parse_args()

    if a.cmd == "sim":
        from .sim import run_day
        run_day()
    elif a.cmd == "scan":
        from .netscan import scan
        for mac, ip in sorted(scan().items(), key=lambda x: tuple(map(int, x[1].split(".")))):
            print(f"{ip:<16} {mac}")
    elif a.cmd == "token":
        from .api import Tokens
        from .model import Home
        tokens = Tokens(Path(a.db).parent / "tokens.json")      # the same file `run` reads
        if a.revoke:
            print(f"revoked {tokens.revoke(a.person)} token(s) of {a.person}")
            return
        if a.person not in Home.load(a.home).people:
            raise SystemExit(f"no person '{a.person}' in {a.home}")
        print(tokens.issue(a.person))
    elif a.cmd == "mcp":
        import os
        from .mcp_server import run as run_mcp
        token = (a.token or os.environ.get("THEA_TOKEN", "")
                 or (Path(a.token_file).read_text().strip() if a.token_file else ""))
        if not token:
            raise SystemExit("give the token in THEA_TOKEN, --token-file or --token")
        run_mcp(a.hub, token, a.ca)
    elif a.cmd == "certs":
        from .security import make_certs
        for f in make_certs(Path(a.dir), a.host):
            print("wrote", f)
    elif a.cmd == "node-secret":
        from .model import Home
        from .security import NODE_TYPES, node_secret
        home = Home.load(a.home)
        if NODE_TYPES.get(a.type, {}).get("room") and a.room not in home.rooms:
            raise SystemExit(f"no room '{a.room}' in {a.home}")
        try:
            print(node_secret(a.node, a.type, home.id, a.room))
        except ValueError as exc:
            raise SystemExit(str(exc))
    else:
        _run(a)


def _run(a) -> None:
    from .api import Tokens, serve
    from .hub import Hub
    from .model import Home, Reading
    from .notify import Notifier
    from .store import Store

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    home = Home.load(a.home)
    s = home.safety
    hub = Hub(home, Store(a.db), Notifier(home, a.ntfy, s["escalate_every_s"], s["escalate_max"],
                                          allow_internet=home.privacy["internet"]))
    tls = Path(a.tls_dir)
    has_tls = (tls / "hub.pem").exists() and (tls / "hub.key").exists()
    if not has_tls:
        logging.warning("no TLS certificates in %s: run `python -m thea certs` (traffic on the "
                        "home network is unencrypted until then)", tls)
    lock = threading.Lock()
    bridge = None
    try:
        from .mqtt_bridge import MQTTBridge
        import os
        bridge = MQTTBridge(hub, a.mqtt, port=8883 if has_tls else 1883,
                            username=os.environ.get("THEA_MQTT_USER", "hub"),
                            password=os.environ.get("THEA_MQTT_PASS", ""),
                            ca=str(tls / "ca.pem") if has_tls else "", lock=lock)
        bridge.loop_start()
    except ImportError:
        logging.warning("paho-mqtt not installed: no room nodes (pip install paho-mqtt)")
    serve(hub, Tokens(Path(a.db).parent / "tokens.json"), port=a.port, lock=lock,
          certfile=str(tls / "hub.pem") if has_tls else "",
          keyfile=str(tls / "hub.key") if has_tls else "")
    weather = home.privacy["weather"] == "open-meteo" and home.privacy["internet"]
    if home.privacy["weather"] == "open-meteo" and not weather:
        logging.warning("weather is set to open-meteo but privacy.internet is off: not fetching")
    logging.info("THEA hub running for %s; status page on port %d", home.name, a.port)
    last_scan = last_weather = 0.0
    while True:
        try:
            last_scan, last_weather = _cycle(a, home, hub, bridge, lock, weather,
                                             last_scan, last_weather)
        except Exception:                 # one bad cycle must never stop the home's brain
            logging.exception("hub cycle failed; carrying on")
        time.sleep(5)


def _cycle(a, home, hub, bridge, lock, weather, last_scan, last_weather):
    from .model import Reading
    now = time.time()
    if not a.no_wifi_scan and now - last_scan >= 60:
        last_scan = now
        try:
            from .netscan import norm_mac, scan
            known = {norm_mac(m) for p in home.people.values() if p.tracking_consent
                     for m in p.devices}
            for mac in scan():
                if mac not in known:
                    continue          # guests' and neighbours' devices are never recorded
                with lock:
                    hub.feed(Reading("wifi_seen", value={"mac": mac}))
        except Exception as exc:
            logging.warning("wifi scan failed: %s", exc)
    if weather and now - last_weather >= 900:
        last_weather = now
        try:
            from .weather import fetch
            r = fetch(home.lat, home.lon)
            with lock:
                hub.feed(r)
        except Exception as exc:
            logging.warning("weather unavailable: %s", exc)
    with lock:
        hub.tick(now)
        if bridge:
            bridge.publish_status()
    return last_scan, last_weather


if __name__ == "__main__":
    main()
