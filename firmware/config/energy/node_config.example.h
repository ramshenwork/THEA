// Copy to node_config.h (git-ignored) and fill in from the hub:
//   python -m thea node-secret node-energy --type energy
// Wi-Fi is not set here: the phone gives it to the node over Bluetooth at setup.
// The firmware will not build while a secret is still CHANGE_ME.
#pragma once

#define THEA_HOME      "home"          // home.json "id"
#define THEA_NODE      "node-energy"   // unique; also its MQTT login
#define THEA_ROOM      "_"             // whole-home node
#define MQTT_HOST      "thea.local"    // the hub (set its hostname to "thea"); home network only
#define MQTT_PORT      8883            // TLS
#define MQTT_PASS      "CHANGE_ME"     // from `thea node-secret`
#define PROV_POP       "CHANGE_ME"     // Bluetooth setup code, from `thea node-secret`
#define OTA_PASSWORD   "CHANGE_ME"     // from `thea node-secret`
#define PIN_PROV_BTN   0               // hold 5 s at power-on: forget Wi-Fi, set up again

// The home CA (data/tls/ca.pem from `python -m thea certs`). The node only talks
// to a hub whose certificate this signed, so a fake hub is refused.
static const char THEA_CA_PEM[] = R"PEM(
-----BEGIN CERTIFICATE-----
PASTE data/tls/ca.pem HERE
-----END CERTIFICATE-----
)PEM";

// PZEM-004T v3 meters share one serial port; give each a different address
// first (PZEM setAddress, one meter connected at a time). Ids from home.json circuits.
#define CIRCUITS { {"main", 0x01}, {"geyser", 0x02}, {"motor_main", 0x03} }
#define PIN_PZEM_RX        16     // PZEM TX -> here
#define PIN_PZEM_TX        17     // PZEM RX <- here
#define POWER_EVERY_S      10

// Relays this node switches (through a contactor rated for the load).
// device id, pin, longest it may stay on (min)
#define RELAYS { {"geyser", 25, 60} }
#define RELAY_ACTIVE_HIGH  1
