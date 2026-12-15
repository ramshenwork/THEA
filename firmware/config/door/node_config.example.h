// Copy to node_config.h (git-ignored) and fill in from the hub:
//   python -m thea node-secret node-door --type door --room hall
// Wi-Fi is not set here: the phone gives it to the node over Bluetooth at setup.
// The firmware will not build while a secret is still CHANGE_ME.
#pragma once

#define THEA_HOME      "home"          // home.json "id"
#define THEA_NODE      "node-door"   // unique; also its MQTT login
#define THEA_ROOM      "hall"   // home.json room id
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

#define DOOR_CONTACT       "main_door"   // home.json main_door
#define PIN_DOOR           27     // reed switch to GND (internal pull-up)
#define PIN_VIBRATION      26     // SW-420 digital output
#define VIBRATION_PULSES   5      // pulses per second that count as force on the door
