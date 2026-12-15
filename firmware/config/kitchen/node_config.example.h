// Copy to node_config.h (git-ignored) and fill in from the hub:
//   python -m thea node-secret node-kitchen --type kitchen --room kitchen
// Wi-Fi is not set here: the phone gives it to the node over Bluetooth at setup.
// The firmware will not build while a secret is still CHANGE_ME.
#pragma once

#define THEA_HOME      "home"          // home.json "id"
#define THEA_NODE      "node-kitchen"   // unique; also its MQTT login
#define THEA_ROOM      "kitchen"   // home.json room id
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

// Gas: MQ-6 (LPG). Its AO pin goes through a divider (e.g. 10k/20k) so 5 V -> 3.3 V.
#define PIN_GAS_ADC        34     // ADC1 pin only (ADC2 doesn't work with Wi-Fi)
#define GAS_DIVIDER        1.5f   // (R1+R2)/R2 of that divider
#define GAS_LOAD_KOHM      10.0f  // RL on the MQ-6 module (usually 10k; check the board)
#define GAS_WARMUP_S       180    // no gas readings until the heater is warm
#define PIN_GAS_CALIBRATE  27     // hold LOW at power-on in clean air to re-calibrate

// Smoke: a detector module with a digital alarm output
#define PIN_SMOKE          26
#define SMOKE_ACTIVE_LOW   1      // 1 if the output goes LOW on smoke

// Water leak probes (digital output modules): id, pin
#define LEAKS { {"leak_sink", 32}, {"leak_ro", 33} }
#define LEAK_ACTIVE_LOW    1      // 1 if the output goes LOW when wet
