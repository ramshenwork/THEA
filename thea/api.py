"""
The hub's local HTTP API and a small status page, on the home network.

Every household member gets their own token (`python -m thea token <person>`).
What a token can see is scoped to that person: the household's rooms,
climate, energy, water and alerts, but only their *own* presence and comfort
preferences. Other people show up as a count ("2 people home"), never by name.
Only token hashes are stored.

  GET  /health                     no token
  GET  /api/status                 household status, scoped to the caller
  GET  /api/alerts                 active alerts
  POST /api/ack      {"key"}       acknowledge an alert (stops reminders)
  POST /api/comfort  {"room","temp"}  "I like it at 24 here": teaches THEA
  POST /api/forget                 delete everything THEA learned about the caller
  GET  /api/devices                appliances the caller may switch, asked vs reported state
  POST /api/control  {"device","action",...}  switch one (same safety rules as automation)
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import control
from .model import Reading


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Tokens:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.map: dict[str, str] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def issue(self, person: str) -> str:
        token = secrets.token_urlsafe(24)
        self.map[token_hash(token)] = person
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.map, indent=1))
        self.path.chmod(0o600)
        return token

    def person(self, token: str) -> str | None:
        return self.map.get(token_hash(token)) if token else None


def scoped_status(hub, person: str) -> dict:
    s = hub.status()
    home = s["presence"]["home"]
    s["presence"] = {"rooms": s["presence"]["rooms"],
                     "you_are_home": home.get(person),
                     "people_home": sum(1 for v in home.values() if v),
                     "everyone_away": s["presence"]["everyone_away"]}
    hour = hub.local().hour
    s["your_comfort"] = {"now": hub.climate.pref(person, hour)}
    s["learning"] = {"weeks_of_history": s["learning"]["weeks_of_history"],
                     "your_usual_arrival_today":
                         s["learning"]["usual_arrivals_today"].get(person)}
    s["you"] = person
    return s


PAGE = """<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>THEA</title>
<style>body{font:15px system-ui;margin:16px;background:#101418;color:#e8edf2}
h1{font-size:20px}section{background:#1a2027;border-radius:10px;padding:12px;margin:10px 0}
.k{color:#8fa3b8}.alert{background:#4a1d1d}button{padding:6px 10px}</style></head><body>
<h1>THEA</h1><div id=app>Loading...</div>
<script>
let t=localStorage.getItem('thea_token')||prompt('Your THEA token');localStorage.setItem('thea_token',t);
const H={'Authorization':'Bearer '+t};
async function ack(k){await fetch('/api/ack',{method:'POST',headers:{...H,'Content-Type':'application/json'},body:JSON.stringify({key:k})});load()}
async function load(){const r=await fetch('/api/status',{headers:H});
if(r.status==401){localStorage.removeItem('thea_token');location.reload();return}
const s=await r.json();let h='';
for(const a of s.active_alerts)h+=`<section class=alert><b>${a.title}</b> <button onclick="ack('${a.key}')">OK</button></section>`;
h+=`<section><span class=k>People home:</span> ${s.presence.people_home}${s.presence.you_are_home?' (incl. you)':''}</section>`;
for(const[r,c]of Object.entries(s.climate))h+=`<section><b>${r}</b> ${c.temp??'-'}°C, target ${c.target}°C, AC ${c.ac}${s.presence.rooms[r]?.occupied?' · occupied':''}</section>`;
const b=s.energy.bill;h+=`<section><span class=k>This month:</span> ${b.units_so_far} units, ₹${b.bill_so_far}${b.projected_bill?` (heading for ₹${b.projected_bill})`:''}</section>`;
h+=`<section><span class=k>Tank:</span> ${s.water.tank_pct??'-'}% · motor ${s.water.motor}</section>`;
document.getElementById('app').innerHTML=h}
load();setInterval(load,10000);
</script></body></html>"""


def make_handler(hub, tokens: Tokens, lock: threading.Lock):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code: int, body) -> None:
            data = json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _person(self) -> str | None:
            auth = self.headers.get("Authorization", "")
            return tokens.person(auth[7:] if auth.startswith("Bearer ") else "")

        def _body(self) -> dict:
            n = min(int(self.headers.get("Content-Length", 0) or 0), 10_000)
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                return {}

        def do_GET(self):
            if self.path == "/health":
                return self._json(200, {"ok": True})
            if self.path in ("/", "/index.html"):
                data = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            person = self._person()
            if not person:
                return self._json(401, {"error": "token required"})
            with lock:
                if self.path == "/api/status":
                    return self._json(200, scoped_status(hub, person))
                if self.path == "/api/alerts":
                    return self._json(200, hub.status()["active_alerts"])
                if self.path == "/api/devices":
                    return self._json(200, control.devices(hub, person))
            self._json(404, {"error": "not found"})

        def do_POST(self):
            person = self._person()
            if not person:
                return self._json(401, {"error": "token required"})
            body = self._body()
            with lock:
                if self.path == "/api/ack":
                    return self._json(200, {"ok": hub.notifier.ack(str(body.get("key", "")))})
                if self.path == "/api/comfort":
                    room, temp = body.get("room"), body.get("temp")
                    if room not in hub.home.rooms or not isinstance(temp, (int, float)) \
                            or not 16 <= temp <= 32:
                        return self._json(400, {"error": "room and temp (16-32) needed"})
                    hub.feed(Reading("setpoint", room, {"temp": float(temp), "person": person}))
                    return self._json(200, {"ok": True})
                if self.path == "/api/control":
                    params = {k: v for k, v in body.items() if k not in ("device", "action")}
                    out = control.control(hub, person, str(body.get("device", "")),
                                          str(body.get("action", "")), params)
                    return self._json(200 if out["ok"] else 409, out)
                if self.path == "/api/forget":
                    return self._json(200, {"deleted": hub.store.forget_person(person)})
            self._json(404, {"error": "not found"})

    return Handler


def serve(hub, tokens: Tokens, host: str = "0.0.0.0", port: int = 8420,
          lock: threading.Lock | None = None, certfile: str = "",
          keyfile: str = "") -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(hub, tokens, lock or threading.Lock()))
    if certfile and keyfile:
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
