// Copy to node_config.h and edit. node_config.h is git-ignored.
// Wi-Fi is NOT set here: the node gets it over Bluetooth from the phone on
// first boot (ESP BLE Provisioning app), so no passwords live in the code.
#pragma once

#define THEA_HOME      "home"          // home.json "id"
#define THEA_ROOM      "bed_sushen"    // home.json room id this node sits in
#define THEA_NODE      "node-bed1"     // unique per node
#define MQTT_HOST      "thea.local"    // the hub
#define MQTT_PORT      1883
#define MQTT_USER      ""
#define MQTT_PASS      ""
#define OTA_PASSWORD   "change-me"     // required for over-the-air updates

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
