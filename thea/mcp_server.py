"""
THEA as an MCP server (stdio), so a household member's own AI assistant can
ask about the home. It talks to the hub's local API with that person's token,
so it sees exactly what that person may see, nothing more.

  python -m thea mcp --hub http://thea.local:8420 --token <token>

Tools: home_status, active_alerts, acknowledge_alert, set_my_comfort,
       list_devices, control_device.

control_device really switches things: the hub turns the call into an MQTT command
and the node drives the contactor or the AC's infrared. The hub applies the same
safety rules as its own automation and answers with what it did or why it refused.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

PROTOCOL = "2024-11-05"
TOOLS = [
    {"name": "home_status",
     "description": "Rooms (occupied, temperature, AC), people home (count), energy bill, "
                    "water tank, and active alerts.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "active_alerts", "description": "Alerts that are still active.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "acknowledge_alert", "description": "Stop reminders for an alert.",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}},
                     "required": ["key"]}},
    {"name": "set_my_comfort",
     "description": "Tell THEA the temperature this person likes in a room (16-32 °C).",
     "inputSchema": {"type": "object", "properties": {"room": {"type": "string"},
                                                      "temp": {"type": "number"}},
                     "required": ["room", "temp"]}},
    {"name": "list_devices",
     "description": "Appliances this person may switch (ACs, lights, water motor, geyser), "
                    "with what THEA last asked for and what the node last reported.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "control_device",
     "description": "Switch one appliance for real. AC: action 'set' with setpoint 16-30, or "
                    "'off'. Light: 'set' with level 1-100, or 'off'. Water motor: 'on' or "
                    "'off'. Geyser: 'on' with minutes 5-60, or 'off'. THEA refuses anything "
                    "unsafe (gas leak, water leak, power cut, full tank, someone else's "
                    "bedroom) and says why.",
     "inputSchema": {"type": "object",
                     "properties": {"device": {"type": "string"},
                                    "action": {"type": "string",
                                               "enum": ["set", "on", "off"]},
                                    "setpoint": {"type": "number"},
                                    "level": {"type": "number"},
                                    "minutes": {"type": "number"}},
                     "required": ["device", "action"]}},
]


class HubClient:
    def __init__(self, base: str, token: str, ca: str = ""):
        import ssl
        self.base, self.token = base.rstrip("/"), token
        self.ctx = ssl.create_default_context(cafile=ca) if ca else None

    def call(self, method: str, path: str, body: dict | None = None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10, context=self.ctx) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:      # a refusal still carries THEA's reason
            if e.code == 409:
                return json.loads(e.read())
            raise


def handle(msg: dict, hub: HubClient) -> dict | None:
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        return None                                     # notification
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "thea", "version": "0.1.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = msg.get("params", {}).get("name")
        args = msg.get("params", {}).get("arguments") or {}
        try:
            if name == "home_status":
                out = hub.call("GET", "/api/status")
            elif name == "active_alerts":
                out = hub.call("GET", "/api/alerts")
            elif name == "acknowledge_alert":
                out = hub.call("POST", "/api/ack", {"key": args.get("key", "")})
            elif name == "set_my_comfort":
                out = hub.call("POST", "/api/comfort", {"room": args.get("room"),
                                                        "temp": args.get("temp")})
            elif name == "list_devices":
                out = hub.call("GET", "/api/devices")
            elif name == "control_device":
                body = {k: args[k] for k in ("device", "action", "setpoint", "level", "minutes")
                        if k in args}
                out = hub.call("POST", "/api/control", body)
            else:
                return {"jsonrpc": "2.0", "id": mid,
                        "error": {"code": -32602, "message": f"unknown tool {name}"}}
            refused = isinstance(out, dict) and out.get("ok") is False
            result = {"content": [{"type": "text", "text": json.dumps(out, default=str)}],
                      "isError": refused}
        except Exception as exc:
            result = {"content": [{"type": "text", "text": f"THEA hub error: {exc}"}],
                      "isError": True}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def run(hub_url: str, token: str, ca: str = "") -> None:
    hub = HubClient(hub_url, token, ca)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle(msg, hub)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
