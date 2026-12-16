"""THEA's local assistant: commands become real device commands through the same
tools and safety rules; a model can only pick tools, never act or lie about acting."""

import json

import pytest

from thea import agent
from thea.agent import Agent
from thea.model import Reading

from test_situations import ROOT, make


def sent(hub, device):
    return [c for _, c in hub.outbox if c.device == device]


@pytest.mark.parametrize("text,device,action,extra", [
    ("turn off the hall AC", "ac_hall", "off", {}),
    ("AC 24 in my room", "ac_sushen", "set", {"setpoint": 24}),
    ("geyser on for 20 minutes", "geyser", "on", {"minutes": 20}),
    ("switch off the corridor lights", "light_corridor", "off", {}),
    ("Sushen's room light 30%", "light_sushen", "set", {"level": 30}),
])
def test_everyday_commands_need_no_model(text, device, action, extra):
    hub, t = make()
    published = []
    hub._publish = published.append                  # the MQTT bridge
    out = Agent(hub).ask("sushen", text)
    assert out["via"] == "parser" and out["actions"][0]["ok"], out
    cmd = published[-1]
    assert (cmd.device, cmd.action) == (device, action)
    for k, v in extra.items():
        if k == "minutes":                       # the hub keeps the timer, not the relay
            assert hub.water.geyser_until == pytest.approx(t[0] + v * 60)
        else:
            assert cmd.params[k] == v


def test_parser_refusals_come_from_the_safety_rules():
    hub, t = make()
    out = Agent(hub).ask("sushen", "start the motor")         # no tank level yet
    assert out["actions"][0]["ok"] is False and "blind" in out["reply"]
    out = Agent(hub).ask("sushen", "parents room AC off")      # someone else's bedroom
    assert out["actions"][0]["ok"] is False and not sent(hub, "ac_parents")


def test_ambiguous_requests_are_not_guessed():
    hub, t = make()
    for text in ("make it cooler", "AC off", "lights"):         # which room? what level?
        assert agent.parse(hub, "nanna", text) is None
    out = Agent(hub).ask("nanna", "make it cooler")
    assert out["actions"] == [] and "docs/local-ai.md" in out["reply"]


def fake_model(script):
    """A local model that answers with the scripted messages in order."""
    calls = []

    def post(url, body):
        calls.append(body)
        return {"choices": [{"message": script[len(calls) - 1]}]}
    return post, calls


def assistant_cfg(hub, url="http://127.0.0.1:8080/v1"):
    hub.home.assistant = {"llm_url": url, "model": "qwen2.5-3b-instruct-q4_k_m"}


def test_model_requests_go_through_the_real_tools():
    hub, t = make()
    assistant_cfg(hub)
    post, calls = fake_model([
        {"content": "", "tool_calls": [{"id": "1", "function": {
            "name": "control_device",
            "arguments": json.dumps({"device": "ac_sushen", "action": "set", "setpoint": 23})}}]},
        {"content": "Done, your room is cooling to 23."},
    ])
    out = Agent(hub, post=post).ask("sushen", "I'm feeling hot, cool my room a bit more")
    assert out["via"] == "model"
    assert sent(hub, "ac_sushen")[-1].params["setpoint"] == 23
    assert "ac_sushen set: done" in out["reply"]
    assert calls[0]["tools"] and calls[0]["temperature"] == 0
    tool_msg = calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and json.loads(tool_msg["content"])["ok"] is True


def test_a_model_cannot_claim_what_did_not_happen():
    hub, t = make()
    assistant_cfg(hub)
    post, _ = fake_model([
        {"content": "", "tool_calls": [{"id": "1", "function": {
            "name": "control_device",
            "arguments": json.dumps({"device": "motor_main", "action": "on"})}}]},
        {"content": "The motor is running now!"},          # it isn't: no tank level
    ])
    out = Agent(hub, post=post).ask("sushen", "please fill up the tank")
    assert not sent(hub, "motor_main")
    assert "motor_main on: refused" in out["reply"]


def test_model_cannot_bypass_gas_lockout_or_bedrooms():
    hub, t = make()
    assistant_cfg(hub)
    for _ in range(6):
        hub.feed(Reading("gas", "kitchen", {"ppm": 3000}, ts=t[0]))
        t[0] += 5
        hub.tick(t[0])
    post, _ = fake_model([
        {"content": "", "tool_calls": [
            {"id": "1", "function": {"name": "control_device",
                                     "arguments": '{"device": "ac_hall", "action": "off"}'}},
            {"id": "2", "function": {"name": "control_device",
                                     "arguments": '{"device": "ac_parents", "action": "off"}'}},
            {"id": "3", "function": {"name": "nonexistent_tool", "arguments": "not json"}}]},
        {"content": "ok"},
    ])
    before = len(hub.outbox)
    out = Agent(hub, post=post).ask("sushen", "switch everything off")
    assert len(hub.outbox) == before
    assert all(a["ok"] is False for a in out["actions"])


def test_model_outside_the_home_network_is_refused():
    hub, t = make()
    assistant_cfg(hub, url="https://api.example.com/v1")
    post, calls = fake_model([{"content": "hi"}])
    out = Agent(hub, post=post).ask("sushen", "how should I save power this month?")
    assert not calls and "outside the home network" in out["reply"]


def test_model_down_still_leaves_simple_commands_working():
    hub, t = make()
    assistant_cfg(hub)

    def down(url, body):
        raise OSError("connection refused")
    a = Agent(hub, post=down)
    assert "isn't answering" in a.ask("sushen", "how should I save power?")["reply"]
    assert a.ask("sushen", "hall AC off")["actions"][0]["ok"]


def test_a_looping_model_is_cut_off():
    hub, t = make()
    assistant_cfg(hub)
    loop = {"content": "", "tool_calls": [{"id": "1", "function": {"name": "home_status",
                                                                   "arguments": "{}"}}]}
    post, calls = fake_model([loop] * 50)
    Agent(hub, post=post).ask("sushen", "keep checking")
    assert len(calls) == 4                                       # max_steps


def test_ask_over_the_api(tmp_path):
    import urllib.request
    from thea.api import Tokens, serve
    hub, t = make()
    tokens = Tokens(tmp_path / "tokens.json")
    srv = serve(hub, tokens, host="127.0.0.1", port=0)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/api/ask",
                                     data=json.dumps({"text": "hall AC 25"}).encode(),
                                     headers={"Authorization": f"Bearer {tokens.issue('amma')}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            out = json.loads(r.read())
        assert out["actions"][0]["ok"] and sent(hub, "ac_hall")[-1].params["setpoint"] == 25
    finally:
        srv.shutdown()
