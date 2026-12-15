// THEA inverter node: power cuts and battery.
//   thea/<home>/_/inverter {"mains":false,"battery_v":12.31,"cells_12v":1,"battery_wh":1800}
// sent the moment mains changes, and every INVERTER_EVERY_S. Runs on the inverter's
// own supply so it keeps reporting during a cut.

#include <Arduino.h>
#include <TheaNode.h>

bool mains = true, mainsSent = false;
bool pending = true;
uint32_t changedAt = 0, lastTx = 0;

bool readMains() { return digitalRead(PIN_MAINS) == (MAINS_ACTIVE_LOW ? LOW : HIGH); }

float batteryV() {
  uint32_t mv = 0;
  for (int i = 0; i < 16; i++) mv += analogReadMilliVolts(PIN_BATT_ADC);
  return (mv / 16.0f) / 1000.0f * BATT_DIVIDER;
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_MAINS, INPUT_PULLUP);
  analogSetPinAttenuation(PIN_BATT_ADC, ADC_11db);
  mains = readMains();
  thea::begin();
}

void loop() {
  thea::loop();
  bool now = readMains();
  if (now != mains) {               // must hold 2 s: ignore flicker
    if (!changedAt) changedAt = millis();
    if (millis() - changedAt > 2000) { mains = now; changedAt = 0; pending = true; }
  } else {
    changedAt = 0;
  }
  if (thea::connected() && (pending || millis() - lastTx >= INVERTER_EVERY_S * 1000UL)) {
    JsonDocument d;
    d["mains"] = mains;
    d["battery_v"] = round(batteryV() * 100) / 100.0;
    d["cells_12v"] = BATT_CELLS_12V;
    d["battery_wh"] = BATTERY_WH;
    if (thea::publish("inverter", d)) { pending = false; lastTx = millis(); }
  }
  delay(50);
}
