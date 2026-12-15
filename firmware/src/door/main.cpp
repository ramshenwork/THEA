// THEA main door node: open/closed, and force on the door.
//   thea/<home>/<room>/contact   {"id":"main_door","open":true}   on change and every 60 s
//   thea/<home>/<room>/vibration {"level":7,"threshold":5}         pulses/s, when shaken
// The hub decides whether it matters (only while everyone is away). Silent.

#include <Arduino.h>
#include <TheaNode.h>

volatile uint32_t pulses = 0;
void IRAM_ATTR onVibration() { pulses++; }

bool lastOpen = false, sent = false;
uint32_t lastContactTx = 0, lastVibCheck = 0;

void setup() {
  Serial.begin(115200);
  pinMode(PIN_DOOR, INPUT_PULLUP);
  pinMode(PIN_VIBRATION, INPUT);
  attachInterrupt(digitalPinToInterrupt(PIN_VIBRATION), onVibration, RISING);
  thea::begin();
}

void loop() {
  thea::loop();
  if (!thea::connected()) { delay(20); return; }
  bool open = digitalRead(PIN_DOOR) == HIGH;          // closed reed pulls to GND
  if (open != lastOpen || !sent || millis() - lastContactTx > 60000) {
    JsonDocument d;
    d["id"] = DOOR_CONTACT;
    d["open"] = open;
    if (thea::publish("contact", d)) { lastOpen = open; sent = true; lastContactTx = millis(); }
  }
  if (millis() - lastVibCheck >= 1000) {
    lastVibCheck = millis();
    noInterrupts();
    uint32_t n = pulses;
    pulses = 0;
    interrupts();
    if (n >= VIBRATION_PULSES) {
      JsonDocument d;
      d["level"] = n > 50 ? 50 : n;
      d["threshold"] = VIBRATION_PULSES;
      thea::publish("vibration", d);
    }
  }
  delay(20);
}
