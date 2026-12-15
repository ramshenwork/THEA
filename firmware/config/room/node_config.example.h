// Copy to node_config.h (git-ignored) and fill in from the hub:
//   python -m thea node-secret node-bed1 --type room --room bed_sushen
// Wi-Fi is not set here: the phone gives it to the node over Bluetooth at setup.
// The firmware will not build while a secret is still CHANGE_ME.
#pragma once

#define THEA_HOME      "home"          // home.json "id"
#define THEA_NODE      "node-bed1"   // unique; also its MQTT login
#define THEA_ROOM      "bed_sushen"   // home.json room id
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

// Devices this node controls (ids from home.json)
#define AC_DEVICE      "ac_sushen"
#define AC_PROTOCOL    decode_type_t::DAIKIN   // your AC brand: see IRremoteESP8266 IRac protocols
#define WINDOW_CONTACT "win_sushen"     // "" if this room has no window sensor

// Optional air-quality sensors: 1 if fitted
#ifndef HAS_SCD40
#define HAS_SCD40      0                // CO2, on the same I2C bus
#endif
#ifndef HAS_PMS5003
#define HAS_PMS5003    0                // PM2.5 dust, on its own serial port
#endif

// Pins (ESP32-S3 DevKitC-1)
#define PIN_RADAR_RX   18   // LD2410C TX -> here
#define PIN_RADAR_TX   17   // LD2410C RX <- here
#define PIN_I2C_SDA    8    // SHT40, BH1750, SCD40
#define PIN_I2C_SCL    9
#define PIN_IR_LED     4    // through a transistor; an IR LED alone is too weak
#define PIN_WINDOW     5    // reed switch to GND (internal pull-up)
#define PIN_PMS_RX     15   // PMS5003 TX -> here
#define PIN_PMS_TX     16   // PMS5003 RX <- here

// Hub unreachable and room empty this long -> the node turns the AC off itself
#define OFFLINE_AC_OFF_MIN 30
