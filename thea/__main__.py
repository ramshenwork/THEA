"""
python -m thea run    --home home.json [--mqtt localhost] [--ntfy http://hub:8080]
python -m thea sim    a simulated day, no hardware needed
python -m thea scan   list devices on this Wi-Fi network (run only on your own network)
python -m thea token  <person>   issue an API token for a household member
python -m thea mcp    --hub http://thea.local:8420 --token <token>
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
    sub.add_parser("sim")
    sub.add_parser("scan")
    tok = sub.add_parser("token")
    tok.add_argument("person")
    tok.add_argument("--home", default="home.json")
    mcp = sub.add_parser("mcp")
    mcp.add_argument("--hub", required=True)
    mcp.add_argument("--token", required=True)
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
        if a.person not in Home.load(a.home).people:
            raise SystemExit(f"no person '{a.person}' in {a.home}")
        print(Tokens("data/tokens.json").issue(a.person))
    elif a.cmd == "mcp":
        from .mcp_server import run as run_mcp
        run_mcp(a.hub, a.token)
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
    hub = Hub(home, Store(a.db), Notifier(home, a.ntfy, s["escalate_every_s"], s["escalate_max"]))
    lock = threading.Lock()
    bridge = None
    try:
        from .mqtt_bridge import MQTTBridge
        bridge = MQTTBridge(hub, a.mqtt)
        bridge.loop_start()
    except ImportError:
        logging.warning("paho-mqtt not installed: no room nodes (pip install paho-mqtt)")
    serve(hub, Tokens(Path(a.db).parent / "tokens.json"), port=a.port, lock=lock)
    logging.info("THEA hub running for %s; status page on port %d", home.name, a.port)
    last_scan = last_weather = 0.0
    while True:
        now = time.time()
        if not a.no_wifi_scan and now - last_scan >= 60:
            last_scan = now
            try:
                from .netscan import scan
                for mac in scan():
                    with lock:
                        hub.feed(Reading("wifi_seen", value={"mac": mac}))
            except Exception as exc:
                logging.warning("wifi scan failed: %s", exc)
        if now - last_weather >= 900:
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
        time.sleep(5)


if __name__ == "__main__":
    main()
