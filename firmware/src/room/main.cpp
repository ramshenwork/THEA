// THEA room node: senses one room and works its AC like the remote does.
//   thea/<home>/<room>/presence {"present":true,"targets":1,"moving":false}
//   thea/<home>/<room>/climate  {"temp":27.4,"humidity":61.2}
//   thea/<home>/<room>/lux      {"lux":120}
//   thea/<home>/<room>/contact  {"id":"win_sushen","open":true}
//   thea/<home>/<room>/ble      {"addr":"..","rssi":-63}  household tags only
//   thea/<home>/<room>/co2      {"ppm":850}               if an SCD40 is fitted
//   thea/<home>/<room>/pm25     {"ppm":34}                if a PMS5003 is fitted (µg/m³)
// obeys thea/<home>/cmd/<AC_DEVICE> {"action":"set","power":"on","setpoint":24} | {"action":"off"}
// If the hub is unreachable and the room is empty for OFFLINE_AC_OFF_MIN, it turns the AC off.
// Never beeps. Neighbours' phones and earbuds are dropped here and never leave the node.

#include <Arduino.h>
#include <Wire.h>
#include <ld2410.h>
#include <Adafruit_SHT4x.h>
#include <BH1750.h>
#include <IRremoteESP8266.h>
#include <IRac.h>
#include <BLEDevice.h>
#include <BLEScan.h>
#include <TheaNode.h>
#if HAS_SCD40
#include <SensirionI2CScd4x.h>
#endif
#if HAS_PMS5003
#include <PMS.h>
#endif

ld2410 radar;
Adafruit_SHT4x sht4;
BH1750 lightMeter;
IRac acRemote(PIN_IR_LED);
BLEScan *bleScan = nullptr;
#if HAS_SCD40
SensirionI2CScd4x scd4x;
#endif
#if HAS_PMS5003
PMS pms(Serial2);
PMS::DATA pmsData;
#endif

bool haveSht = false, haveLux = false, haveRadar = false, haveScd = false;
bool lastPresent = false, lastWindowOpen = false, windowSent = false;
uint32_t lastPresenceTx = 0, lastClimateTx = 0, lastBleScan = 0, lastAirTx = 0;
uint32_t lastSeenPresent = 0, wifiUpSince = 0, lastRadarData = 0;
// After a reboot the AC's real state is unknown, so assume it may be on: if the hub
// stays unreachable and the room is empty, the node still sends "off" once.
bool acOnLocal = true, offlineOffDone = false;
const uint32_t RADAR_SILENT_MS = 5000;     // no frames this long: radar unplugged or dead
// window reed: debounced, and re-sent every 5 min so a restarted hub learns it
bool windowRaw = false;
uint32_t windowRawSince = 0, lastWindowTx = 0;
// PMS5003: laser on only for a reading every 5 min (it wears out running 24x7)
const uint32_t PMS_EVERY_MS = 300000, PMS_WARMUP_MS = 30000;
uint32_t pmsWokeAt = 0;
bool pmsAwake = false;

const int MAX_TAGS = 16;
String allowedTags[MAX_TAGS];
int allowedCount = 0;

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
  offlineOffDone = false;
}

void onCommand(const char *device, JsonDocument &cmd) {
  if (strcmp(device, AC_DEVICE) != 0) return;
  const char *action = cmd["action"] | "";
  if (strcmp(action, "off") == 0) sendAc(false, 26);
  else if (strcmp(action, "set") == 0)
    sendAc(strcmp(cmd["power"] | "on", "off") != 0, cmd["setpoint"] | 25);
}

void onTags(JsonArray tags) {
  allowedCount = 0;
  for (JsonVariant v : tags) {
    if (allowedCount >= MAX_TAGS) break;
    String a = v.as<String>();
    a.toLowerCase();
    allowedTags[allowedCount++] = a;
  }
}

bool isHouseholdTag(String addr) {
  addr.toLowerCase();
  for (int i = 0; i < allowedCount; i++)
    if (allowedTags[i] == addr) return true;
  return false;
}

void readPresence() {
  // Drain everything buffered (a Bluetooth scan or hub reconnect may have blocked us).
  for (int i = 0; i < 8 && radar.read(); i++) lastRadarData = millis();
  // A silent radar would otherwise keep reporting its last answer forever. Send
  // nothing instead: the hub raises "sensor silent" and stops trusting the room.
  if (!lastRadarData || millis() - lastRadarData > RADAR_SILENT_MS) return;
  bool present = radar.presenceDetected();
  if (present) lastSeenPresent = millis();
  if (present != lastPresent || millis() - lastPresenceTx > 10000) {
    JsonDocument d;
    d["present"] = present;
    d["targets"] = present ? 1 : 0;              // LD2410C: "someone"; counting needs LD2450
    d["moving"] = present && radar.movingTargetDetected();
    if (thea::publish("presence", d)) {
      lastPresent = present;
      lastPresenceTx = millis();
    }
  }
}

void readClimate() {
  if (millis() - lastClimateTx < 30000) return;
  lastClimateTx = millis();
  if (haveSht) {
    sensors_event_t hum, temp;
    if (sht4.getEvent(&hum, &temp)) {
      JsonDocument d;
      d["temp"] = round(temp.temperature * 10) / 10.0;
      d["humidity"] = round(hum.relative_humidity * 10) / 10.0;
      thea::publish("climate", d);
    }
  }
  if (haveLux) {
    float lux = lightMeter.readLightLevel();
    if (lux >= 0) {
      JsonDocument d;
      d["lux"] = (int)lux;
      thea::publish("lux", d);
    }
  }
}

void readAir() {
  if (millis() - lastAirTx < 60000) return;
  lastAirTx = millis();
#if HAS_SCD40
  if (haveScd) {
    uint16_t co2 = 0;
    float t, h;
    bool ready = false;
    if (!scd4x.getDataReadyFlag(ready) && ready && !scd4x.readMeasurement(co2, t, h) && co2) {
      JsonDocument d;
      d["ppm"] = co2;
      thea::publish("co2", d);
    }
  }
#endif
}

void readDust() {
#if HAS_PMS5003
  if (!pmsAwake) {
    if (pmsWokeAt && millis() - pmsWokeAt < PMS_EVERY_MS) return;
    pms.wakeUp();
    pmsAwake = true;
    pmsWokeAt = millis();
    return;
  }
  if (millis() - pmsWokeAt < PMS_WARMUP_MS) return;   // fan needs ~30 s for a true reading
  while (Serial2.available()) Serial2.read();          // drop anything stale
  pms.requestRead();                                   // passive mode: it only answers when asked
  if (pms.readUntil(pmsData, 1500)) {
    JsonDocument d;
    d["ppm"] = pmsData.PM_AE_UG_2_5;           // µg/m³; the hub calls the one number "ppm"
    thea::publish("pm25", d);
  }
  pms.sleep();
  pmsAwake = false;
#endif
}

void readWindow() {
  if (strlen(WINDOW_CONTACT) == 0) return;
  bool raw = digitalRead(PIN_WINDOW) == HIGH;   // closed reed pulls to GND
  if (raw != windowRaw) { windowRaw = raw; windowRawSince = millis(); }
  if (millis() - windowRawSince < 200) return;  // reed contacts bounce
  bool open = windowRaw;
  if (open == lastWindowOpen && windowSent && millis() - lastWindowTx < 300000) return;
  JsonDocument d;
  d["id"] = WINDOW_CONTACT;
  d["open"] = open;
  if (thea::publish("contact", d)) {
    lastWindowOpen = open;
    windowSent = true;
    lastWindowTx = millis();
  }
}

void scanTags() {
  // Bluetooth scanning starts only after Wi-Fi setup is over (setup uses Bluetooth too).
  if (!thea::wifiUp()) { wifiUpSince = 0; return; }
  if (!wifiUpSince) wifiUpSince = millis();
  if (millis() - wifiUpSince < 10000) return;
  if (!bleScan) {
    BLEDevice::init("");
    bleScan = BLEDevice::getScan();
    bleScan->setActiveScan(false);              // listen only, never connect
    bleScan->setInterval(160);
    bleScan->setWindow(80);
  }
  if (allowedCount == 0 || millis() - lastBleScan < 15000 || !thea::connected()) return;
  lastBleScan = millis();
  BLEScanResults found = bleScan->start(2, false);
  for (int i = 0; i < found.getCount(); i++) {
    BLEAdvertisedDevice dev = found.getDevice(i);
    if (dev.getRSSI() < -85) continue;
    String addr = dev.getAddress().toString().c_str();
    if (!isHouseholdTag(addr)) continue;        // strangers' devices never leave the node
    JsonDocument d;
    d["addr"] = addr;
    d["rssi"] = dev.getRSSI();
    thea::publish("ble", d);
  }
  bleScan->clearResults();
}

void offlineFallback() {
  if (offlineOffDone || !acOnLocal) return;
  if (thea::offlineMs() > 120000 && millis() - lastSeenPresent > OFFLINE_AC_OFF_MIN * 60000UL) {
    sendAc(false, 26);
    offlineOffDone = true;
    Serial.println("hub unreachable and room empty: AC off");
  }
}

void setup() {
  Serial.begin(115200);
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  haveSht = sht4.begin();
  if (haveSht) sht4.setPrecision(SHT4X_MED_PRECISION);
  haveLux = lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE);
  Serial1.setRxBufferSize(2048);                // ~8 s of radar frames survives a blocking call
  Serial1.begin(256000, SERIAL_8N1, PIN_RADAR_RX, PIN_RADAR_TX);
  haveRadar = radar.begin(Serial1);              // only logged: a slow radar still gets read
#if HAS_SCD40
  scd4x.begin(Wire);
  scd4x.stopPeriodicMeasurement();
  haveScd = scd4x.startPeriodicMeasurement() == 0;
#endif
#if HAS_PMS5003
  Serial2.begin(9600, SERIAL_8N1, PIN_PMS_RX, PIN_PMS_TX);
  pms.passiveMode();
  pms.sleep();                                  // woken for each reading
#endif
  pinMode(PIN_WINDOW, INPUT_PULLUP);
  Serial.printf("sensors: radar=%d sht=%d lux=%d scd40=%d\n", haveRadar, haveSht, haveLux, haveScd);

  thea::control(AC_DEVICE);
  thea::wantTags(onTags);
  thea::begin(onCommand);
}

void loop() {
  thea::loop();
  readPresence();
  if (thea::connected()) {
    readClimate();
    readAir();
    readDust();
    readWindow();
  }
  scanTags();
  offlineFallback();
  delay(20);
}
