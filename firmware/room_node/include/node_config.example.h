// Copy to node_config.h and edit. node_config.h is git-ignored.
// Get the secrets from the hub:  python -m thea node-secret <room>
// Wi-Fi is NOT set here: the node gets it over Bluetooth from the phone on
// first boot (ESP BLE Provisioning app), so no Wi-Fi password lives in the code.
// The firmware refuses to compile while any secret below is still the example.
#pragma once

#define THEA_HOME      "home"          // home.json "id"
#define THEA_ROOM      "bed_sushen"    // home.json room id; also the node's MQTT username
#define THEA_NODE      "node-bed1"     // unique per node
#define MQTT_HOST      "thea.local"    // the hub, on the home network only
#define MQTT_PORT      8883            // TLS
#define MQTT_USER      THEA_ROOM
#define MQTT_PASS      "CHANGE_ME"     // from `thea node-secret`
#define PROV_POP       "CHANGE_ME"     // Bluetooth setup code, from `thea node-secret`
#define OTA_PASSWORD   "CHANGE_ME"     // from `thea node-secret`

// The home's CA certificate (data/tls/ca.pem from `thea certs`). The node only
// talks to a hub whose certificate was signed by this, so a fake hub is refused.
static const char THEA_CA_PEM[] = R"PEM(
-----BEGIN CERTIFICATE-----
PASTE data/tls/ca.pem HERE
-----END CERTIFICATE-----
)PEM";

// Devices this node controls (ids from home.json)
#define AC_DEVICE      "ac_sushen"
#define AC_PROTOCOL    decode_type_t::DAIKIN   // see IRremoteESP8266 IRac protocols
#define WINDOW_CONTACT "win_sushen"     // "" if no window sensor on this node

// Pins (ESP32-S3 DevKitC)
#define PIN_RADAR_RX   18   // LD2410C TX -> here
#define PIN_RADAR_TX   17   // LD2410C RX <- here
#define PIN_I2C_SDA    8    // SHT40 + BH1750
#define PIN_I2C_SCL    9
#define PIN_IR_LED     4    // through a transistor; an IR LED alone is too weak
#define PIN_WINDOW     5    // reed switch to GND (internal pull-up)
#define PIN_PROV_BTN   0    // hold 5 s at boot: forget Wi-Fi and re-provision

// Offline fallback: hub unreachable and room empty this long -> AC off
#define OFFLINE_AC_OFF_MIN 30
