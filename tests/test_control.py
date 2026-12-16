"""Direct control: a person's (or their assistant's) request really reaches the device
as an MQTT command, under the same safety rules as THEA's automation."""

import io
import json

from thea import control, mcp_server
from thea.model import Reading
from thea.mqtt_bridge import command_topic, topic_to_reading

from test_situations import make


def sent(hub, device):
    return [c for _, c in hub.outbox if c.device == device]


def test_ac_request_becomes_a_real_mqtt_command():
    hub, t = make()
    published = []
    hub._publish = published.append                    # what the MQTT bridge would get
    out = control.control(hub, "sushen", "ac_sushen", "set", {"setpoint": 23})
    assert out["ok"]
    topic, payload = command_topic("home", published[-1])
    assert topic == "thea/home/cmd/ac_sushen"            # the room node subscribes to this
    assert json.loads(payload) == {"action": "set", "power": "on", "mode": "cool", "setpoint": 23}


def test_manual_ac_setting_is_held_against_automation():
    hub, t = make()
    control.control(hub, "sushen", "ac_sushen", "set", {"setpoint": 23})
    n = len(sent(hub, "ac_sushen"))
    for _ in range(30):                                  # room empty: automation wants it off
        t[0] += 60
        hub.tick(t[0])
    assert len(sent(hub, "ac_sushen")) == n
    t[0] += 3 * 3600                                     # hold over: automation resumes
    hub.tick(t[0])
    assert sent(hub, "ac_sushen")[-1].action == "off"


def test_someone_elses_bedroom_is_refused():
    hub, t = make()
    out = control.control(hub, "sushen", "ac_parents", "off")
    assert not out["ok"] and not sent(hub, "ac_parents")
    assert "ac_parents" not in [d["device"] for d in control.devices(hub, "sushen")]
    assert control.control(hub, "amma", "ac_parents", "off")["ok"]


def test_nothing_is_switched_during_a_gas_leak():
    hub, t = make()
    for _ in range(40):
        hub.feed(Reading("gas", "kitchen", {"ppm": 3000}, ts=t[0]))
        t[0] += 5
        hub.tick(t[0])
    assert hub.safety.active
    before = len(hub.outbox)
    for dev, act in [("ac_hall", "off"), ("motor_main", "on"), ("geyser", "on")]:
        assert not control.control(hub, "sushen", dev, act)["ok"]
    assert len(hub.outbox) == before


def test_motor_refuses_blind_full_leak_and_power_cut():
    hub, t = make()
    assert not control.control(hub, "sushen", "motor_main", "on")["ok"]   # no level yet
    hub.feed(Reading("tank", "", {"level_pct": 98}, ts=t[0]))
    assert not control.control(hub, "sushen", "motor_main", "on")["ok"]   # full
    hub.feed(Reading("tank", "", {"level_pct": 60}, ts=t[0]))
    hub.feed(Reading("inverter", "", {"mains": False}, ts=t[0]))
    assert not control.control(hub, "sushen", "motor_main", "on")["ok"]   # power cut
    hub.feed(Reading("inverter", "", {"mains": True}, ts=t[0]))
    hub.feed(Reading("leak", "kitchen", {"wet": True, "id": "leak_sink"}, ts=t[0]))
    assert not control.control(hub, "sushen", "motor_main", "on")["ok"]   # leak
    hub.feed(Reading("leak", "kitchen", {"wet": False, "id": "leak_sink"}, ts=t[0]))
    out = control.control(hub, "sushen", "motor_main", "on")
    assert out["ok"] and sent(hub, "motor_main")[-1].action == "on"
    # still protected: no rise for the dry-run window -> stopped by THEA
    for _ in range(40):
        t[0] += 60
        hub.feed(Reading("tank", "", {"level_pct": 60}, ts=t[0]))
        hub.tick(t[0])
    assert sent(hub, "motor_main")[-1].action == "off"


def test_geyser_always_has_a_timer():
    hub, t = make()
    assert not control.control(hub, "sushen", "geyser", "on", {"minutes": 600})["ok"]
    assert control.control(hub, "sushen", "geyser", "on", {"minutes": 20})["ok"]
    assert sent(hub, "geyser")[-1].action == "on"
    t[0] += 21 * 60
    hub.tick(t[0])
    assert sent(hub, "geyser")[-1].action == "off"


def test_node_relay_report_corrects_the_hub():
    hub, t = make()
    hub.feed(Reading("tank", "", {"level_pct": 20}, ts=t[0]))
    assert hub.is_on("motor_main")
    # the water node rebooted (power blip): its relay is off, and it says so
    r = topic_to_reading("home", "thea/home/_/relay",
                         b'{"device":"motor_main","on":false,"why":"boot","node":"node-water"}')
    hub.feed(r)
    assert not hub.is_on("motor_main") and hub.water.motor_on_at is None
    assert hub.reported["motor_main"]["why"] == "boot"
    t[0] += 60
    hub.feed(Reading("tank", "", {"level_pct": 20}, ts=t[0]))
    assert sent(hub, "motor_main")[-1].action == "on"      # asked again, not dropped as a repeat
    assert not any(a["key"] == "dry_run" for a in hub.status()["active_alerts"])


def test_node_time_limit_locks_the_motor_out():
    hub, t = make()
    hub.feed(Reading("tank", "", {"level_pct": 20}, ts=t[0]))
    hub.feed(Reading("relay", "", {"device": "motor_main", "on": False, "why": "ran too long"},
                     ts=t[0]))
    t[0] += 60
    hub.feed(Reading("tank", "", {"level_pct": 20}, ts=t[0]))
    assert not hub.is_on("motor_main")
    assert not control.control(hub, "sushen", "motor_main", "on")["ok"]


class FakeHub:
    def __init__(self, hub, person):
        self.hub, self.person = hub, person

    def call(self, method, path, body=None):
        if path == "/api/devices":
            return control.devices(self.hub, self.person)
        if path == "/api/control":
            params = {k: v for k, v in body.items() if k not in ("device", "action")}
            return control.control(self.hub, self.person, body["device"], body["action"], params)
        raise AssertionError(path)


def test_mcp_control_device_tool_switches_the_real_device():
    hub, t = make()
    fake = FakeHub(hub, "sushen")
    names = [x["name"] for x in mcp_server.TOOLS]
    assert "control_device" in names and "list_devices" in names
    res = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": "control_device",
                                        "arguments": {"device": "ac_hall", "action": "set",
                                                      "setpoint": 24}}}, fake)
    assert not res["result"]["isError"]
    assert sent(hub, "ac_hall")[-1].params["setpoint"] == 24
    res = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                             "params": {"name": "control_device",
                                        "arguments": {"device": "ac_parents", "action": "off"}}},
                            fake)
    assert res["result"]["isError"]                        # refused, with the reason
    assert "bedroom" in res["result"]["content"][0]["text"]


def test_mcp_tool_over_the_real_local_api(tmp_path):
    from thea.api import Tokens, serve
    hub, t = make()
    published = []
    hub._publish = published.append
    tokens = Tokens(tmp_path / "tokens.json")
    srv = serve(hub, tokens, host="127.0.0.1", port=0)
    try:
        client = mcp_server.HubClient(f"http://127.0.0.1:{srv.server_port}", tokens.issue("sushen"))
        call = lambda args: mcp_server.handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "control_device", "arguments": args}}, client)["result"]
        assert not call({"device": "ac_sushen", "action": "set", "setpoint": 22})["isError"]
        assert published[-1].device == "ac_sushen" and published[-1].params["setpoint"] == 22
        refused = call({"device": "motor_main", "action": "on"})
        assert refused["isError"] and "blind" in refused["content"][0]["text"]
        listed = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                    "params": {"name": "list_devices", "arguments": {}}}, client)
        assert "ac_sushen" in listed["result"]["content"][0]["text"]
    finally:
        srv.shutdown()
