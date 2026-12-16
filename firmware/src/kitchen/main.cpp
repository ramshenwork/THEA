// THEA kitchen safety node: gas, smoke and water leaks. Silent: it only reports;
// the hub confirms over time and alerts phones.
//   thea/<home>/kitchen/gas   {"ppm":42}      every 10 s, after the heater warms up
//   thea/<home>/kitchen/smoke {"detected":false}
//   thea/<home>/kitchen/leak  {"id":"leak_sink","wet":false}
// Smoke and leaks are sent on change and every 60 s, so the hub notices a dead sensor.
//
// MQ-6 maths: Rs from the divider, R0 = Rs in clean air / 10 (datasheet), and
// LPG ppm ~= 1000 * (Rs/R0)^-2.35. Calibrated once in clean air and kept in flash.
// MQ sensors drift and need 24-48 h of burn-in: treat THEA as an early warning
// next to a certified gas detector, not a replacement.

#include <Arduino.h>
#include <Preferences.h>
#include <TheaNode.h>

struct Leak { const char *id; int pin; bool lastWet; bool sent; };
Leak leaks[] = LEAKS;
const int LEAK_COUNT = sizeof(leaks) / sizeof(leaks[0]);

Preferences prefs;
float r0 = 0;                       // kΩ, from calibration
bool calibrating = false;
uint32_t bootMs = 0, lastGasTx = 0, lastSlowTx = 0;
// Calibration takes one sample a second for 60 s inside loop(), so smoke and leaks
// keep being watched the whole time.
int calSamples = 0;
float calSum = 0;
uint32_t lastCalSample = 0;
bool calBad = false;
// Below this at the ADC the sensor is unplugged or its heater is dead (clean air
// still gives ~150 mV). Then gas readings stop, and the hub's "sensor silent" alert fires.
const uint32_t GAS_MIN_MV = 30;
bool lastSmoke = false, smokeSent = false;

uint32_t gasMv() {                 // at the ESP32 pin, averaged over 16 reads
  uint32_t mv = 0;
  for (int i = 0; i < 16; i++) mv += analogReadMilliVolts(PIN_GAS_ADC);
  return mv / 16;
}

float gasRs(uint32_t mv) {         // kΩ
  float vout = mv / 1000.0f * GAS_DIVIDER;              // volts at the module's AO
  if (vout < 0.05f) vout = 0.05f;
  if (vout > 4.95f) vout = 4.95f;
  return GAS_LOAD_KOHM * (5.0f - vout) / vout;
}

void calibrateStep() {
  if (millis() - lastCalSample < 1000) return;
  lastCalSample = millis();
  if (calSamples == 0) Serial.println("gas: calibrating in clean air for 60 s");
  uint32_t mv = gasMv();
  if (mv < GAS_MIN_MV) calBad = true;
  calSum += gasRs(mv);
  if (++calSamples < 60) return;
  float cal = (calSum / 60) / 10.0f;   // clean air Rs/R0 ~= 10 for the MQ-6
  // Sensor missing, or air not clean (R0 far too low would make real leaks read low):
  // keep the old value and try again on the next boot.
  if (calBad || cal < 0.5f || cal > 200.0f) {
    Serial.printf("gas: calibration rejected (R0 %.2f kOhm, sensor ok=%d)\n", cal, !calBad);
  } else {
    r0 = cal;
    prefs.putFloat("r0", r0);
    Serial.printf("gas: R0 = %.2f kOhm saved\n", r0);
  }
  calibrating = false;
}

bool active(int pin, bool activeLow) { return digitalRead(pin) == (activeLow ? LOW : HIGH); }

void sendSmoke(bool force) {
  bool smoke = active(PIN_SMOKE, SMOKE_ACTIVE_LOW);
  if (smoke == lastSmoke && smokeSent && !force) return;
  JsonDocument d;
  d["detected"] = smoke;
  if (thea::publish("smoke", d)) { lastSmoke = smoke; smokeSent = true; }
}

void sendLeaks(bool force) {
  for (int i = 0; i < LEAK_COUNT; i++) {
    bool wet = active(leaks[i].pin, LEAK_ACTIVE_LOW);
    if (wet == leaks[i].lastWet && leaks[i].sent && !force) continue;
    JsonDocument d;
    d["id"] = leaks[i].id;
    d["wet"] = wet;
    if (thea::publish("leak", d)) { leaks[i].lastWet = wet; leaks[i].sent = true; }
  }
}

void sendGas() {
  if (millis() - bootMs < GAS_WARMUP_S * 1000UL || r0 <= 0 || calibrating) return;
  if (millis() - lastGasTx < 10000) return;
  lastGasTx = millis();
  uint32_t mv = gasMv();
  if (mv < GAS_MIN_MV) { Serial.println("gas: sensor not answering"); return; }
  float ratio = gasRs(mv) / r0;
  float ppm = 1000.0f * powf(ratio, -2.35f);
  if (ppm > 10000) ppm = 10000;
  JsonDocument d;
  d["ppm"] = (int)ppm;
  thea::publish("gas", d);
}

void setup() {
  Serial.begin(115200);
  bootMs = millis();
  analogSetPinAttenuation(PIN_GAS_ADC, ADC_11db);
  pinMode(PIN_SMOKE, INPUT_PULLUP);
  pinMode(PIN_GAS_CALIBRATE, INPUT_PULLUP);
  for (int i = 0; i < LEAK_COUNT; i++) pinMode(leaks[i].pin, INPUT_PULLUP);
  prefs.begin("thea-gas", false);
  r0 = prefs.getFloat("r0", 0);
  calibrating = r0 <= 0 || digitalRead(PIN_GAS_CALIBRATE) == LOW;
  thea::begin();
}

void loop() {
  thea::loop();
  if (calibrating && millis() - bootMs > GAS_WARMUP_S * 1000UL) calibrateStep();
  if (thea::connected()) {
    bool slow = millis() - lastSlowTx > 60000;
    if (slow) lastSlowTx = millis();
    sendSmoke(slow);
    sendLeaks(slow);
    sendGas();
  }
  delay(50);
}
