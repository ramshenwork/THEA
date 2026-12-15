#include "TheaNode.h"

#include <ArduinoOTA.h>
#include <ESPmDNS.h>
#include <PubSubClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WiFiProv.h>
#include <esp_task_wdt.h>

namespace thea {
namespace {

WiFiClientSecure net;
PubSubClient mqtt(net);
CommandHandler commandHandler = nullptr;
TagsHandler tagsHandler = nullptr;
const int MAX_DEVICES = 8;
const char *devices[MAX_DEVICES];
int deviceCount = 0;
uint32_t hubLostAt = 1;          // unreachable from boot until the first connect
bool netServicesUp = false;

String base() { return String("thea/") + THEA_HOME + "/"; }
String statusTopic() { return base() + THEA_NODE + "/status"; }

void onMessage(char *topic, byte *payload, unsigned int len) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, len)) return;
  String t(topic);
  if (t.endsWith("/config/tags")) {
    if (tagsHandler && doc.is<JsonArray>()) tagsHandler(doc.as<JsonArray>());
    return;
  }
  int slash = t.lastIndexOf('/');
  if (slash < 0 || !commandHandler) return;
  String device = t.substring(slash + 1);
  commandHandler(device.c_str(), doc);
}

void onWifiEvent(arduino_event_t *e) {
  switch (e->event_id) {
    case ARDUINO_EVENT_PROV_START: Serial.println("setup: open the ESP BLE Provisioning app"); break;
    case ARDUINO_EVENT_PROV_CRED_RECV: Serial.println("setup: Wi-Fi details received"); break;
    case ARDUINO_EVENT_PROV_CRED_FAIL: Serial.println("setup: Wi-Fi details wrong, try again"); break;
    case ARDUINO_EVENT_PROV_CRED_SUCCESS: Serial.println("setup: joined Wi-Fi"); break;
    default: break;
  }
}

void startWifi() {
  WiFi.onEvent(onWifiEvent);
  pinMode(PIN_PROV_BTN, INPUT_PULLUP);
  bool reset = false;
  if (digitalRead(PIN_PROV_BTN) == LOW) {          // held 5 s at power-on: forget Wi-Fi
    uint32_t t = millis();
    while (digitalRead(PIN_PROV_BTN) == LOW && millis() - t < 5000) delay(10);
    reset = millis() - t >= 5000;
  }
  uint8_t uuid[16] = {0xb4, 0xdf, 0x5a, 0x1c, 0x3f, 0x6b, 0xf4, 0xbf,
                      0xea, 0x4a, 0x82, 0x03, 0x04, 0x90, 0x1a, 0x02};
  // Already set up: just connects. Otherwise advertises THEA-<node> over Bluetooth,
  // protected by the node's own setup code.
  WiFiProv.beginProvision(WIFI_PROV_SCHEME_BLE, WIFI_PROV_SCHEME_HANDLER_NONE,
                          WIFI_PROV_SECURITY_1, PROV_POP,
                          (String("THEA-") + THEA_NODE).c_str(), nullptr, uuid, reset);
}

void startNetServices() {          // once Wi-Fi is up
  if (netServicesUp || WiFi.status() != WL_CONNECTED) return;
  netServicesUp = true;
  MDNS.begin(THEA_NODE);           // also lets us find thea.local
  ArduinoOTA.setHostname(THEA_NODE);
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.setMdnsEnabled(false); // MDNS already running
  ArduinoOTA.begin();
}

void ensureMqtt() {
  if (mqtt.connected()) { hubLostAt = 0; return; }
  if (!hubLostAt) hubLostAt = millis() ? millis() : 1;
  static uint32_t lastTry = 0;
  if (WiFi.status() != WL_CONNECTED || (lastTry && millis() - lastTry < 5000)) return;
  lastTry = millis();
  String id = String("thea-") + THEA_NODE;
  String will = statusTopic();
  esp_task_wdt_reset();            // a TLS handshake can take a few seconds
  if (mqtt.connect(id.c_str(), MQTT_USER, MQTT_PASS, will.c_str(), 1, true, "offline")) {
    mqtt.publish(will.c_str(), "online", true);
    for (int i = 0; i < deviceCount; i++)
      mqtt.subscribe((base() + "cmd/" + devices[i]).c_str(), 1);
    if (tagsHandler) mqtt.subscribe((base() + "config/tags").c_str(), 1);
    hubLostAt = 0;
    Serial.println("hub connected");
  } else {
    Serial.printf("hub not reachable (mqtt state %d)\n", mqtt.state());
  }
}

}  // namespace

void begin(CommandHandler onCommand) {
  commandHandler = onCommand;
  esp_task_wdt_init(30, true);     // hung for 30 s -> reboot
  esp_task_wdt_add(nullptr);
  startWifi();
  net.setCACert(THEA_CA_PEM);      // only the home's hub is trusted
  net.setHandshakeTimeout(10);
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(768);
  mqtt.setKeepAlive(30);
  Serial.printf("THEA node %s (%s) starting\n", THEA_NODE, THEA_ROOM);
}

void control(const char *device) {
  if (device && *device && deviceCount < MAX_DEVICES) devices[deviceCount++] = device;
}

void wantTags(TagsHandler onTags) { tagsHandler = onTags; }

void loop() {
  esp_task_wdt_reset();
  startNetServices();
  if (netServicesUp) ArduinoOTA.handle();
  ensureMqtt();
  mqtt.loop();
}

bool publish(const char *kind, JsonDocument &doc) {
  if (!mqtt.connected()) return false;
  doc["node"] = THEA_NODE;
  char buf[384];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  return mqtt.publish((base() + THEA_ROOM + "/" + kind).c_str(), (const uint8_t *)buf, n, false);
}

bool connected() { return mqtt.connected(); }
bool wifiUp() { return WiFi.status() == WL_CONNECTED; }
uint32_t offlineMs() { return hubLostAt ? millis() - hubLostAt : 0; }

// ------------------------------------------------------------------ Relay
Relay::Relay(const char *device, int pin, uint32_t maxOnMin, bool activeHigh,
             uint32_t offlineOffMin)
    : device_(device), pin_(pin), maxOnMs_(maxOnMin * 60000UL),
      offlineOffMs_(offlineOffMin * 60000UL), activeHigh_(activeHigh) {}

void Relay::begin() {
  digitalWrite(pin_, activeHigh_ ? LOW : HIGH);    // off before the pin is driven
  pinMode(pin_, OUTPUT);
  on_ = false;
  control(device_);
}

void Relay::set(bool on, const char *why) {
  if (on == on_) return;
  digitalWrite(pin_, (on == activeHigh_) ? HIGH : LOW);
  on_ = on;
  since_ = millis();
  Serial.printf("%s %s (%s)\n", device_, on ? "on" : "off", why);
}

void Relay::guard() {
  if (!on_) return;
  if (maxOnMs_ && millis() - since_ > maxOnMs_) set(false, "ran too long");
  else if (offlineOffMs_ && offlineMs() > offlineOffMs_) set(false, "hub unreachable");
}

bool Relay::handles(const char *device) const { return strcmp(device, device_) == 0; }

void Relay::command(JsonDocument &cmd) {
  const char *action = cmd["action"] | "";
  if (strcmp(action, "on") == 0) set(true, "hub");
  else if (strcmp(action, "off") == 0) set(false, "hub");
}

}  // namespace thea
