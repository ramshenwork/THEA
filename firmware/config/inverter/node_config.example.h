// Copy to node_config.h (git-ignored) and fill in from the hub:
//   python -m thea node-secret node-inverter --type inverter
// Wi-Fi is not set here: the phone gives it to the node over Bluetooth at setup.
// The firmware will not build while a secret is still CHANGE_ME.
#pragma once

#define THEA_HOME      "home"          // home.json "id"
#define THEA_NODE      "node-inverter"   // unique; also its MQTT login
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

// Mains present: an AC mains-detect optocoupler module on the inverter's input
#define PIN_MAINS          27
#define MAINS_ACTIVE_LOW   1      // 1 if its output goes LOW while mains is present

// Battery voltage through a divider (e.g. 100k/10k for a 12 V or 24 V bank)
#define PIN_BATT_ADC       34     // ADC1 pin
#define BATT_DIVIDER       11.0f  // (R1+R2)/R2; calibrate against a multimeter
#define BATT_CELLS_12V     1      // 1 = 12 V bank, 2 = 24 V
#define BATTERY_WH         1800   // e.g. 150 Ah x 12 V
#define INVERTER_EVERY_S   30
