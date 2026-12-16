# T.H.E.A. — Tomorrow's Homes Empowered by AI

A home brain for Indian homes. ESP32 room nodes sense each room; a small hub (Raspberry Pi or any always-on PC) decides. It is **camera-free**, **works offline**, never sounds an alarm inside the home, and sends everything to people's phones.

THEA is a product for many homes. It is not tied to any personal assistant.

```bash
python -m thea sim      # a whole simulated day, no hardware needed
python -m pytest        # tests (108)
```

## Local-only and private

Offline by default: no cloud calls, TLS with the home's own certificates, per-node logins, strangers' devices dropped on the node, 90-day retention. See [SECURITY.md](SECURITY.md).

## What it does

| Area | Capabilities |
|---|---|
| **Presence** | Who's in each room (mmWave radar sees people sitting still). Home/away from the hub watching its own Wi-Fi (works with any Jio/Airtel router, no router login). A main-door close plus an empty home confirms "away" sooner. Who's in which room only when sure (a band or tag, or only one person home). Opt-in per person. |
| **Climate** | Learns each person's temperature per time of day from how they set the AC. Cools only occupied rooms. One compressor start at a time. A whole-home AC power budget: rooms with more people go first, others run 2 °C warmer (eco) or wait. Pre-cools a room when its owner's phone geofence says they're nearly home. A window open with the AC on → nudge, then pause. Rain with a window open → nudge. Cooler outside → "open the windows instead". AC health: cooling slower than its own normal → "filter dirty or gas low?". ACs off in a power cut. |
| **Air & safety** | LPG, smoke, CO2, dust. Silent; phone alerts only. Must stay over threshold for a while before alerting (no false alarms). Gas and smoke go to everyone and repeat until acknowledged. Switches nothing during a gas leak (sparks). A sensor going silent is itself an alert. |
| **Energy** | kWh per circuit per day/month. Monthly bill in ₹ on slab rates (**the shipped slabs are examples; copy your bill's**). Appliance detection from power jumps. Geyser left on (but not during a scheduled bath). Power cut: backup-hours estimate and load shedding. |
| **Water** | Overhead tank: motor on when low, off when full. Dry-run protection (no water coming in → stop, lock out, retry). Max run time. Leak → motor off and urgent alert. Tank emptying fast → "tap left open?". Geyser heats before each person's bath time, only if they're home. |
| **Lights** | Follow people and daylight. Warmer colour in the evening. Bedrooms never switch on by themselves at night; corridors get a dim path light. Away mode lights one room at a time after dark. |
| **Security** | Door opened, or knocking, while everyone's out. Radar movement while everyone's out → quiet alert (likely a guest or a dead phone, so no siren). 11pm reminder for anything left open. |
| **Learning** | Room use per hour of the week, usual arrival times, unusual night-time activity, unusual power use. |
| **Control** | THEA switches appliances itself: every decision becomes an MQTT command, and the node drives the contactor or sends the AC's infrared code. People and their own AI assistants can switch things too, through the local API or the MCP tools `list_devices` and `control_device`. Those requests pass the same safety rules as the automation (nothing switched during a gas leak; no motor during a leak, a power cut or into a full tank; the geyser always on a timer; someone else's bedroom only by its owner). A manual AC or light setting holds for 2 h (`climate.manual_hold_min`). Relay nodes report what they really did, so the hub never believes a motor is running when it has stopped. |
| **Assistant** | THEA's own assistant runs inside the home, never in a cloud: type or say "hall AC off" or "geyser on for 20 minutes" on the status page (`POST /api/ask`). Everyday commands are understood by a plain parser with no model; anything else goes to a small quantized model served locally by llama.cpp or Ollama. The model can only pick a tool; the hub's safety rules decide, and the reply states what was really done. See [docs/local-ai.md](docs/local-ai.md) for models, 8-bit/4-bit quantization (and why FP8 doesn't help on a Pi), pruning, and `tools/bench_llm.py` to measure models on your own hardware. |
| **Platform** | MQTT; Home Assistant discovery; a local status page and API with per-person tokens (only token hashes stored; each person sees only their own presence and preferences); "forget me"; an MCP server so a household member's own AI assistant can read the home; Bluetooth Wi-Fi setup and over-the-air updates on the nodes. |

## Layout

```
thea/hub.py            routes readings to modules, commands and alerts out
thea/modules/          presence, climate, safety, energy, water, lights, security, learning
thea/notify.py         phone alerts (ntfy / webhook), dedupe, escalation, acknowledgement
thea/netscan.py        home Wi-Fi presence
thea/mqtt_bridge.py    nodes <-> hub, Home Assistant discovery
thea/api.py            local status page + API, per-person tokens
thea/control.py        switching appliances on request, with the safety rules
thea/agent.py          THEA's local assistant: command parser + local model, same tools
thea/mcp_server.py     MCP over stdio, backed by the API (read the home, switch appliances)
thea/sim.py            simulated day in a Hyderabad flat
firmware/              one PlatformIO project, six node types (see below)
  lib/thea_node/       shared: Bluetooth Wi-Fi setup, TLS MQTT, updates, watchdog, fail-safe relays
  src/<node>/          room, kitchen, energy, water, inverter, door
  config/<node>/       node_config.example.h per node type
home.example.json      rooms, people, devices, tariff, bath times
```

## Running a real hub

```bash
cp home.example.json home.json            # edit rooms, people, devices
pip install paho-mqtt                     # plus a Mosquitto broker on the hub
python -m thea token sushen               # one token per person, shown once
python -m thea token sushen --revoke      # lost phone: cancels that person's tokens at once
python -m thea run --home home.json --ntfy http://<hub>:8080
```

To run it as a service that starts at boot and restarts itself, use
`deploy/thea.service` (instructions inside).

**Give the Pi a real-time clock.** With no internet the Pi can't fetch the time,
and after every power cut it wakes with a stale clock, so bath heating, night
mode and the bill run at the wrong hours. A DS3231 RTC module (about ₹150) fixes
that; so does a router that serves time (NTP) on the home network. THEA alerts
if the date is clearly wrong, and when the clock jumps it moves its own timers
along so nothing misfires.

Phone alerts use [ntfy](https://ntfy.sh): run it on the hub and subscribe to your topic in the ntfy app. Each phone must keep a **fixed** private Wi-Fi address for the home network.

## Nodes

| Node | Hardware | Sends | Controls |
|---|---|---|---|
| `room` (one per room) | ESP32-S3 DevKitC-1, LD2410C radar, SHT40, BH1750, IR LED + transistor, window reed; optional SCD40 (CO2), PMS5003 (PM2.5) | presence, temperature, humidity, light, window, household tags, CO2, PM2.5 | the room's AC, by IR |
| `kitchen` | ESP32, MQ-6, smoke detector module, leak probes | gas, smoke, leaks | — |
| `energy` | ESP32, PZEM-004T v3 per circuit, contactor | watts per circuit | geyser |
| `water` | ESP32, JSN-SR04T, contactor | tank level | motor |
| `inverter` | ESP32, mains-detect optocoupler, battery divider | power cut, battery voltage | — |
| `door` | ESP32, reed switch, SW-420 | open/closed, force on the door | — |

Nodes with a relay keep their own hard limits whatever the hub says: the motor
stops when the tank is full, after 45 min, if the level sensor goes quiet, or if
the hub is unreachable for 2 min, and it won't start without a fresh tank level;
the geyser stops after its maximum time or if the hub is gone for 5 min. A relay
that hit its time limit stays locked out for 30 min, never restarts within a
minute of stopping, and is switched off before any over-the-air update. Every
relay change is reported to the hub (kind `relay`). The room node turns its AC
off if the hub is unreachable and the room has been empty for 30 min (also after
a reboot, when it can't know the AC's state).

Through rough patches: a switched-off hub costs a node a few seconds per retry,
with retries backing off to once a minute; Wi-Fi that stays down is kicked after
1 min and the node restarts after 15. A radar, gas sensor or level sensor that
goes quiet stops reporting rather than repeating its last answer, so the hub
raises "sensor silent" instead of trusting stale data. A door opened while the hub
was unreachable is still reported when it comes back.

### Setting up a node

```bash
python -m thea certs                                   # once per home
python -m thea node-secret node-bed1 --type room --room bed_sushen
cd firmware
cp config/room/node_config.example.h config/room/node_config.h
# paste the secrets it printed + data/tls/ca.pem; pick your AC brand and pins
pio run -e room -t upload
```

On first boot, give it the Wi-Fi from Espressif's **ESP BLE Provisioning**
app, using the setup code `node-secret` printed. Name the hub `thea` so nodes
find it as `thea.local`.

`./check.sh` compiles all six with dummy secrets (nothing is flashed). A real
build refuses to compile without a config file or with any `CHANGE_ME` left.

All six compile (PlatformIO, Arduino core 2.0.x). None has run on real
hardware yet: radar range, your AC's IR code, sensor readings and Wi-Fi setup
still need trying on the actual boards.

## Honest limits

- Bluetooth identity only works with a band, watch or tag. Phones randomise their Bluetooth addresses.
- Phones that are switched off look "away". That's why away-time alerts are quiet notifications, not sirens.
- The heat model in the simulator is crude, so the "less AC energy" figure is illustrative, not a measured saving.
- The plain ESP32 builds use about 90% of their update slot (Bluetooth setup is large). Fine for now; a bigger feature later may need an ESP32 with 8 MB flash.
- Lights have no firmware yet (version 2).
- During a confirmed gas leak THEA switches nothing at all, including switching
  things off: a relay contact sparks. Things it needed to switch off go out once
  the gas has cleared.
- Gas, smoke and CO2 sensors need calibration and placement care. THEA complements a certified detector; it doesn't replace one.
