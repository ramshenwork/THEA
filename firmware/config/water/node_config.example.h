// Copy to node_config.h (git-ignored) and fill in from the hub:
//   python -m thea node-secret node-water --type water
// Wi-Fi is not set here: the phone gives it to the node over Bluetooth at setup.
// The firmware will not build while a secret is still CHANGE_ME.
#pragma once

#define THEA_HOME      "home"          // home.json "id"
#define THEA_NODE      "node-water"   // unique; also its MQTT login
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

// JSN-SR04T waterproof ultrasonic sensor, mounted in the tank lid facing down.
#define PIN_SONAR_TRIG     5
#define PIN_SONAR_ECHO     18     // 5 V echo -> use a divider to 3.3 V
#define TANK_EMPTY_CM      150    // sensor to the bottom of the usable water
#define TANK_FULL_CM       30     // sensor to the full line (keep >= 25: blind zone)
#define TANK_EVERY_S       30

// Motor, through a contactor rated for the pump
#define MOTOR_DEVICE       "motor_main"
#define PIN_MOTOR          26
#define MOTOR_ACTIVE_HIGH  1
#define MOTOR_MAX_ON_MIN   45     // hard limit, even if the hub says keep going
#define MOTOR_STOP_PCT     97     // stops here by itself, whatever the hub says
