#include "TheaNode.h"

#include <ArduinoOTA.h>
#include <ESPmDNS.h>
#include <PubSubClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WiFiProv.h>
#include <esp_task_wdt.h>

// Nodes that scan for Bluetooth tags (room) keep the Bluetooth stack after setup.
// Every other node hands its memory back to the heap, which TLS needs.
#ifndef THEA_KEEP_BLUETOOTH
  #define THEA_KEEP_BLUETOOTH 0
#endif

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
volatile bool provisioning = false;   // Bluetooth setup in progress: leave Wi-Fi alone

// Reconnect backoff: a dead hub costs a few blocked seconds per try, so try less often.
const uint32_t RETRY_MIN_MS = 5000, RETRY_MAX_MS = 60000;
// Wi-Fi down this long: ask it to reconnect, then as a last resort reboot (relays are
// already off by then, and they start off after a reboot).
const uint32_t WIFI_KICK_MS = 60000, WIFI_REBOOT_MS = 15UL * 60000;

const int MAX_RELAYS = 4;
Relay *relays[MAX_RELAYS];
int relayCount = 0;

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
    case ARDUINO_EVENT_PROV_START:
      provisioning = true;
      Serial.println("setup: open the ESP BLE Provisioning app");
      break;
    case ARDUINO_EVENT_PROV_CRED_RECV: Serial.println("setup: Wi-Fi details received"); break;
    case ARDUINO_EVENT_PROV_CRED_FAIL: Serial.println("setup: Wi-Fi details wrong, try again"); break;
    case ARDUINO_EVENT_PROV_CRED_SUCCESS: Serial.println("setup: joined Wi-Fi"); break;
    case ARDUINO_EVENT_PROV_END: provisioning = false; break;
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
  WiFiProv.beginProvision(WIFI_PROV_SCHEME_BLE,
                          THEA_KEEP_BLUETOOTH ? WIFI_PROV_SCHEME_HANDLER_NONE
                                              : WIFI_PROV_SCHEME_HANDLER_FREE_BTDM,
                          WIFI_PROV_SECURITY_1, PROV_POP,
                          (String("THEA-") + THEA_NODE).c_str(), nullptr, uuid, reset);
  WiFi.setAutoReconnect(true);
}

void keepWifi() {                  // the router rebooted, or the link is stuck
  static uint32_t downSince = 0, lastKick = 0;
  if (WiFi.status() == WL_CONNECTED || provisioning) { downSince = 0; return; }
  if (!downSince) downSince = millis() ? millis() : 1;
  uint32_t down = millis() - downSince;
  if (down > WIFI_REBOOT_MS) {
    Serial.println("Wi-Fi gone 15 min: restarting");
    Relay::allOff("restart");
    delay(100);
    ESP.restart();
  }
  if (down > WIFI_KICK_MS && millis() - lastKick > WIFI_KICK_MS) {
    lastKick = millis();
    Serial.println("Wi-Fi down: reconnecting");
    WiFi.reconnect();
  }
}

void startNetServices() {          // once Wi-Fi is up
  if (netServicesUp || WiFi.status() != WL_CONNECTED) return;
  netServicesUp = true;
  MDNS.begin(THEA_NODE);           // also lets us find thea.local
  ArduinoOTA.setHostname(THEA_NODE);
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.setMdnsEnabled(false); // MDNS already running
  // While an update streams in, loop() doesn't run, so nothing would guard the relays.
  ArduinoOTA.onStart([]() {
    Relay::allOff("update");
    Serial.println("update: starting");
  });
  ArduinoOTA.onProgress([](unsigned int, unsigned int) { esp_task_wdt_reset(); });
  ArduinoOTA.onError([](ota_error_t e) { Serial.printf("update failed (%u)\n", e); });
  ArduinoOTA.begin();
}

void ensureMqtt() {
  if (mqtt.connected()) { hubLostAt = 0; return; }
  if (!hubLostAt) hubLostAt = millis() ? millis() : 1;
  static uint32_t lastTry = 0, retryMs = RETRY_MIN_MS;
  if (WiFi.status() != WL_CONNECTED || (lastTry && millis() - lastTry < retryMs)) return;
  lastTry = millis() ? millis() : 1;
  String id = String("thea-") + THEA_NODE;
  String will = statusTopic();
  esp_task_wdt_reset();            // a TLS handshake can take a few seconds
  bool ok = mqtt.connect(id.c_str(), MQTT_USER, MQTT_PASS, will.c_str(), 1, true, "offline");
  esp_task_wdt_reset();
  if (ok) {
    mqtt.publish(will.c_str(), "online", true);
    for (int i = 0; i < deviceCount; i++)
      mqtt.subscribe((base() + "cmd/" + devices[i]).c_str(), 1);
    if (tagsHandler) mqtt.subscribe((base() + "config/tags").c_str(), 1);
    hubLostAt = 0;
    retryMs = RETRY_MIN_MS;
    Serial.println("hub connected");
    Relay::reportAll();            // the hub may have missed changes (or this node rebooted)
  } else {
    retryMs = retryMs * 2 > RETRY_MAX_MS ? RETRY_MAX_MS : retryMs * 2;
    Serial.printf("hub not reachable (mqtt state %d), next try in %lus\n", mqtt.state(),
                  (unsigned long)(retryMs / 1000));
  }
}

}  // namespace

void begin(CommandHandler onCommand) {
  commandHandler = onCommand;
  esp_task_wdt_init(30, true);     // hung for 30 s -> reboot
  esp_task_wdt_add(nullptr);
  startWifi();
  net.setCACert(THEA_CA_PEM);      // only the home's hub is trusted
  // Short limits, so a hub that's switched off stalls the loop for seconds, not
  // half a minute (the core's default would trip the 30 s watchdog).
  net.setTimeout(5);               // TCP connect / read, seconds
  net.setHandshakeTimeout(8);      // TLS, seconds
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(768);
  mqtt.setKeepAlive(30);
  mqtt.setSocketTimeout(5);        // wait for the broker's reply, seconds
  Serial.printf("THEA node %s (%s) starting\n", THEA_NODE, THEA_ROOM);
}

void control(const char *device) {
  if (!device || !*device) return;
  for (int i = 0; i < deviceCount; i++)
    if (strcmp(devices[i], device) == 0) return;
  if (deviceCount < MAX_DEVICES) devices[deviceCount++] = device;
}

void wantTags(TagsHandler onTags) { tagsHandler = onTags; }

void loop() {
  esp_task_wdt_reset();
  keepWifi();
  startNetServices();
  if (netServicesUp) ArduinoOTA.handle();
  ensureMqtt();
  mqtt.loop();
}

bool publish(const char *kind, JsonDocument &doc) {
  if (!mqtt.connected()) return false;
  doc["node"] = THEA_NODE;
  char buf[384];
  if (measureJson(doc) >= sizeof(buf)) {          // never send half a message
    Serial.printf("%s reading too big, dropped\n", kind);
    return false;
  }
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
  since_ = millis();               // counts as "just stopped": no start in the first minute
  why_ = "boot";
  control(device_);
  bool known = false;
  for (int i = 0; i < relayCount; i++) known |= relays[i] == this;
  if (!known && relayCount < MAX_RELAYS) relays[relayCount++] = this;
}

bool Relay::set(bool on, const char *why) {
  if (on && locked_) {
    if (millis() - lockedAt_ < TRIP_LOCKOUT_MIN * 60000UL) {
      why_ = "locked out after running too long";
      report();
      return false;
    }
    locked_ = false;
  }
  if (on == on_) return true;
  if (on && millis() - since_ < MIN_OFF_S * 1000UL) {
    why_ = "stopped less than a minute ago";
    report();
    return false;
  }
  digitalWrite(pin_, (on == activeHigh_) ? HIGH : LOW);
  on_ = on;
  since_ = millis();
  why_ = why;
  Serial.printf("%s %s (%s)\n", device_, on ? "on" : "off", why);
  report();
  return true;
}

void Relay::report() {
  JsonDocument d;
  d["device"] = device_;
  d["on"] = on_;
  d["why"] = why_;
  reported_ = publish("relay", d);
}

void Relay::guard() {
  if (on_) {
    if (maxOnMs_ && millis() - since_ > maxOnMs_) {
      set(false, "ran too long");
      locked_ = true;
      lockedAt_ = millis();
    } else if (offlineOffMs_ && offlineMs() > offlineOffMs_) {
      set(false, "hub unreachable");
    }
  }
  if (!reported_ && connected()) report();
}

bool Relay::handles(const char *device) const { return strcmp(device, device_) == 0; }

void Relay::command(JsonDocument &cmd) {
  const char *action = cmd["action"] | "";
  if (strcmp(action, "on") == 0) set(true, "hub");
  else if (strcmp(action, "off") == 0) set(false, "hub");
}

void Relay::allOff(const char *why) {
  for (int i = 0; i < relayCount; i++) relays[i]->set(false, why);
}

void Relay::reportAll() {
  for (int i = 0; i < relayCount; i++) relays[i]->report();
}

}  // namespace thea
