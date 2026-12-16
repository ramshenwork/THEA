"""
THEA as an MCP server (stdio), so a household member's own AI assistant can
ask about the home. It talks to the hub's local API with that person's token,
so it sees exactly what that person may see, nothing more.

  THEA_TOKEN=<token> python -m thea mcp --hub https://thea.local:8420 --ca data/tls/ca.pem

The token comes from THEA_TOKEN or --token-file, so it doesn't show up in the
process list the way a --token argument would.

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
import urllib.parse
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):     # never carry the token to another address
        return None


class HubClient:
    def __init__(self, base: str, token: str, ca: str = ""):
        import ssl
        self.base, self.token = base.rstrip("/"), token
        self.ctx = ssl.create_default_context(cafile=ca) if ca else None
        handlers = [_NoRedirect()]
        if self.ctx:
            handlers.append(urllib.request.HTTPSHandler(context=self.ctx))
        self.opener = urllib.request.build_opener(*handlers)
        host = urllib.parse.urlsplit(self.base).hostname or ""
        if self.base.startswith("http://") and host not in ("localhost", "127.0.0.1", "::1"):
            print("thea mcp: warning: plain http, the token crosses the network unencrypted; "
                  "use https and --ca", file=sys.stderr)

    def call(self, method: str, path: str, body: dict | None = None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=10) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:      # a refusal still carries THEA's reason
            if e.code in (409, 429):
                return json.loads(e.read())
            if e.code == 401:
                raise RuntimeError("the hub refused this token (revoked?)") from None
            raise RuntimeError(f"hub answered HTTP {e.code}") from None


def handle(msg: dict, hub: HubClient) -> dict | None:
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": -32600, "message": "invalid request"}}
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        return None                                     # notification
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "thea", "version": "0.1.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        name = params.get("name")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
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
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
            continue
        try:
            reply = handle(msg, hub)
        except Exception as exc:                      # never let one call end the session
            reply = {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                     "error": {"code": -32603, "message": str(exc)}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
