"""
THEA's own assistant, running on the home's hardware. No cloud.

A household member says something ("hall AC off", "is the tank full?", "warm
the geyser for my bath in 20 minutes"). THEA answers by *doing*: every action goes
through the same tools the MCP server exposes (`control.control`, the scoped
status), under the same safety rules. The language model never touches a device;
it only picks a tool and its arguments, and the hub decides.

Two stages, both local:

1. A plain parser for the everyday commands. Instant, needs no model, never
   hallucinates. Most requests stop here.
2. Anything else goes to a small language model served on the home network by
   llama.cpp (`llama-server --jinja`) or Ollama, through their OpenAI-style
   /v1/chat/completions endpoint with tool calling. A quantized 1-3 B model runs
   on a Raspberry Pi 5 or any spare PC; see docs/local-ai.md.

The reply lists what was actually done, taken from the tools' own results, so a
model can't claim it switched something it didn't. The model endpoint must be on
the home network unless privacy.internet is on.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request

from . import control
from .notify import is_local_url

logger = logging.getLogger(__name__)

ASSISTANT_DEFAULTS = {
    "llm_url": "",            # e.g. "http://127.0.0.1:8080/v1" (llama-server) or
                              #      "http://127.0.0.1:11434/v1" (Ollama). Empty: parser only.
    "model": "local",         # the name the server expects (Ollama: e.g. "qwen2.5:3b")
    "max_steps": 4,           # model <-> tool round trips per request
    "timeout_s": 90,          # a Pi CPU is slow on long prompts
    "max_tokens": 256,
}

TOOLS = [
    {"type": "function", "function": {
        "name": "home_status",
        "description": "Rooms (occupied, temperature, AC), people home (count), energy bill, "
                       "water tank, and active alerts.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "list_devices",
        "description": "Appliances this person may switch, with their state.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "control_device",
        "description": "Switch one appliance. AC: action 'set' with setpoint 16-30, or 'off'. "
                       "Light: 'set' with level 1-100, or 'off'. Water motor: 'on'/'off'. "
                       "Geyser: 'on' with minutes 5-60, or 'off'.",
        "parameters": {"type": "object",
                       "properties": {"device": {"type": "string"},
                                      "action": {"type": "string", "enum": ["set", "on", "off"]},
                                      "setpoint": {"type": "number"},
                                      "level": {"type": "number"},
                                      "minutes": {"type": "number"}},
                       "required": ["device", "action"]}}},
]


class Agent:
    def __init__(self, hub, lock: threading.Lock | None = None, post=None):
        self.hub = hub
        self.lock = lock or threading.Lock()
        self.cfg = {**ASSISTANT_DEFAULTS, **(getattr(hub.home, "assistant", None) or {})}
        self._post = post or self._http_post
        self._busy: set[str] = set()
        self._busy_lock = threading.Lock()

    # -- public -------------------------------------------------------------------
    def ask(self, person: str, text: str) -> dict:
        """{"reply": str, "actions": [what the hub actually did], "via": "parser"|"model"}"""
        text = (text or "").strip()[:500]
        if not text:
            return {"reply": "Say what you'd like THEA to do.", "actions": [], "via": "parser"}
        with self._busy_lock:
            if person in self._busy:
                return {"reply": "Still working on your last request.", "actions": [],
                        "via": "parser"}
            self._busy.add(person)
        try:
            parsed = parse(self.hub, person, text)
            if parsed is not None:
                return self._run_parsed(person, parsed)
            if not self.cfg["llm_url"]:
                return {"reply": "I only understand simple commands right now, like "
                                 "\"hall AC off\" or \"geyser on for 20 minutes\". (No local "
                                 "model is set up: see docs/local-ai.md.)",
                        "actions": [], "via": "parser"}
            return self._run_model(person, text)
        finally:
            with self._busy_lock:
                self._busy.discard(person)

    # -- tools (the only way anything happens) ------------------------------------
    def tool(self, person: str, name: str, args: dict) -> dict:
        from .api import scoped_status
        with self.lock:
            if name == "home_status":
                return _brief(scoped_status(self.hub, person))
            if name == "list_devices":
                return {"devices": [{k: d[k] for k in ("device", "kind", "room", "asked",
                                                       "reported")}
                                    for d in control.devices(self.hub, person)]}
            if name == "control_device":
                params = {k: args[k] for k in ("setpoint", "level", "minutes") if k in args}
                return control.control(self.hub, person, str(args.get("device", "")),
                                       str(args.get("action", "")), params)
        return {"ok": False, "message": f"no tool {name}"}

    def _run_parsed(self, person: str, steps: list[tuple[str, dict]]) -> dict:
        actions, replies = [], []
        for name, args in steps:
            out = self.tool(person, name, args)
            if name == "control_device":
                actions.append({"device": args.get("device"), "action": args.get("action"),
                                "ok": out.get("ok"), "message": out.get("message")})
                replies.append(out.get("message", ""))
            else:
                replies.append(_say(name, out))
        return {"reply": " ".join(r for r in replies if r), "actions": actions, "via": "parser"}

    # -- the local model ----------------------------------------------------------
    def _run_model(self, person: str, text: str) -> dict:
        url = self.cfg["llm_url"].rstrip("/")
        if not self.hub.home.privacy.get("internet") and not is_local_url(url):
            return {"reply": "The assistant's model address is outside the home network and "
                             "privacy.internet is off, so THEA won't send anything there.",
                    "actions": [], "via": "model"}
        messages = [{"role": "system", "content": self._system(person)},
                    {"role": "user", "content": text}]
        actions: list[dict] = []
        for _ in range(int(self.cfg["max_steps"])):
            try:
                out = self._post(url + "/chat/completions", {
                    "model": self.cfg["model"], "messages": messages, "tools": TOOLS,
                    "temperature": 0, "max_tokens": int(self.cfg["max_tokens"])})
                msg = out["choices"][0]["message"]
            except Exception as exc:
                logger.warning("local model failed: %s", exc)
                return {"reply": "The home assistant model isn't answering right now. Simple "
                                 "commands still work.", "actions": actions, "via": "model"}
            calls = msg.get("tool_calls") or []
            if not calls:
                return {"reply": _truthful(msg.get("content") or "", actions),
                        "actions": actions, "via": "model"}
            messages.append({"role": "assistant", "content": msg.get("content") or "",
                             "tool_calls": calls})
            for c in calls[:3]:
                fn = c.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    args = args if isinstance(args, dict) else {}
                except json.JSONDecodeError:
                    args = {}
                result = self.tool(person, str(fn.get("name", "")), args)
                if fn.get("name") == "control_device":
                    actions.append({"device": args.get("device"), "action": args.get("action"),
                                    "ok": result.get("ok"), "message": result.get("message")})
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                                 "content": json.dumps(result, default=str)[:3000]})
        return {"reply": _truthful("", actions), "actions": actions, "via": "model"}

    def _system(self, person: str) -> str:
        devs = control.devices(self.hub, person)
        lines = [f"- {d['device']}: {d['kind']}" + (f" in {d['room']}" if d["room"] else "")
                 for d in devs]
        name = self.hub.home.people[person].name if person in self.hub.home.people else person
        return ("You are THEA, the home's assistant. You act only by calling tools; never say "
                "you did something unless a tool result says ok. If a tool refuses, say why in "
                "one sentence. Keep replies short. Speaking with: " + name + ".\n"
                "Devices you may control:\n" + "\n".join(lines))

    def _http_post(self, url: str, body: dict) -> dict:
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        t0 = time.monotonic()
        with urllib.request.urlopen(req, timeout=float(self.cfg["timeout_s"])) as r:
            out = json.loads(r.read())
        logger.info("local model answered in %.1f s", time.monotonic() - t0)
        return out


def _brief(s: dict) -> dict:
    """The status, trimmed so a small model's context isn't flooded."""
    return {"rooms": s.get("climate"), "occupied": {r: v.get("occupied") for r, v in
                                                     s.get("presence", {}).get("rooms", {}).items()},
            "people_home": s.get("presence", {}).get("people_home"),
            "tank_pct": s.get("water", {}).get("tank_pct"), "motor": s.get("water", {}).get("motor"),
            "bill": s.get("energy", {}).get("bill"), "alerts": s.get("active_alerts")}


def _say(name: str, out: dict) -> str:
    if name == "home_status":
        tank = out.get("tank_pct")
        bits = [f"Tank {tank:.0f}%, motor {out.get('motor')}." if tank is not None else ""]
        for r, c in (out.get("rooms") or {}).items():
            if c.get("temp") is not None:
                bits.append(f"{r} {c['temp']:.1f}°C, AC {c.get('ac')}.")
        alerts = out.get("alerts") or []
        bits.append(f"{len(alerts)} active alert(s)." if alerts else "No alerts.")
        return " ".join(b for b in bits if b)
    return ""


def _truthful(text: str, actions: list[dict]) -> str:
    """The model's words, followed by the hub's own record of what happened."""
    done = [f"{a['device']} {a['action']}: {'done' if a['ok'] else 'refused'}"
            + ("" if a["ok"] else f" ({a['message']})") for a in actions]
    text = text.strip()
    if done:
        return (text + "\n" if text else "") + "THEA did: " + "; ".join(done) + "."
    return text or "Nothing was changed."


# -------------------------------------------------------------------- the parser
_NUM = r"(\d{1,2}(?:\.\d)?)"
_OFF = re.compile(r"\b(off|stop|switch off|turn off|shut)\b")
_ON = re.compile(r"\b(on|start|switch on|turn on|run)\b")


def parse(hub, person: str, text: str) -> list[tuple[str, dict]] | None:
    """Everyday commands -> tool calls, or None to hand over to the model.
    Deliberately conservative: anything ambiguous goes to the model (or gets a
    'try simpler' answer), never a guess that switches the wrong thing."""
    t = " " + re.sub(r"[^a-z0-9.° ]+", " ", text.lower()) + " "
    t = re.sub(r"\s+", " ", t)
    if re.search(r"\b(status|how is the home|what s happening|tank level|is the tank)\b", t):
        return [("home_status", {})]

    if re.search(r"\b(motor|pump)\b", t):
        if _OFF.search(t):
            return [("control_device", {"device": hub.home.water.get("motor"), "action": "off"})]
        if _ON.search(t):
            return [("control_device", {"device": hub.home.water.get("motor"), "action": "on"})]
        return None

    if re.search(r"\b(geyser|heater|hot water)\b", t):
        geyser = hub.home.water.get("geyser")
        if _OFF.search(t):
            return [("control_device", {"device": geyser, "action": "off"})]
        if _ON.search(t) or "heat" in t or "warm" in t:
            m = re.search(r"(\d{1,2})\s*(min|minute|minutes|mins)\b", t)
            args = {"device": geyser, "action": "on"}
            if m:
                args["minutes"] = int(m.group(1))
            return [("control_device", args)]
        return None

    kind = "ac" if re.search(r"\b(ac|a c|air ?con|aircon|cooler|cooling)\b", t) else \
        "light" if re.search(r"\b(light|lights|lamp)\b", t) else None
    if not kind:
        return None
    room = _room(hub, person, t)
    if room is None:
        return None
    r = hub.home.rooms[room]
    devices = ([r.ac["id"]] if kind == "ac" and r.ac else r.lights if kind == "light" else [])
    if not devices:
        return None
    if _OFF.search(t):
        return [("control_device", {"device": d, "action": "off"}) for d in devices]
    num = re.search(_NUM + r"\s*(°|deg|degree|degrees|c\b|%|percent)?", t)
    if kind == "ac":
        if num and 16 <= float(num.group(1)) <= 30:
            return [("control_device", {"device": devices[0], "action": "set",
                                        "setpoint": float(num.group(1))})]
        if _ON.search(t):
            return [("control_device", {"device": devices[0], "action": "set"})]
        return None
    if num and 1 <= float(num.group(1)) <= 100:
        lvl = float(num.group(1))
    elif _ON.search(t):
        lvl = 100
    else:
        return None
    return [("control_device", {"device": d, "action": "set", "level": lvl}) for d in devices]


def _room(hub, person: str, t: str) -> str | None:
    """Which room: named ("hall", "parents room", "sushen's room"), or "my room"."""
    hits = []
    for rid, r in hub.home.rooms.items():
        names = {rid.replace("_", " "), re.sub(r"[^a-z0-9 ]+", " ", r.name.lower()).strip()}
        if r.owner and r.owner in hub.home.people:
            owner = hub.home.people[r.owner].name.lower()
            names |= {f"{owner} s room", f"{owner}s room", f"{owner} room"}
        names |= {n.replace(" s room", " room") for n in names}
        names = {re.sub(r"\s+", " ", n) for n in names}
        if any(f" {n} " in t for n in names if n):
            hits.append(rid)
    if " my room " in t or " my bedroom " in t:
        hits += [rid for rid, r in hub.home.rooms.items() if r.owner == person]
    hits = list(dict.fromkeys(hits))
    if len(hits) == 1:
        return hits[0]
    for kind in ("hall", "kitchen", "corridor"):            # "the hall"
        if f" {kind} " in t:
            match = [rid for rid, r in hub.home.rooms.items() if r.kind == kind]
            if len(match) == 1:
                return match[0]
    return None
