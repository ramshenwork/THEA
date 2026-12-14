// THEA room node
//
// Senses one room and controls its AC, reporting to the THEA hub over MQTT:
//   thea/<home>/<room>/presence  {"present":true,"targets":1,"moving":false}
//   thea/<home>/<room>/climate   {"temp":27.4,"humidity":61.2}
//   thea/<home>/<room>/lux       {"lux":120}
//   thea/<home>/<room>/contact   {"id":"win_sushen","open":true}
//   thea/<home>/<room>/ble       {"addr":"aa:bb:..","rssi":-63}   (registered tags only matter)
// and obeys:
//   thea/<home>/cmd/<AC_DEVICE>  {"action":"set","power":"on","mode":"cool","setpoint":24}
//                                {"action":"off"}
//
// First boot: no Wi-Fi stored -> Bluetooth provisioning. Open Espressif's
// "ESP BLE Provisioning" app, pick THEA-<node>, enter the home Wi-Fi. Hold
// the BOOT button 5 s at power-on to forget Wi-Fi and do it again.
//
// Works offline: if the hub is unreachable and the room has been empty for
// OFFLINE_AC_OFF_MIN, the node turns the AC off itself. It never beeps.

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiProv.h>
#include <ArduinoOTA.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <ld2410.h>
#include <Adafruit_SHT4x.h>
#include <BH1750.h>
#include <IRremoteESP8266.h>
#include <IRac.h>
#include <BLEDevice.h>
#include <BLEScan.h>

#include "node_config.h"

static const char *PROV_POP = "thea1234";   // proof-of-possession shown in the setup guide

WiFiClient net;
PubSubClient mqtt(net);
ld2410 radar;
Adafruit_SHT4x sht4;
BH1750 lightMeter;
IRac acRemote(PIN_IR_LED);
BLEScan *bleScan = nullptr;

bool haveSht = false, haveLux = false, haveRadar = false;
bool lastPresent = false, lastWindowOpen = false;
uint32_t lastPresenceTx = 0, lastClimateTx = 0, lastBleScan = 0;
uint32_t lastSeenPresent = 0, hubLostAt = 0;
bool acOnLocal = false, offlineOffDone = false;

String topic(const char *kind) {
  return String("thea/") + THEA_HOME + "/" + THEA_ROOM + "/" + kind;
}

void publish(const char *kind, JsonDocument &doc) {
  doc["node"] = THEA_NODE;
  char buf[256];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  mqtt.publish(topic(kind).c_str(), (const uint8_t *)buf, n, false);
}

// ---------------------------------------------------------------- AC over IR
void sendAc(bool on, int setpoint) {
  acRemote.next.protocol = AC_PROTOCOL;
  acRemote.next.model = 1;
  acRemote.next.power = on;
  acRemote.next.mode = stdAc::opmode_t::kCool;
  acRemote.next.celsius = true;
  acRemote.next.degrees = constrain(setpoint, 16, 30);
  acRemote.next.fanspeed = stdAc::fanspeed_t::kAuto;
  acRemote.next.swingv = stdAc::swingv_t::kAuto;
  acRemote.sendAc();
  acOnLocal = on;
}

void onMessage(char *t, byte *payload, unsigned int len) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, len)) return;
  const char *action = doc["action"] | "";
  if (strcmp(action, "off") == 0) {
    sendAc(false, 26);
  } else if (strcmp(action, "set") == 0) {
    bool on = strcmp(doc["power"] | "on", "off") != 0;
    sendAc(on, doc["setpoint"] | 25);
  }
}

// ---------------------------------------------------------------- connectivity
void provisioningEvent(arduino_event_t *e) {
  if (e->event_id == ARDUINO_EVENT_PROV_CRED_RECV) Serial.println("wifi credentials received");
  if (e->event_id == ARDUINO_EVENT_PROV_CRED_FAIL) Serial.println("wifi credentials wrong");
}

void startWifi() {
  WiFi.onEvent(provisioningEvent);
  pinMode(PIN_PROV_BTN, INPUT_PULLUP);
  uint8_t uuid[16] = {0xb4, 0xdf, 0x5a, 0x1c, 0x3f, 0x6b, 0xf4, 0xbf,
                      0xea, 0x4a, 0x82, 0x03, 0x04, 0x90, 0x1a, 0x02};
  bool reset = digitalRead(PIN_PROV_BTN) == LOW;
  if (reset) {
    uint32_t t = millis();
    while (digitalRead(PIN_PROV_BTN) == LOW && millis() - t < 5000) delay(10);
    reset = millis() - t >= 5000;
  }
  // Already provisioned -> just connects. Otherwise advertises over Bluetooth.
  WiFiProv.beginProvision(WIFI_PROV_SCHEME_BLE, WIFI_PROV_SCHEME_HANDLER_NONE,
                          WIFI_PROV_SECURITY_1, PROV_POP,
                          (String("THEA-") + THEA_NODE).c_str(), nullptr, uuid, reset);
}

void ensureMqtt() {
  if (mqtt.connected()) { hubLostAt = 0; return; }
  if (!hubLostAt) hubLostAt = millis();
  static uint32_t lastTry = 0;
  if (WiFi.status() != WL_CONNECTED || millis() - lastTry < 5000) return;
  lastTry = millis();
  String id = String("thea-") + THEA_NODE;
  if (mqtt.connect(id.c_str(), MQTT_USER, MQTT_PASS)) {
    mqtt.subscribe((String("thea/") + THEA_HOME + "/cmd/" + AC_DEVICE).c_str(), 1);
    offlineOffDone = false;
    Serial.println("hub connected");
  }
}

void startOta() {
  ArduinoOTA.setHostname(THEA_NODE);
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.begin();
}

// ---------------------------------------------------------------- sensing
void readPresence() {
  if (!haveRadar) return;
  radar.read();
  bool present = radar.presenceDetected();
  if (present) lastSeenPresent = millis();
  if (present != lastPresent || millis() - lastPresenceTx > 10000) {
    JsonDocument d;
    d["present"] = present;
    d["targets"] = present ? 1 : 0;            // LD2410C sees "someone"; LD2450 can count
    d["moving"] = radar.movingTargetDetected();
    publish("presence", d);
    lastPresent = present;
    lastPresenceTx = millis();
  }
}

void readClimate() {
  if (millis() - lastClimateTx < 30000) return;
  lastClimateTx = millis();
  if (haveSht) {
    sensors_event_t hum, temp;
    sht4.getEvent(&hum, &temp);
    JsonDocument d;
    d["temp"] = round(temp.temperature * 10) / 10.0;
    d["humidity"] = round(hum.relative_humidity * 10) / 10.0;
    publish("climate", d);
  }
  if (haveLux) {
    JsonDocument d;
    d["lux"] = (int)lightMeter.readLightLevel();
    publish("lux", d);
  }
}

void readWindow() {
  if (strlen(WINDOW_CONTACT) == 0) return;
  bool open = digitalRead(PIN_WINDOW) == HIGH;      // reed closed pulls to GND
  if (open == lastWindowOpen) return;
  lastWindowOpen = open;
  JsonDocument d;
  d["id"] = WINDOW_CONTACT;
  d["open"] = open;
  publish("contact", d);
}

void scanTags() {
  if (!bleScan || millis() - lastBleScan < 15000 || !mqtt.connected()) return;
  lastBleScan = millis();
  BLEScanResults *found = bleScan->start(2, false);  // 2 s passive scan
  for (int i = 0; found && i < found->getCount(); i++) {
    BLEAdvertisedDevice dev = found->getDevice(i);
    if (dev.getRSSI() < -85) continue;
    JsonDocument d;
    d["addr"] = dev.getAddress().toString().c_str();
    d["rssi"] = dev.getRSSI();
    publish("ble", d);                         // the hub ignores unregistered addresses
  }
  bleScan->clearResults();
}

void offlineFallback() {
  if (!hubLostAt || offlineOffDone || !acOnLocal) return;
  uint32_t emptyMs = millis() - lastSeenPresent;
  if (millis() - hubLostAt > 120000 && emptyMs > OFFLINE_AC_OFF_MIN * 60000UL) {
    sendAc(false, 26);
    offlineOffDone = true;
    Serial.println("offline: room empty, AC off");
  }
}

// ---------------------------------------------------------------- main
void setup() {
  Serial.begin(115200);
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  haveSht = sht4.begin();
  if (haveSht) sht4.setPrecision(SHT4X_MED_PRECISION);
  haveLux = lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE);
  Serial1.begin(256000, SERIAL_8N1, PIN_RADAR_RX, PIN_RADAR_TX);
  haveRadar = radar.begin(Serial1);
  pinMode(PIN_WINDOW, INPUT_PULLUP);
  Serial.printf("THEA node %s: radar=%d sht=%d lux=%d\n", THEA_NODE, haveRadar, haveSht, haveLux);

  startWifi();
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(512);
  startOta();

  BLEDevice::init("");
  bleScan = BLEDevice::getScan();
  bleScan->setActiveScan(false);
  bleScan->setInterval(160);
  bleScan->setWindow(80);
}

void loop() {
  ArduinoOTA.handle();
  ensureMqtt();
  mqtt.loop();
  readPresence();
  if (mqtt.connected()) {
    readClimate();
    readWindow();
  }
  scanTags();
  offlineFallback();
  delay(20);
}
