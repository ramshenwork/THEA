"""
MQTT: how room nodes and the hub talk.

  node -> hub   thea/<home>/<room>/<kind>     JSON reading, e.g.
                thea/home/bedroom1/climate   {"temp": 27.4, "humidity": 61}
  hub -> device thea/<home>/cmd/<device>      {"action": "set", "power": "on", ...}
  hub -> anyone thea/<home>/status            retained JSON of hub.status()

Also publishes Home Assistant MQTT discovery for room sensors, so a household
already on Home Assistant sees THEA's sensors there.

Needs `paho-mqtt` (pip install paho-mqtt) and a broker such as Mosquitto on
the hub. The rest of THEA runs without either.
"""

from __future__ import annotations

import json
import logging

from .model import Command, Reading

logger = logging.getLogger(__name__)


def topic_to_reading(home_id: str, topic: str, payload: bytes) -> Reading | None:
    parts = topic.split("/")
    if len(parts) != 4 or parts[0] != "thea" or parts[1] != home_id or parts[2] in ("cmd", "config"):
        return None
    try:
        value = json.loads(payload or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        if parts[3] != "status":
            return None
        value = {}
    if not isinstance(value, dict):
        value = {"value": value}
    if parts[3] == "status" and isinstance(payload, (bytes, bytearray)) \
            and payload.strip() in (b"online", b"offline"):
        value = {"value": payload.strip().decode()}
    try:
        ts = float(value.pop("ts", 0) or 0)
    except (TypeError, ValueError):
        ts = 0.0
    node = str(value.pop("node", ""))
    room = "" if parts[2] == "_" else parts[2]
    return Reading(kind=parts[3], room=room, value=value, ts=ts, node=node)


def command_topic(home_id: str, cmd: Command) -> tuple[str, str]:
    return f"thea/{home_id}/cmd/{cmd.device}", json.dumps({"action": cmd.action, **cmd.params})


def tag_allowlist(home) -> list[str]:
    """Bluetooth tags nodes may report. Everything else they hear (neighbours'
    phones, earbuds) is dropped on the node and never leaves it."""
    return sorted(t.lower() for p in home.people.values() if p.tracking_consent for t in p.tags)


def ha_discovery(home) -> list[tuple[str, str]]:
    """Home Assistant discovery configs for each room's temperature and presence."""
    out = []
    for rid, room in home.rooms.items():
        base = f"thea/{home.id}/{rid}"
        out.append((f"homeassistant/sensor/thea_{rid}_temp/config", json.dumps({
            "name": f"{room.name} temperature", "unique_id": f"thea_{rid}_temp",
            "state_topic": f"{base}/climate", "value_template": "{{ value_json.temp }}",
            "unit_of_measurement": "°C", "device_class": "temperature"})))
        out.append((f"homeassistant/binary_sensor/thea_{rid}_presence/config", json.dumps({
            "name": f"{room.name} presence", "unique_id": f"thea_{rid}_presence",
            "state_topic": f"{base}/presence",
            "value_template": "{{ 'ON' if value_json.present else 'OFF' }}",
            "device_class": "occupancy"})))
    return out


class MQTTBridge:
    def __init__(self, hub, host: str = "localhost", port: int = 1883,
                 username: str = "", password: str = "", ca: str = "", lock=None):
        import paho.mqtt.client as mqtt   # optional dependency
        import threading
        self.hub = hub
        # Messages arrive on paho's thread; the hub is also driven by the main loop and
        # the API. One lock, or a reading lands mid-tick and corrupts state.
        self.lock = lock or threading.Lock()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"thea-hub-{hub.home.id}")
        if username:
            self.client.username_pw_set(username, password)
        if ca:
            self.client.tls_set(ca_certs=ca)          # broker cert must chain to the home CA
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        # The broker may start after the hub (boot order) or restart: keep retrying
        # in the background instead of crashing, and resubscribe on every connect.
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.connect_async(host, port, keepalive=30)
        hub._publish = self.publish

    def _on_connect(self, client, userdata, flags, reason, props=None):
        client.subscribe(f"thea/{self.hub.home.id}/+/+")     # readings, and nodes' status
        client.publish(f"thea/{self.hub.home.id}/config/tags",
                       json.dumps(tag_allowlist(self.hub.home)), retain=True, qos=1)
        if self.hub.home.privacy.get("home_assistant", True):
            for topic, payload in ha_discovery(self.hub.home):
                client.publish(topic, payload, retain=True)
        logger.info("mqtt connected")

    def _on_message(self, client, userdata, msg):
        r = topic_to_reading(self.hub.home.id, msg.topic, msg.payload)
        if r:
            try:
                with self.lock:
                    self.hub.feed(r)
            except Exception:
                logger.exception("reading on %s failed", msg.topic)

    def publish(self, cmd: Command) -> None:
        topic, payload = command_topic(self.hub.home.id, cmd)
        self.client.publish(topic, payload, qos=1)

    def publish_status(self) -> None:
        self.client.publish(f"thea/{self.hub.home.id}/status",
                            json.dumps(self.hub.status(), default=str), retain=True)

    def loop_start(self) -> None:
        self.client.loop_start()
