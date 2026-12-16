# THEA: local-only and data protection

THEA runs entirely inside the home. Out of the box it makes **no internet calls**.

## What leaves the home network

| Thing | Default | To turn on |
|---|---|---|
| Weather | off | `"privacy": {"weather": "sensor"}` for an outdoor node (still local), or `"open-meteo"` **and** `"internet": true` |
| Phone alerts | local ntfy server on the hub | Phones get alerts on home Wi-Fi, or anywhere over a VPN (e.g. WireGuard/Tailscale) into the home. A public ntfy server or internet webhook needs `"internet": true` |
| Firmware updates | over the home network only (password-protected OTA) | n/a |
| Assistant model | none: plain parser only | `assistant.llm_url` to a llama.cpp/Ollama server on the home network; an outside address also needs `"internet": true` |
| Anything else | nothing | n/a |

With `"internet": false` the hub refuses to send alerts to any address outside
the home network or VPN ranges, and logs that it refused.

When the internet goes down, everything keeps working: climate, safety, water,
energy, lights, security and learning are all decided on the hub. If the hub
itself goes down, each room node turns its AC off when the room has been empty
for 30 minutes.

## How data is protected

**On the network**
- Room nodes talk to the hub over MQTT with **TLS**, and only to a hub whose
  certificate is signed by the **home's own CA** (`python -m thea certs`, made
  on the hub, no outside authority). A fake hub is refused.
- Every node has its **own login** (`python -m thea node-secret <node> --type ...`),
  and the broker (`deploy/mosquitto.conf`, `deploy/thea.acl`) lets it publish
  only its own kinds of reading for its own room. A compromised bedroom node
  can't fake the kitchen gas sensor, and no node can send commands.
- Relays (motor, geyser) and the AC have limits **on the node**, so even a
  wrong command or a dead hub can't run them indefinitely.
- Switching appliances through the API or an assistant's MCP tools needs that
  person's token, is logged with who asked, and passes the same safety rules as
  THEA's own automation. Someone else's bedroom can be changed only by its owner.
- The status page and API use the same TLS certificates and per-person tokens.
  Each connection's TLS handshake runs on its own thread with a timeout, so a
  stalled client can't block the API. Everything the page shows is escaped, and
  ids from nodes are limited to letters, digits and `_ . : -`, so a hacked node
  can't inject markup into the page or instructions into an assistant's context.
- People see and acknowledge only alerts meant for them (or for everyone). Switching
  is limited to 20 requests a minute per person.
- The MCP server takes the token from `THEA_TOKEN` or a file (not the process
  list), never follows redirects with it, and warns on plain http.
- Wi-Fi passwords are never in the firmware; nodes get them over Bluetooth at
  setup, protected by a per-node setup code.
- The firmware won't compile while any secret is still the example value.

**What is collected**
- No cameras, no microphones.
- Bluetooth: nodes report only the household's registered tags, and only for
  people who opted in. Neighbours' phones, guests' earbuds and anything else
  heard is dropped **on the node** and never reaches the hub.
- Wi-Fi: the hub only notes devices belonging to opted-in household members.
  Guests' and neighbours' devices are never recorded.
- Every reading is checked at the hub (type and range); garbage from a faulty
  or tampered node is dropped and counted per node in the status.

**What is kept, and for how long**
- Raw events are deleted after `retention_days` (default 90). Learned averages
  (comfort, usual routine) are kept.
- `POST /api/forget` deletes everything THEA learned about the person asking.
- A lost phone: `python -m thea token <person> --revoke` cancels that person's
  tokens immediately, on the running hub, with no restart.
- Each person sees only their own presence; others appear as a count.
- Secrets on disk (`data/tls/*.key`, `data/tokens.json`) are readable only by
  the hub's user, and are git-ignored. API tokens are stored as hashes only.

## What to do yourself
- Put the hub's SD card or SSD on full-disk encryption if the hub could be
  stolen, and keep `data/tls/ca.key` offline once all nodes are set up.
- Put THEA devices on a separate Wi-Fi network (guest/IoT SSID) if your router
  allows it.
- Don't forward any router port to the hub. Use a VPN for access from outside.
