// THEA water node: tank level and the motor.
//   thea/<home>/_/tank {"level_pct":63}       every TANK_EVERY_S
// obeys thea/<home>/cmd/<MOTOR_DEVICE> {"action":"on"|"off"}
// The hub decides when to pump, and spots dry runs and leaks. The node keeps its
// own hard limits regardless: stops at MOTOR_STOP_PCT, after MOTOR_MAX_ON_MIN,
// if the level sensor goes silent, or if the hub is unreachable for 2 minutes.

#include <Arduino.h>
#include <TheaNode.h>

thea::Relay motor(MOTOR_DEVICE, PIN_MOTOR, MOTOR_MAX_ON_MIN, MOTOR_ACTIVE_HIGH, 2);
uint32_t lastTx = 0, lastGoodLevel = 0;
float level = -1;

float readCm() {                    // median of 5 pings; -1 if no echo
  float v[5];
  int n = 0;
  for (int i = 0; i < 5; i++) {
    digitalWrite(PIN_SONAR_TRIG, LOW);
    delayMicroseconds(4);
    digitalWrite(PIN_SONAR_TRIG, HIGH);
    delayMicroseconds(20);
    digitalWrite(PIN_SONAR_TRIG, LOW);
    unsigned long us = pulseIn(PIN_SONAR_ECHO, HIGH, 30000);
    float cm = us / 58.0f;
    // no echo, or farther than the tank is deep (a stray echo): not a reading
    if (us && cm <= TANK_EMPTY_CM + 50) v[n++] = cm;
    delay(60);
  }
  if (n < 3) return -1;
  for (int i = 1; i < n; i++)
    for (int j = i; j > 0 && v[j] < v[j - 1]; j--) { float t = v[j]; v[j] = v[j - 1]; v[j - 1] = t; }
  return v[n / 2];
}

bool levelFresh() { return lastGoodLevel && millis() - lastGoodLevel < 120000; }

void onCommand(const char *device, JsonDocument &cmd) {
  if (!motor.handles(device)) return;
  const char *action = cmd["action"] | "";
  if (strcmp(action, "on") == 0) {
    // Never pump blind (no level since boot / sensor quiet) or into a full tank.
    if (!levelFresh()) { motor.set(false, "refused: no tank level"); motor.report(); return; }
    if (level >= MOTOR_STOP_PCT) { motor.set(false, "refused: tank full"); motor.report(); return; }
  }
  motor.command(cmd);
}

void readLevel() {
  float cm = readCm();
  if (cm <= 0) return;
  float pct = (TANK_EMPTY_CM - cm) * 100.0f / (TANK_EMPTY_CM - TANK_FULL_CM);
  level = constrain(pct, 0.0f, 100.0f);
  lastGoodLevel = millis();
  JsonDocument d;
  d["level_pct"] = round(level);
  thea::publish("tank", d);
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_SONAR_TRIG, OUTPUT);
  pinMode(PIN_SONAR_ECHO, INPUT);
  motor.begin();
  thea::begin(onCommand);
  readLevel();                      // know the level before any command can arrive
  lastTx = millis();
}

void loop() {
  thea::loop();
  motor.guard();
  // check faster while pumping
  uint32_t every = motor.on() ? 5000 : TANK_EVERY_S * 1000UL;
  if (millis() - lastTx >= every) {
    lastTx = millis();
    readLevel();
  }
  if (motor.on() && level >= MOTOR_STOP_PCT) motor.set(false, "tank full");
  if (motor.on() && !levelFresh()) motor.set(false, "level sensor silent");
  delay(20);
}
